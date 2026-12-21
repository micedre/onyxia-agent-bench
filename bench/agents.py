"""Agents Harbor du banc : opencode et Claude Code, avec un barreau C0..C4 de configs/ladder.yaml.

Sous-classes minces des agents fournis par Harbor 0.28 : `BenchOpenCode` sur `OpenCodeV2`
(opencode 2.x seulement), `BenchClaudeCode` sur `ClaudeCode`. Elles heritent de la detection de
version et, pour opencode, de la conversion de la sortie en trajectoire (`harbor view`). Elles
remplacent :

* `configure()` : verifie que le binaire est dans l'image (opencode : en version 2.x), puis rend
  la config du barreau
  (bench/layers.py) dans le dossier de config GLOBAL et isole de l'agent - jamais dans le
  workspace note : `$XDG_CONFIG_HOME/opencode` pour opencode, `CLAUDE_CONFIG_DIR` pour Claude
  (ce dernier hors de /logs : Claude y ecrit son etat, qui n'a rien a faire dans les artefacts) ;
* `run()` : la commande de l'ancien harnais (mode pod), a l'identique hors emplacement des
  couches. opencode : `--agent build`, SANS `--dangerously-skip-permissions` ; claude :
  `--setting-sources user --strict-mcp-config --no-session-persistence`, SANS mode bypass. Les
  permissions des couches (garde-fous de C4) sont donc reellement appliquees - les agents
  fournis par Harbor les court-circuitent. stdout -> /logs/agent/bench-transcript.ndjson ET
  diffuse par l'exec (comme l'ancien driver pod), stderr a part ; `bench-agent.json` decrit ce
  que l'agent a recu et comment il s'est termine ;
* opencode : `opencode run` passe par bench/opencode_watch.py (televerse au configure), qui
  l'arrete quand il n'attend plus qu'un `shell` en arriere-plan depuis `idle_stop_sec` (option de
  l'agent, 300 s ; 0 = jamais, sans enveloppe). Arret note dans `bench-agent.json`
  (`idle_stopped`, `idle_stop`) et `bench-idle-stop.json` ; le run sort alors avec 0 ;
* la classification des fins de run, calee sur les statuts de l'ancien harnais (cell_status,
  tag legacy-harness-v0), voir `failure_for()` et `BENCH_ERROR_POLICY`.

Pre-controle : `check_model_credentials`, que `harbor run` (et `harbor job resume`) appelle pour
chaque barreau AVANT le premier essai. Un identifiant de modele faux (`opus-5.5`) ou une cle
refusee donnent sinon des essais a un tour et zero token, sur toute la matrice. Un appel par
(agent, modele) : opencode, GET `/models` de la passerelle, modele declare dans
configs/c0_bare/opencode.json, puis une completion d'un jeton (une passerelle peut lister un
modele qu'elle ne sert plus : constate avec qwen3-vl, `model not found` a chaque requete) ;
Claude, un `claude -p` minimal avec les options d'un essai, son message affiche tel quel. Echec = `ValueError`, que Harbor affiche avant de sortir (code 1).
`harbor run --skip-credential-checks` s'en passe.

Les cles arrivent par `agents[].env` du job (gabarits `${NOM}`, bench/jobgen.py) : Harbor les
resout sur l'hote et les ajoute a l'env des seuls exec de l'agent. `MODEL_CONNECTION = None` :
Harbor les transmet telles quelles, sans resoudre de connexion modele ; le routage est celui de
la config rendue (`{env:OPENCODE_ONYXIA_API_KEY}`...). `_meta()` n'enregistre que l'env propre
au banc, jamais ces cles.

Le delai de l'agent est celui de Harbor (`[agent].timeout_sec` de la tache) : a l'expiration,
Harbor annule `run()`, le sandbox tue le groupe de processus (TERM puis KILL), et la sortie deja
ecrite dans le pod reste collectee (statut `timeout`, note et valide comme avant).
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

from harbor.agents.agent_auth_resolution import ResolvedModelConnection
from harbor.agents.installed.base import (
    AgentAuthenticationError,
    ApiUsageLimitError,
    BaseInstalledAgent,
    ErrorPattern,
    ModelNotFoundError,
    NonZeroAgentExitCodeError,
)
from harbor.agents.installed.claude_code import ClaudeCode, ClaudeCodeOptions
from harbor.agents.installed.opencode_v2 import OpenCodeV2, OpenCodeV2Options
from harbor.agents.options import InstalledAgentOptions
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.trial.paths import EnvironmentPaths
from harbor.models.trial.result import AgentInfo
from pydantic import Field

from bench.core.benchlib import PACKAGE_ROOT
from bench.core.common import AGENT_META, AGENT_STDERR, AGENT_TRANSCRIPT
from bench.core.schema import Transcript
from bench.core.transcripts import parse_transcript
from bench.layers import load_ladder, render_claude, render_opencode, tree_digest
from bench.opencode_watch import DEFAULT_IDLE_STOP_SEC
from bench.sandbox_k8s import BenchNetworkNotEnforcedError

CONFIGS_DIR = PACKAGE_ROOT / "configs"
AGENT_LOGS = EnvironmentPaths.agent_dir            # /logs/agent
TRANSCRIPT = AGENT_TRANSCRIPT
STDERR = AGENT_STDERR
EXIT_CODE = "bench-agent.rc"     # code de sortie de l'agent, a travers le `| tee` (dash : pas de pipefail)

OPENCODE_XDG_CONFIG = "/tmp/bench-xdg-config"     # memes chemins que l'ancien driver pod
OPENCODE_XDG_DATA = "/tmp/bench-xdg-data"
CLAUDE_CONFIG_DIR = "/tmp/bench-claude-config"
OPENCODE_WATCH = "/tmp/bench-opencode-watch.py"     # bench/opencode_watch.py, dans le sandbox
OPENCODE_WATCH_SRC = Path(__file__).resolve().parent / "opencode_watch.py"
IDLE_STOP = "bench-idle-stop.json"                  # ecrit par opencode_watch s'il arrete l'agent

MAX_ARGV_PROMPT = 100_000   # le prompt passe en argument (comme avant) ; ~128 Kio max sous Linux


# ---------------------------------------------------------------------------------------------
# Fins de run que l'ancien harnais excluait des moyennes. Les noms sont des cles de politique
# d'erreur Harbor (job : `override_error_policy`), d'ou des classes dediees.
class BenchAgentMissingError(RuntimeError):
    """Binaire de l'agent absent de l'image (ancien statut `never_ran`)."""


class BenchAgentNoOutputError(RuntimeError):
    """L'agent n'a rien fait : ni token ni appel d'outil (anciens `never_ran` / `error`)."""


class BenchAgentKilledError(RuntimeError):
    """Code 137 (SIGKILL : memoire du pod, le plus souvent ; ancien statut `oom`)."""


_EXCLUDED = {"should_retry": False, "should_grade": False, "has_valid_reward": False}

#: A reprendre tel quel dans `override_error_policy` du job (phase 5). Sans ca, une exception
#: inconnue de Harbor est re-essayee, notee ET comptee comme valide. `ApiUsageLimitError` (limite
#: de session Claude...) : pas de nouvel essai immediat, `harbor job resume -f ApiUsageLimitError`
#: apres la remise a zero. `NonZeroAgentExitCodeError` (`agent_error`) et `AgentTimeoutError`
#: (`timeout`) gardent la politique de Harbor : notes et valides, comme avant ;
#: `AgentAuthenticationError` / `ModelNotFoundError` aussi : ni essai, ni note, invalides.
BENCH_ERROR_POLICY: dict[str, dict[str, bool]] = {
    BenchAgentMissingError.__name__: _EXCLUDED,
    BenchAgentNoOutputError.__name__: _EXCLUDED,
    BenchAgentKilledError.__name__: _EXCLUDED,
    ApiUsageLimitError.__name__: _EXCLUDED,
    # NetworkPolicy non appliquee : l'agent aurait eu le reseau ouvert (sandbox_k8s)
    BenchNetworkNotEnforcedError.__name__: _EXCLUDED,
}

# Formulations constatees que les motifs de Harbor ne couvrent pas (fichiers d'exemple dans
# tests/resources/) ; elles ne servent qu'a nommer un run SANS aucun travail (`failure_for`).
EXTRA_ERROR_PATTERNS = [
    ErrorPattern(r"You've hit your session limit|session limit reached", ApiUsageLimitError),
    ErrorPattern(r"Failed to authenticate|\"authentication_failed\"|OAuth access token is invalid|"
                 r"\b401\b[^\n]{0,80}\bUnauthorized\b", AgentAuthenticationError),
    ErrorPattern(r"ProviderModelNotFoundError|Model not found:", ModelNotFoundError),
]
_NAMED_CAUSES = (ApiUsageLimitError, AgentAuthenticationError, ModelNotFoundError)


def did_work(t: Transcript) -> bool:
    """L'agent a reellement tourne : des tokens factures, ou au moins un appel d'outil. Un
    message synthetique (« Failed to authenticate », limite de session) fait un tour a 0 token."""
    return t.tokens_total > 0 or bool(t.tool_events)


def failure_for(rc: int, t: Transcript, cause: Exception | None = None) -> Exception | None:
    """Fin de run -> exception a lever (None : run normal, statut `ok`).

    Meme partage que l'ancien `cell_status` : un agent qui a travaille est note et compte, meme
    s'il sort en erreur (`agent_error` : typiquement opencode qui rend 1 apres des rejets de
    permission de C4 alors que le travail est fait) ; un agent qui n'a rien fait est exclu. Seule
    difference : un code 0 sans aucun travail etait `ok` (un zero silencieux), il est exclu ici.
    `cause` : classification de Harbor sur stdout/stderr, ne sert qu'a nommer ce dernier cas."""
    summary = (f"code {rc}, {t.assistant_turns} tour(s), {t.tokens_total} tokens, "
               f"{len(t.tool_events)} appel(s) d'outil")
    if rc == 137:
        return BenchAgentKilledError(f"agent tue (SIGKILL, memoire ?) : {summary}")
    if did_work(t):
        return None if rc == 0 else NonZeroAgentExitCodeError(f"agent en erreur : {summary}")
    if isinstance(cause, _NAMED_CAUSES):
        return cause
    detail = f" ; {cause}" if cause is not None else ""
    return BenchAgentNoOutputError(f"aucun travail de l'agent : {summary}{detail}")


# ---------------------------------------------------------------------------------------------
# Cle remise a opencode derriere le mandataire du modele (bench.jobgen) : le mandataire efface
# tout en-tete d'authentification entrant et ajoute la vraie cle, que l'agent ne voit jamais.
PROXY_DUMMY_KEY = "bench-mandataire-sans-cle"

# Pre-controle (check_model_credentials) : un appel minuscule, avant le premier essai.
@dataclass
class ModelCheck:
    ok: bool
    message: str
    skipped: bool = False     # non verifiable ici (binaire absent, passerelle sans /models)


_MSG_MAX = 400
# Alias de modele de Claude Code, et identifiants complets (claude-opus-5-5, claude-haiku-4-5-2025...).
_CLAUDE_MODEL_RE = re.compile(r"^(claude-[A-Za-z0-9._-]+|opus|sonnet|haiku|fable)(\[1m\])?$")
_CHECKED: set[tuple[str, str]] = set()      # (agent, modele) deja verifies dans ce processus


def _one_line(text: str, limit: int = _MSG_MAX) -> str:
    return " ".join((text or "").split())[:limit]


def agent_mismatch(agent: str, model: str) -> str:
    """Modele Claude lance avec opencode (ou `provider/model` avec claude) : l'erreur la plus facile
    a faire (`agent` vaut `opencode` par defaut) et la plus opaque (OpenCode ne connait pas `opus` :
    zero tour). Vide si rien d'anormal."""
    if agent == "opencode" and _CLAUDE_MODEL_RE.match(model or "") and "/" not in model:
        return (f"`{model}` est un modele Claude, or l'agent est `opencode` (le defaut) : "
                "lancer avec --agent claude (parametre `agent=claude` dans le workflow Argo).")
    if agent == "claude" and "/" in (model or ""):
        return (f"`{model}` a la forme `provider/model` d'un modele OpenCode, or l'agent est "
                "`claude` : lancer avec --agent opencode, ou un identifiant Claude "
                "(claude-opus-5-5).")
    return ""


def claude_model_hint(model: str) -> str:
    """Indice quand l'identifiant ne ressemble pas a un identifiant Claude (jamais bloquant seul :
    c'est l'appel reel qui fait foi)."""
    if _CLAUDE_MODEL_RE.match(model or ""):
        return ""
    return (f" -> `{model}` ne ressemble pas a un identifiant de modele Claude : ils ont la forme "
            "`claude-opus-5-5` (ou un alias : opus, sonnet, haiku).")


def claude_argv(prompt: str, model: str) -> list[str]:
    """Commande d'un essai Claude, reprise par le pre-controle. --setting-sources user : seul le
    settings.json du barreau (dans CLAUDE_CONFIG_DIR) s'applique ; --strict-mcp-config : aucun
    serveur MCP herite."""
    return ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose",
            "--model", model, "--setting-sources", "user", "--strict-mcp-config",
            "--no-session-persistence"]


def _result_event(stdout: str) -> dict | None:
    """Dernier evenement `result` du flux stream-json de `claude -p`."""
    found = None
    for line in (stdout or "").splitlines():
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("type") == "result":
            found = obj
    return found


def _claude_env(env: Mapping[str, str], config_dir: str, workspace: str) -> dict[str, str]:
    """Env du `claude -p` : sans le contexte d'une session Claude Code parente (mais avec le jeton
    OAuth), CLAUDE_CONFIG_DIR isole (sans les skills/CLAUDE.md de ~/.claude)."""
    out = {k: v for k, v in env.items()
           if not ((k.startswith("CLAUDE_CODE_") and k != "CLAUDE_CODE_OAUTH_TOKEN")
                   or k in ("CLAUDECODE", "CLAUDE_PID"))}
    out.update(PWD=workspace, CLAUDE_CONFIG_DIR=config_dir)
    return out


def check_claude(model: str, env: Mapping[str, str], *, binary: str | None = None,
                 timeout: int = 120) -> ModelCheck:
    """Un `claude -p` minimal avec les options d'un essai, dans une config et un dossier vides.
    Sans ANTHROPIC_API_KEY ni CLAUDE_CODE_OAUTH_TOKEN, les identifiants OAuth de ~/.claude."""
    binary = binary or shutil.which(
        "claude", path=f"{Path.home() / '.local' / 'bin'}{os.pathsep}{env.get('PATH', '')}")
    if binary is None or shutil.which(binary) is None:
        return ModelCheck(True, "`claude` absent de cette machine : pre-controle ignore "
                          "(les essais s'executent ailleurs)", skipped=True)
    with tempfile.TemporaryDirectory(prefix="bench-claude-") as cfg_dir, \
            tempfile.TemporaryDirectory(prefix="bench-preflight-") as work:
        if not (env.get("ANTHROPIC_API_KEY") or env.get("CLAUDE_CODE_OAUTH_TOKEN")):
            cred = Path.home() / ".claude" / ".credentials.json"
            if cred.is_file():
                shutil.copy2(cred, Path(cfg_dir) / ".credentials.json")
        argv = [binary, *claude_argv("Reponds uniquement par le mot OK.", model)[1:]]
        try:
            r = subprocess.run(argv, cwd=work, env=_claude_env(env, cfg_dir, work),
                               capture_output=True, text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL, check=False)
        except subprocess.TimeoutExpired:
            return ModelCheck(False, f"`claude` n'a pas repondu en {timeout} s (reseau ? "
                              "api.anthropic.com joignable ?)")
    res = _result_event(r.stdout)
    if res is not None and not res.get("is_error") and r.returncode == 0:
        return ModelCheck(True, f"claude OK avec le modele `{model}`")
    if res is not None:
        text = _one_line(str(res.get("result") or ""))
    else:
        text = _one_line(r.stderr) or f"aucune reponse (code de sortie {r.returncode})"
    return ModelCheck(False, f"claude refuse la requete (modele `{model}`) : {text}"
                      + claude_model_hint(model))


def _model_ids(payload) -> list[str]:
    items = payload.get("data") if isinstance(payload, dict) else payload
    ids = []
    for it in items or []:
        if isinstance(it, dict) and it.get("id"):
            ids.append(str(it["id"]))
        elif isinstance(it, str):
            ids.append(it)
    return ids


def undeclared_in_bench(model_id: str, configs_dir: Path = CONFIGS_DIR) -> str:
    """Message si le modele, servi par la passerelle, manque a `provider.onyxia.models` de
    configs/c0_bare/opencode.json : OpenCode le refuse alors (exit 1, zero token) alors que
    `/models` le liste. Vide si le modele est declare ou si la config n'est pas lisible."""
    try:
        cfg = json.loads((configs_dir / "c0_bare" / "opencode.json").read_text(encoding="utf-8"))
        declared = cfg["provider"]["onyxia"]["models"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    if model_id in declared:
        return ""
    return (f"modele `{model_id}` servi par la passerelle mais non declare dans "
            f"`provider.onyxia.models` de configs/c0_bare/opencode.json "
            f"(declares : {', '.join(sorted(declared))}) : OpenCode le refuserait "
            "(exit 1, zero token).")


def _http_error_text(e: urllib.error.HTTPError) -> str:
    """Message d'erreur de la reponse (`error.message` d'une API OpenAI/LiteLLM, sinon le corps
    brut), sur une ligne."""
    try:
        raw = e.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    try:
        err = json.loads(raw).get("error")
        raw = str(err.get("message") if isinstance(err, dict) else err or raw)
    except (ValueError, AttributeError):
        pass
    return _one_line(raw, 200)


def _key_hint(code: int, api_key: str) -> str:
    if code not in (401, 403):
        return ""
    return (" : cle du Secret refusee par la passerelle (via le mandataire)"
            if api_key == PROXY_DUMMY_KEY else " : cle refusee")


def _completion_probe(base_url: str, api_key: str, model_id: str, timeout: int) -> ModelCheck:
    """POST {base}/chat/completions, un jeton : le modele liste repond-il vraiment ?"""
    body = json.dumps({"model": model_id, "max_tokens": 1,
                       "messages": [{"role": "user", "content": "ok"}]}).encode()
    req = urllib.request.Request(base_url.rstrip("/") + "/chat/completions", data=body,
                                 headers={"Authorization": f"Bearer {api_key}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:   # URL de la config du job
            resp.read()
    except urllib.error.HTTPError as e:
        detail = _http_error_text(e)
        return ModelCheck(False, f"modele `{model_id}` liste mais inutilisable : "
                          f"chat/completions -> HTTP {e.code}{_key_hint(e.code, api_key)}"
                          f"{' : ' + detail if detail else ''}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return ModelCheck(False, f"modele `{model_id}` liste mais sans reponse a une completion "
                          f"d'un jeton ({timeout} s) : {_one_line(str(e), 200)}")
    return ModelCheck(True, f"passerelle OK, modele `{model_id}` repond")


def check_opencode(model: str, env: Mapping[str, str], *, configs_dir: Path = CONFIGS_DIR,
                   timeout: int = 20, completion_timeout: int = 60) -> ModelCheck:
    """GET {base}/models (API OpenAI-compatible) : la passerelle repond-elle, la cle est-elle
    acceptee, le modele existe-t-il ? Puis une completion d'un jeton : le modele liste
    repond-il ? Fournisseurs `onyxia` et `custom` seulement."""
    provider, _, model_id = model.partition("/")
    if not model_id:
        return ModelCheck(False, f"modele `{model}` : forme attendue `provider/model` "
                          "(ex. onyxia/qwen3-8-27b)")
    if provider not in ("onyxia", "custom"):
        return ModelCheck(True, f"fournisseur `{provider}` : pre-controle ignore", skipped=True)
    prefix = "OPENCODE_ONYXIA" if provider == "onyxia" else "OPENCODE_CUSTOM"
    base_url, api_key = env.get(f"{prefix}_BASE_URL"), env.get(f"{prefix}_API_KEY")
    if not base_url or not api_key:
        return ModelCheck(False, f"{prefix}_BASE_URL / {prefix}_API_KEY manquants")
    req = urllib.request.Request(base_url.rstrip("/") + "/models",
                                 headers={"Authorization": f"Bearer {api_key}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:   # URL de la config du job
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return ModelCheck(True, f"{base_url}/models absent (HTTP 404) : liste des modeles "
                              "non verifiable, pre-controle ignore", skipped=True)
        return ModelCheck(False, f"{base_url}/models -> HTTP {e.code}{_key_hint(e.code, api_key)}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return ModelCheck(False, f"{base_url} injoignable : {_one_line(str(e), 200)}")
    except json.JSONDecodeError:
        return ModelCheck(True, f"{base_url}/models ne rend pas du JSON : liste des modeles "
                          "non verifiable, pre-controle ignore", skipped=True)
    ids = _model_ids(payload)
    if model_id in ids:
        undeclared = undeclared_in_bench(model_id, configs_dir) if provider == "onyxia" else ""
        if undeclared:
            return ModelCheck(False, undeclared)
        return _completion_probe(base_url, api_key, model_id, completion_timeout)
    shown = ", ".join(sorted(ids)[:10]) or "(liste vide)"
    return ModelCheck(False, f"modele `{model_id}` absent de {base_url}/models ; "
                      f"disponibles : {shown}{' ...' if len(ids) > 10 else ''}")


# ---------------------------------------------------------------------------------------------
class _BenchOptions(InstalledAgentOptions):
    """Champs communs, ajoutes aux options de chaque agent Harbor."""

    bench_config: str = Field(description="Barreau de configs/ladder.yaml (C0..C4).")
    configs_dir: str | None = Field(default=None,
                                    description="Dossier configs/ (defaut : celui du depot).")


class BenchOpenCodeOptions(_BenchOptions, OpenCodeV2Options):
    idle_stop_sec: float = Field(
        default=DEFAULT_IDLE_STOP_SEC, ge=0,
        description="Arret d'opencode apres ce temps a n'attendre qu'un shell en arriere-plan "
                    "(bench/opencode_watch.py) ; 0 : jamais.")


class BenchClaudeCodeOptions(_BenchOptions, ClaudeCodeOptions):
    pass


class _BenchAgent:
    """Logique commune ; a placer AVANT la classe Harbor dans les bases."""

    MODEL_CONNECTION = None
    ERROR_PATTERNS: ClassVar[list[ErrorPattern]] = [*BaseInstalledAgent.ERROR_PATTERNS,
                                                    *EXTRA_ERROR_PATTERNS]
    AGENT: ClassVar[str]          # cle de bench.core.transcripts.AGENTS
    BINARY: ClassVar[str]
    CONFIG_DIR: ClassVar[str]     # dossier ou la config du barreau est rendue
    # La classification de Harbor (`_classify_exec_error`) ne voit que ce texte de commande :
    # pour Claude, la forme `--output-format=stream-json` active son filtre d'evenements.
    CLASSIFY_COMMAND: ClassVar[str]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # Le binaire vient de l'image (ou de l'hote en local) : jamais d'installation par trial.
        # BaseInstalledAgent passe `skip_install` explicitement aux options : un defaut de
        # modele n'y suffit pas.
        kwargs.setdefault("skip_install", True)
        super().__init__(*args, **kwargs)
        self._configs_dir = Path(self.options.configs_dir or CONFIGS_DIR)
        self._base, ladder = load_ladder(self._configs_dir)
        if self.options.bench_config not in ladder:
            raise ValueError(f"bench_config inconnu : {self.options.bench_config!r} "
                             f"(barreaux : {', '.join(ladder)})")
        self._config = ladder[self.options.bench_config]
        self._layer_files: dict[str, str] = {}

    # ------------------------------------------------------------------ identite
    @classmethod
    def resolve_model_connection_config(cls, model_name, resolve_env,
                                        **connection_kwargs) -> ResolvedModelConnection:
        """Aucune connexion resolue par Harbor (ClaudeCode ne gere pas MODEL_CONNECTION=None)."""
        return ResolvedModelConnection()

    @classmethod
    def check_model_credentials(cls, connection, *, kwargs, env, explicit_env=None) -> None:
        """Pre-controle de `harbor run` (cf. docstring du module). `env` = env de l'hote +
        `agents[].env` resolu : les cles memes que recevront les essais."""
        model = kwargs.get("model_name") or ""
        if (cls.AGENT, model) in _CHECKED:
            return
        wrong = agent_mismatch(cls.AGENT, model)
        res = ModelCheck(False, wrong) if wrong else cls._check_model(model, env, kwargs)
        if not res.ok:
            raise ValueError(f"pre-controle {cls.name()} refuse (modele `{model}`), aucun essai "
                             f"lance : {res.message}")
        # une ligne visible (journaux Argo) : le logger de Harbor n'affiche pas le niveau info
        print(f"[bench] pre-controle {cls.name()}{' ignore' if res.skipped else ''} : "
              f"{res.message}", file=sys.stderr)
        _CHECKED.add((cls.AGENT, model))

    @classmethod
    def _check_model(cls, model: str, env: Mapping[str, str],
                     kwargs: Mapping[str, object]) -> ModelCheck:
        raise NotImplementedError

    def to_agent_info(self) -> AgentInfo:
        # Harbor agrege ses statistiques par nom d'agent : un nom par barreau, sinon C0..C4
        # se melangent dans `harbor view` et le resume du job.
        info = super().to_agent_info()
        return info.model_copy(update={"name": f"{self.name()}-{self._config.id}"})

    # ------------------------------------------------------------------ preparation
    async def install(self, environment: BaseEnvironment) -> None:
        raise BenchAgentMissingError(
            f"{self.name()} n'installe rien : le binaire {self.BINARY!r} doit etre dans l'image")

    async def configure(self, environment: BaseEnvironment) -> None:
        probe = await environment.exec(f"{self._path_prefix()}command -v {self.BINARY}")
        if probe.return_code != 0:
            raise BenchAgentMissingError(f"{self.BINARY!r} absent de l'environnement")
        await self._check_binary(environment)
        with tempfile.TemporaryDirectory(prefix="bench-layers-") as tmp:
            self._layer_files = self._render(Path(tmp))
            reset = await environment.exec(
                f"rm -rf {shlex.quote(self.CONFIG_DIR)} && mkdir -p {shlex.quote(self.CONFIG_DIR)}")
            if reset.return_code != 0:
                raise RuntimeError(f"preparation de {self.CONFIG_DIR} impossible : {reset.stderr}")
            await environment.upload_dir(tmp, self.CONFIG_DIR)

    async def _check_binary(self, environment: BaseEnvironment) -> None:
        """Controle du binaire present avant de rendre les couches."""

    def _render(self, dest: Path) -> dict[str, str]:
        raise NotImplementedError

    def _path_prefix(self) -> str:
        return ""

    # ------------------------------------------------------------------ execution
    def _argv(self, instruction: str) -> list[str]:
        raise NotImplementedError

    def _env(self) -> dict[str, str]:
        raise NotImplementedError

    def _meta(self, **extra: Any) -> dict[str, Any]:
        return {"agent": self.AGENT, "config": self._config.id, "layers": self._config.layers,
                "model": self.model_name, "binary_version": self.version(),
                "config_dir": self.CONFIG_DIR, "layer_digest": tree_digest(self._layer_files),
                "layer_files": self._layer_files, **extra}

    async def _write_meta(self, environment: BaseEnvironment, meta: dict[str, Any]) -> None:
        local = self.logs_dir / AGENT_META
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        await environment.upload_file(local, (AGENT_LOGS / AGENT_META).as_posix())

    async def _memory(self, environment: BaseEnvironment) -> dict[str, int]:
        """Pic memoire du conteneur et nombre de kills OOM (cgroup v2), apres l'agent : pour
        savoir a quelle distance de la limite du pod tournent les essais (phase 6 : des pods
        agents tues par SIGKILL). Vide si illisible ou si le conteneur est deja mort."""
        try:
            res = await environment.exec(
                "cat /sys/fs/cgroup/memory.peak 2>/dev/null; echo; "
                "grep -E '^(max|oom|oom_kill) ' /sys/fs/cgroup/memory.events 2>/dev/null",
                timeout_sec=30)
        except Exception:  # noqa: BLE001 - conteneur mort : rien a lire
            return {}
        out: dict[str, int] = {}
        for line in res.stdout.splitlines():
            parts = line.split()
            if len(parts) == 1 and parts[0].isdigit():
                out["memory_peak_bytes"] = int(parts[0])
            elif len(parts) == 2 and parts[1].isdigit():
                # max : fois ou le plafond a ete atteint (recuperation forcee) ; oom : OOM dus
                # au plafond du conteneur (et non a la memoire du noeud) ; oom_kill : processus tues
                key = {"max": "memory_max_hits", "oom": "cgroup_ooms",
                       "oom_kill": "oom_kills"}.get(parts[0])
                if key:
                    out[key] = int(parts[1])
        return out

    async def _fetch(self, environment: BaseEnvironment, name: str, *,
                     optional: bool = False) -> str:
        local = self.logs_dir / name
        try:
            await environment.download_file((AGENT_LOGS / name).as_posix(), local)
        except Exception as e:  # noqa: BLE001 - fichier absent si l'agent n'a meme pas demarre
            if not optional:
                self.logger.warning(f"{name} non recupere : {e}")
            return ""
        return local.read_text(encoding="utf-8", errors="replace")

    async def _run_extras(self, environment: BaseEnvironment) -> dict[str, Any]:
        """Champs propres a un agent, ajoutes a `bench-agent.json` apres le run."""
        return {}

    async def run(self, instruction: str, environment: BaseEnvironment,
                  context: AgentContext) -> None:
        if not self.model_name:
            raise ValueError(f"{self.name()} : model_name requis")
        if len(instruction.encode()) > MAX_ARGV_PROMPT:
            raise ValueError("instruction trop longue pour etre passee en argument")
        argv = self._argv(instruction)
        out = shlex.quote((AGENT_LOGS / TRANSCRIPT).as_posix())
        err = shlex.quote((AGENT_LOGS / STDERR).as_posix())
        rc_file = shlex.quote((AGENT_LOGS / EXIT_CODE).as_posix())
        # stdout va au fichier ET revient par l'exec : si le conteneur meurt (OOM : Kubernetes
        # tue tout le conteneur), le fichier est perdu mais la partie deja diffusee reste lisible.
        command = (f"( {self._path_prefix()}{shlex.join(argv)} </dev/null 2>{err}; "
                   f"echo $? >{rc_file} ) | tee {out}; "
                   f'rc=$(cat {rc_file} 2>/dev/null); exit "${{rc:-1}}"')
        shown = [a if a != instruction else "<instruction>" for a in argv]
        await self._write_meta(environment, self._meta(argv=shown, env=self._env()))

        t0 = time.monotonic()
        result = await environment.exec(command, env=self._env())
        agent_s = round(time.monotonic() - t0, 3)

        stdout, stderr = await self._fetch(environment, TRANSCRIPT), await self._fetch(
            environment, STDERR)
        streamed = False
        if not stdout and result.stdout:
            # fichier illisible (conteneur mort) : la copie diffusee par l'exec en tient lieu,
            # et devient le transcript de l'essai (ingest, `harbor view`)
            stdout, streamed = result.stdout, True
            (self.logs_dir / TRANSCRIPT).write_text(stdout, encoding="utf-8")
        transcript = parse_transcript(self.AGENT, stdout)
        cause = None
        if not did_work(transcript):
            cause = self._classify_exec_error(
                self.CLASSIFY_COMMAND, SimpleNamespace(return_code=result.return_code,
                                                       stdout=stdout, stderr=stderr))
        failure = failure_for(result.return_code, transcript, cause)
        meta = self._meta(
            argv=shown, env=self._env(), exit_code=result.return_code, agent_s=agent_s,
            assistant_turns=transcript.assistant_turns, tokens_total=transcript.tokens_total,
            outcome=type(failure).__name__ if failure else "ok",
            transcript_from_exec=streamed, **await self._run_extras(environment),
            **await self._memory(environment))
        try:
            await self._write_meta(environment, meta)
        except Exception as e:  # noqa: BLE001 - la classification prime sur le televersement
            # Conteneur mort (OOM : avec cgroup v2, Kubernetes tue TOUT le conteneur, `sleep`
            # compris - constate en phase 6) : la copie locale de bench-agent.json est a jour,
            # et l'exception a lever reste celle de la fin de run, pas celle du televersement.
            self.logger.warning(f"{AGENT_META} non televerse : {e}")
        if failure is not None:
            raise failure

    def populate_context_post_run(self, context: AgentContext) -> None:
        super().populate_context_post_run(context)
        if context.n_input_tokens:
            return   # deja rempli par l'agent Harbor (trajectoire opencode)
        path = self.logs_dir / TRANSCRIPT
        if not path.exists():
            return
        t = parse_transcript(self.AGENT, path.read_text(encoding="utf-8", errors="replace"))
        context.n_input_tokens = t.tokens_in
        context.n_cache_tokens = t.tokens_cache_read
        context.n_output_tokens = t.tokens_out + t.tokens_reasoning
        context.cost_usd = t.cost or None


class BenchOpenCode(_BenchAgent, OpenCodeV2):
    AGENT = "opencode"
    BINARY = "opencode"
    CONFIG_DIR = f"{OPENCODE_XDG_CONFIG}/opencode"
    CLASSIFY_COMMAND = "opencode run --format json"
    _OUTPUT_FILENAME = TRANSCRIPT       # lu par OpenCodeV2.populate_context_post_run
    options_model = BenchOpenCodeOptions

    @staticmethod
    def name() -> str:
        return "bench-opencode"

    def get_version_command(self) -> str:
        # Le binaire que lance run() : `opencode` du PATH. OpenCodeV2 chercherait d'abord son
        # installation privee puis l'alias `opencode2`, qui peuvent differer.
        return f"{self.BINARY} --version"

    @classmethod
    def _check_model(cls, model, env, kwargs) -> ModelCheck:
        return check_opencode(model, env, configs_dir=Path(kwargs.get("configs_dir") or CONFIGS_DIR))

    async def _check_binary(self, environment: BaseEnvironment) -> None:
        # parse_version d'OpenCodeV2 refuse une 1.x, et _detect_version rend alors None : un
        # essai sur une vieille image s'arrete ici au lieu de tourner sous un autre opencode.
        if await self._detect_version(environment) is None:
            raise BenchAgentMissingError(
                f"opencode 2.x requis : `{self.get_version_command()}` n'en donne pas une")

    def _render(self, dest: Path) -> dict[str, str]:
        return render_opencode(self._config, self._configs_dir, self._base, dest, self.model_name)

    @property
    def _watched(self) -> bool:
        return self.options.idle_stop_sec > 0

    async def configure(self, environment: BaseEnvironment) -> None:
        await super().configure(environment)
        if not self._watched:
            return
        probe = await environment.exec("command -v python3")
        if probe.return_code != 0:
            raise BenchAgentMissingError(
                "python3 absent de l'environnement (bench/opencode_watch.py ; "
                "idle_stop_sec=0 pour s'en passer)")
        await environment.upload_file(OPENCODE_WATCH_SRC, OPENCODE_WATCH)

    def _argv(self, instruction: str) -> list[str]:
        # --agent build : sans lui, opencode retombe sur `default_agent` ("plan" dans la config
        # onyxia, qui refuse toute edition).
        argv = ["opencode", "run", "--agent", "build", "-m", self.model_name, "--format", "json",
                instruction]
        if not self._watched:
            return argv
        return ["python3", OPENCODE_WATCH, "--idle-stop-sec", f"{self.options.idle_stop_sec:g}",
                "--marker", (AGENT_LOGS / IDLE_STOP).as_posix(), "--", *argv]

    async def _run_extras(self, environment: BaseEnvironment) -> dict[str, Any]:
        if not self._watched:
            return {}
        raw = await self._fetch(environment, IDLE_STOP, optional=True)
        try:
            stop = json.loads(raw) if raw.strip() else None
        except ValueError:
            stop = {"unreadable": raw[:_MSG_MAX]}
        return {"idle_stop_sec": self.options.idle_stop_sec, "idle_stopped": stop is not None,
                "idle_stop": stop}

    def _env(self) -> dict[str, str]:
        # XDG_CONFIG_HOME isole aussi la config opencode-onyxia cuite dans l'image (~/.config).
        # OPENCODE_DISABLE_AUTOUPDATE : la version de l'image ne doit pas changer pendant un run.
        return {"XDG_CONFIG_HOME": OPENCODE_XDG_CONFIG, "XDG_DATA_HOME": OPENCODE_XDG_DATA,
                "CI": "1", "OPENCODE_DISABLE_AUTOUPDATE": "1"}


class BenchClaudeCode(_BenchAgent, ClaudeCode):
    AGENT = "claude"
    BINARY = "claude"
    CONFIG_DIR = CLAUDE_CONFIG_DIR
    CLASSIFY_COMMAND = "claude --output-format=stream-json"
    options_model = BenchClaudeCodeOptions

    @staticmethod
    def name() -> str:
        return "bench-claude"

    def _render(self, dest: Path) -> dict[str, str]:
        return render_claude(self._config, self._configs_dir, dest)

    @classmethod
    def _check_model(cls, model, env, kwargs) -> ModelCheck:
        return check_claude(model, env)

    def _path_prefix(self) -> str:
        # l'installeur officiel depose `claude` dans ~/.local/bin
        return 'PATH="$HOME/.local/bin:$PATH" '

    def _argv(self, instruction: str) -> list[str]:
        return claude_argv(instruction, self.model_name)

    def _env(self) -> dict[str, str]:
        # DISABLE_AUTOUPDATER : la version de l'image ne doit pas changer en cours de run.
        return {"CLAUDE_CONFIG_DIR": CLAUDE_CONFIG_DIR, "DISABLE_AUTOUPDATER": "1"}
