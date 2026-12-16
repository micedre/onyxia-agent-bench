"""Pilotage de Claude Code en mode headless (`claude -p`).

ClaudeCodeDriver : meme contrat que RealOpenCodeDriver (BaseDriver.run -> RunResult), pour
comparer un modele frontier au modele auto-heberge sur les memes taches, graders et seeds, en
isolation "legere" (sous-repertoire + git sur l'hote). PodClaudeDriver (en bas) : meme chose dans un
Job k8s ephemere (`--isolation pod`), le binaire `claude` etant installe au demarrage du pod s'il
manque de l'image.

Format `--output-format stream-json --verbose` : nd-JSON, un objet par ligne.
  {"type":"system","subtype":"init", ...}
  {"type":"assistant","message":{"content":[{"type":"text","text":"..."},
                                            {"type":"tool_use","id":"toolu_..","name":"Bash",
                                             "input":{...}}],
                                 "usage":{"input_tokens":..,"output_tokens":..,
                                          "cache_read_input_tokens":..,
                                          "cache_creation_input_tokens":..}}}
  {"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"toolu_..",
                                        "content":"..."|[{"type":"text","text":".."}],
                                        "is_error":bool}]}}
  {"type":"result","subtype":"success|error_*","is_error":bool,"num_turns":N,
   "total_cost_usd":x,"usage":{...},"permission_denials":[...]}
Un message `assistant` = un tour LLM. Comme pour opencode, `tokens_in` somme l'entree de chaque
tour (cache inclus : `input_tokens` + `cache_read` + `cache_creation`), donc `tokens_total` reste
comparable d'un agent a l'autre ; `tokens_cache_read` est aussi expose a part.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from bench.cellenv import GIT_IDENTITY_ENV
from bench.opencode_driver import BaseDriver, PodOpenCodeDriver
from bench.schema import RunResult, Transcript
from bench.transcripts import parse_claude_stream

# Version de Claude Code testee avec ce harnais (format stream-json, flags). Epinglee par defaut
# en mode pod : l'installation a chaque cellule ferait sinon deriver la version entre deux runs.
DEFAULT_POD_CLAUDE_VERSION = "2.1.286"
POD_CLAUDE_INSTALLER = "https://claude.ai/install.sh"
# L'installeur officiel depose le binaire dans $HOME/.local/bin (sans root). Les images Onyxia
# n'embarquent ni node ni npm : le paquet npm (Node >= 22, postinstall `node install.cjs`) n'y
# est pas installable, l'installeur natif n'a besoin que de curl et bash. Il telecharge ~240 Mo
# (mesure : ~1 min 45 s sur un pod du cluster) : prevoir une image qui embarque `claude` pour
# les gros runs (l'installation est alors sautee).
POD_CLAUDE_BIN_DIR = "$HOME/.local/bin"
POD_CLAUDE_CONFIG_DIR = "/tmp/bench-claude-config"
POD_INSTALL_TIMEOUT_S = 300

def build_command(binary: str, prompt: str, model: str) -> list[str]:
    cmd = [binary, "-p", prompt, "--output-format", "stream-json", "--verbose",
           "--model", model,
           # n'utiliser que le .claude/settings.json du workspace (permissions ecrites par
           # bench/agents.py, jamais ~/.claude/settings.json) et aucun serveur MCP herite :
           # seules nos couches doivent varier entre C0 et C4.
           "--setting-sources", "project", "--strict-mcp-config",
           "--no-session-persistence"]
    return cmd


def isolated_config_dir() -> str:
    """CLAUDE_CONFIG_DIR temporaire : sans ca, les skills/CLAUDE.md/agents utilisateur de
    ~/.claude s'appliquent a TOUTES les cellules, C0 compris (meme piege que XDG_* pour
    opencode). Sans ANTHROPIC_API_KEY ni CLAUDE_CODE_OAUTH_TOKEN, on recopie les identifiants
    OAuth pour rester authentifie."""
    d = tempfile.mkdtemp(prefix="bench-claude-")
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")):
        cred = Path.home() / ".claude" / ".credentials.json"
        if cred.is_file():
            shutil.copy2(cred, Path(d) / ".credentials.json")
    return d


def subprocess_env(config_dir: str, workspace: Path | None = None,
                   extra: dict | None = None) -> dict:
    """Environnement d'un `claude -p` lance par le harnais : celui du processus, sans le contexte
    d'une session Claude Code parente (mais en gardant le jeton OAuth, qui authentifie la cellule),
    avec un CLAUDE_CONFIG_DIR isole."""
    env = os.environ.copy()
    env.update(extra or {})
    for k in [k for k in env if (k.startswith("CLAUDE_CODE_") and k != "CLAUDE_CODE_OAUTH_TOKEN")
              or k in ("CLAUDECODE", "CLAUDE_PID")]:
        env.pop(k)
    if workspace is not None:
        env["PWD"] = str(workspace)
    env["CLAUDE_CONFIG_DIR"] = config_dir
    return env


class ClaudeCodeDriver(BaseDriver):
    name = "claude"

    def __init__(self, binary: str = "claude", extra_env: dict | None = None):
        self.binary = binary
        self.extra_env = extra_env or {}

    def run(self, task, workspace, model, seed, config_id) -> RunResult:
        cfg_dir = isolated_config_dir()
        env = subprocess_env(cfg_dir, workspace, {**GIT_IDENTITY_ENV, **self.extra_env})
        cmd = build_command(self.binary, task.prompt, model)
        t0 = time.time()
        timed_out = False
        rc = 0
        out, err = "", ""

        def _decode(x: bytes | str | None) -> str:
            return x.decode("utf-8", errors="replace") if isinstance(x, bytes) else (x or "")

        try:
            try:
                r = subprocess.run(cmd, cwd=workspace, env=env, capture_output=True, text=True,
                                   timeout=task.timeout_s, stdin=subprocess.DEVNULL)
                rc, out, err = r.returncode, r.stdout, r.stderr
            except subprocess.TimeoutExpired as e:
                timed_out = True
                rc = 124
                out = _decode(e.stdout)
                err = _decode(e.stderr) + "\n[TIMEOUT]"
            except FileNotFoundError:
                return RunResult(task.id, config_id, model, seed, workspace, Transcript(text=""),
                                 exit_code=127, wall_clock_s=0.0,
                                 error=f"binaire '{self.binary}' introuvable (Claude Code installe ?)")
        finally:
            shutil.rmtree(cfg_dir, ignore_errors=True)
        dt = time.time() - t0
        transcript = parse_claude_stream(out)
        if err:
            transcript.raw_stdout += "\n[STDERR]\n" + err
        res = RunResult(task.id, config_id, model, seed, workspace, transcript,
                        exit_code=rc, timed_out=timed_out, wall_clock_s=dt,
                        error=None if rc == 0 else f"exit={rc}")
        res.agent_s = dt
        return res


# --------------------------------------------------------------------------------------
class PodClaudeDriver(PodOpenCodeDriver):
    """`claude -p` dans un Job/pod k8s ephemere (`--isolation pod --agent claude`).

    Tout le cycle de vie (Job, push/pull du workspace, timeout, nettoyage) est celui de
    PodOpenCodeDriver ; seuls changent le binaire, la preparation du pod, la commande et le
    parseur. Authentification : `CLAUDE_CODE_OAUTH_TOKEN` arrive par le Secret du run (`envFrom`)
    et est herite par `kubectl exec` - il n'apparait JAMAIS dans la ligne de commande.

    Le binaire est installe au demarrage du pod s'il manque (installeur officiel, dans $HOME : pas
    besoin d'etre root). Cette duree est hors `agent_s`. Une installation en echec rend une cellule `never_ran`
    (exclue des moyennes), pas un zero attribue a l'agent.
    """
    name = "pod-claude"
    agent_binary = "claude"

    def __init__(self, *args, claude_version: str = DEFAULT_POD_CLAUDE_VERSION,
                 install_cmd: str | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.claude_version = claude_version
        self.install_cmd = install_cmd or (
            f"curl -fsSL {POD_CLAUDE_INSTALLER} | bash -s {shlex.quote(claude_version)}")

    def _path(self) -> str:
        return f"{POD_CLAUDE_BIN_DIR}:$PATH"

    def prepare_pod(self, pod: str, workspace: Path) -> str | None:
        probe = f"PATH={self._path()} command -v claude"
        if self._sh(pod, probe, timeout=15).returncode == 0:
            return None  # deja dans l'image (ou deja installe)
        try:
            r = self._sh(pod, self.install_cmd, timeout=POD_INSTALL_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return f"installation de claude : timeout apres {POD_INSTALL_TIMEOUT_S}s"
        if r.returncode != 0:
            tail = ((r.stderr or "") + (r.stdout or "")).strip()[-500:]
            return (f"installation de claude echouee (curl/bash absents de '{self.image}', ou "
                    f"pas d'acces reseau a claude.ai / downloads.claude.ai ?) : {tail}")
        if self._sh(pod, probe, timeout=15).returncode != 0:
            return (f"claude introuvable apres l'installation (`{self.install_cmd}`) : "
                    f"le binaire n'est ni dans {POD_CLAUDE_BIN_DIR} ni dans le PATH")
        return None

    def _sh(self, pod: str, cmd: str, *, timeout: float):
        return subprocess.run(["kubectl", "exec", pod, "-n", self.namespace, "--", "sh", "-c", cmd],
                              capture_output=True, text=True, timeout=timeout)

    def exec_command(self, task, model) -> str:
        # CLAUDE_CONFIG_DIR hors de pod_workdir (dossier pousse/rapatrie tel quel) et isole une
        # eventuelle ~/.claude cuite dans l'image, qui s'appliquerait sinon a C0 aussi.
        # stdin ferme : `claude -p` attend sinon des donnees sur stdin.
        # DISABLE_AUTOUPDATER : la version installee est epinglee, elle ne doit pas se mettre a
        # jour en cours de run (les cellules d'un meme run doivent partager la meme version).
        claude_cmd = shlex.join(build_command("claude", task.prompt, model))
        return (f"cd {shlex.quote(self.pod_workdir)} && PATH={self._path()} "
                f"CLAUDE_CONFIG_DIR={shlex.quote(POD_CLAUDE_CONFIG_DIR)} DISABLE_AUTOUPDATER=1 "
                f"timeout {task.timeout_s}s {claude_cmd} < /dev/null")

    def parse(self, out: str) -> Transcript:
        return parse_claude_stream(out)
