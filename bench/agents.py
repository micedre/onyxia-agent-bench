"""Agents Harbor du banc : opencode et Claude Code, avec un barreau C0..C4 de configs/ladder.yaml.

Sous-classes minces des agents fournis par Harbor 0.28 (`BenchOpenCode`, `BenchClaudeCode`). Elles
heritent de la detection de version et, pour opencode, de la conversion de la sortie en
trajectoire (`harbor view`). Elles remplacent :

* `configure()` : verifie que le binaire est dans l'image, puis rend la config du barreau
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
* la classification des fins de run, calee sur les statuts de l'ancien harnais (cell_status,
  tag legacy-harness-v0), voir `failure_for()` et `BENCH_ERROR_POLICY`.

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

import asyncio
import json
import re
import shlex
import tempfile
import time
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
from harbor.agents.installed.opencode import OpenCode, OpenCodeOptions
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

CONFIGS_DIR = PACKAGE_ROOT / "configs"
AGENT_LOGS = EnvironmentPaths.agent_dir            # /logs/agent
TRANSCRIPT = AGENT_TRANSCRIPT
STDERR = AGENT_STDERR
EXIT_CODE = "bench-agent.rc"     # code de sortie de l'agent, a travers le `| tee` (dash : pas de pipefail)
MEMORY_LOG = "bench-memory.log"  # releves memoire pendant l'agent (diffuses, et copie dans le pod)
SAMPLE_EVERY_S = 2
SAMPLE_MAX_CHARS = 1500

OPENCODE_XDG_CONFIG = "/tmp/bench-xdg-config"     # memes chemins que l'ancien driver pod
OPENCODE_XDG_DATA = "/tmp/bench-xdg-data"
CLAUDE_CONFIG_DIR = "/tmp/bench-claude-config"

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


def memory_sampler_command(rc_file: str, log_file: str) -> str:
    """Releve memoire du conteneur toutes les SAMPLE_EVERY_S secondes, jusqu'a la fin de l'agent
    (apparition de `rc_file`). Diffuse par son propre exec, il survit a la mort du conteneur
    (OOM, phase 6) ; recopie dans `log_file` (dossier des logs de l'agent, rapatrie par Harbor),
    il survit aussi a l'annulation de l'agent (delai depasse). Un releve = une ligne
    `--- <epoch> current=<octets> anon <octets> file <octets>` (cgroup v2 : `anon` = memoire non
    recuperable, `file` = cache de pages) puis les plus gros processus
    (pid ppid rss_kio age_s cpu_s args) : le temps CPU distingue un agent qui attend le modele
    d'un agent qui tourne a vide (opencode 1.18.29 : un coeur plein pendant l'attente)."""
    return (
        "while :; do "
        'echo "--- $(date +%s) current=$(cat /sys/fs/cgroup/memory.current 2>/dev/null) '
        "$(grep -E '^(anon|file) ' /sys/fs/cgroup/memory.stat 2>/dev/null | tr '\\n' ' ')\"; "
        "ps -eo pid=,ppid=,rss=,etimes=,times=,args= --sort=-rss 2>/dev/null "
        "| head -n 6 | cut -c1-200; "
        f"[ -e {rc_file} ] && break; sleep {SAMPLE_EVERY_S}; done | tee -a {log_file}")


def summarize_samples(text: str) -> dict[str, Any]:
    """Releve le plus charge et dernier releve (avant la mort du conteneur, s'il a ete tue)."""
    blocks = [b for b in re.split(r"(?m)^(?=--- )", text) if b.startswith("--- ")]
    if not blocks:
        return {}

    def current(block: str) -> int:
        m = re.match(r"--- \S+ current=(\d+)", block)
        return int(m.group(1)) if m else -1
    top = max(blocks, key=current)
    return {"memory_samples": len(blocks),
            "memory_top_sample": top.strip()[:SAMPLE_MAX_CHARS],
            "memory_last_sample": blocks[-1].strip()[:SAMPLE_MAX_CHARS]}


# ---------------------------------------------------------------------------------------------
class _BenchOptions(InstalledAgentOptions):
    """Champs communs, ajoutes aux options de chaque agent Harbor."""

    bench_config: str = Field(description="Barreau de configs/ladder.yaml (C0..C4).")
    configs_dir: str | None = Field(default=None,
                                    description="Dossier configs/ (defaut : celui du depot).")


class BenchOpenCodeOptions(_BenchOptions, OpenCodeOptions):
    pass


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
        """Presence des cles : Harbor resout `agents[].env` au lancement du job."""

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
        with tempfile.TemporaryDirectory(prefix="bench-layers-") as tmp:
            self._layer_files = self._render(Path(tmp))
            reset = await environment.exec(
                f"rm -rf {shlex.quote(self.CONFIG_DIR)} && mkdir -p {shlex.quote(self.CONFIG_DIR)}")
            if reset.return_code != 0:
                raise RuntimeError(f"preparation de {self.CONFIG_DIR} impossible : {reset.stderr}")
            await environment.upload_dir(tmp, self.CONFIG_DIR)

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

    async def _sample_memory(self, environment: BaseEnvironment, rc_file: str) -> str:
        log_file = shlex.quote((AGENT_LOGS / MEMORY_LOG).as_posix())
        try:
            res = await environment.exec(memory_sampler_command(rc_file, log_file))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - diagnostic best-effort, n'arrete pas l'essai
            self.logger.warning(f"releves memoire impossibles : {e!r}")
            return ""
        return res.stdout or ""

    async def _fetch(self, environment: BaseEnvironment, name: str) -> str:
        local = self.logs_dir / name
        try:
            await environment.download_file((AGENT_LOGS / name).as_posix(), local)
        except Exception as e:  # noqa: BLE001 - fichier absent si l'agent n'a meme pas demarre
            self.logger.warning(f"{name} non recupere : {e}")
            return ""
        return local.read_text(encoding="utf-8", errors="replace")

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

        sampler = asyncio.create_task(self._sample_memory(environment, rc_file))
        t0 = time.monotonic()
        try:
            result = await environment.exec(command, env=self._env())
        except BaseException:
            sampler.cancel()     # delai depasse ou erreur : l'exec annule tue aussi le releveur
            raise
        agent_s = round(time.monotonic() - t0, 3)
        try:   # le releveur s'arrete seul a l'apparition de rc_file (ou avec le conteneur)
            samples = await asyncio.wait_for(sampler, timeout=SAMPLE_EVERY_S * 5 + 10)
        except TimeoutError:
            samples = ""
        if samples:
            (self.logs_dir / MEMORY_LOG).write_text(samples, encoding="utf-8")
        else:   # flux perdu : la copie ecrite dans le pod, si le conteneur vit encore
            samples = await self._fetch(environment, MEMORY_LOG)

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
            transcript_from_exec=streamed, **summarize_samples(samples),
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


class BenchOpenCode(_BenchAgent, OpenCode):
    AGENT = "opencode"
    BINARY = "opencode"
    CONFIG_DIR = f"{OPENCODE_XDG_CONFIG}/opencode"
    CLASSIFY_COMMAND = "opencode run --format json"
    _OUTPUT_FILENAME = TRANSCRIPT       # lu par OpenCode.populate_context_post_run
    options_model = BenchOpenCodeOptions

    @staticmethod
    def name() -> str:
        return "bench-opencode"

    def _render(self, dest: Path) -> dict[str, str]:
        return render_opencode(self._config, self._configs_dir, self._base, dest, self.model_name)

    def _argv(self, instruction: str) -> list[str]:
        # --agent build : sans lui, opencode retombe sur `default_agent` ("plan" dans la config
        # onyxia, qui refuse toute edition).
        return ["opencode", "run", "--agent", "build", "-m", self.model_name, "--format", "json",
                instruction]

    def _env(self) -> dict[str, str]:
        # XDG_CONFIG_HOME isole aussi la config opencode-onyxia cuite dans l'image (~/.config).
        # OPENCODE_DISABLE_AUTOUPDATE : la version de l'image ne doit pas changer pendant un run
        # (reconnue par opencode 1.18 et 2.x).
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

    def _path_prefix(self) -> str:
        # l'installeur officiel depose `claude` dans ~/.local/bin
        return 'PATH="$HOME/.local/bin:$PATH" '

    def _argv(self, instruction: str) -> list[str]:
        # --setting-sources user : seul le settings.json du barreau (dans CLAUDE_CONFIG_DIR)
        # s'applique ; --strict-mcp-config : aucun serveur MCP herite.
        return ["claude", "-p", instruction, "--output-format", "stream-json", "--verbose",
                "--model", self.model_name, "--setting-sources", "user", "--strict-mcp-config",
                "--no-session-persistence"]

    def _env(self) -> dict[str, str]:
        # DISABLE_AUTOUPDATER : la version de l'image ne doit pas changer en cours de run.
        return {"CLAUDE_CONFIG_DIR": CLAUDE_CONFIG_DIR, "DISABLE_AUTOUPDATER": "1"}
