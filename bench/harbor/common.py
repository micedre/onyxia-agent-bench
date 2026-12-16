"""Conventions communes aux sandboxes du banc (onyxia-k8s et local).

Deux roles, distingues par `BENCH_SANDBOX_ROLE` dans l'env de l'environnement de la tache
(`[environment].env` pour l'agent, `[verifier.environment].env` pour le verifier) :

* agent : recoit les cles de l'agent (et elles seules) et le workspace initial ;
* verifier : ni cle ni workspace initial - Harbor y restaure les artefacts collectes, le sandbox
  y depose le code de notation (`/opt/bench-lib`, bench/harbor/benchlib.py).

Chemins vus par les commandes (agents, test.sh) : toujours via `$BENCH_WORKDIR`,
`$BENCH_LOGS_DIR` et `$BENCH_LIB`, que le sandbox local traduit vers son arborescence temporaire
(dans un pod, ce sont les chemins conventionnels ci-dessous).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

ROLE_ENV = "BENCH_SANDBOX_ROLE"
ROLE_AGENT = "agent"
ROLE_VERIFIER = "verifier"

WORKDIR_ENV = "BENCH_WORKDIR"
LOGS_ENV = "BENCH_LOGS_DIR"
LIB_ENV = "BENCH_LIB"
IMAGE_ENV = "BENCH_IMAGE"      # image du sandbox (« local » hors pod), notee par le verifier
WORKDIR = "/tmp/bench-cell"    # [environment].workdir de toutes les taches
LOGS_DIR = "/logs"
LIB_DIR = "/opt/bench-lib"

# Fichiers echanges entre l'agent (bench/harbor/agents.py) et le verifier (grade_main.py) :
# dans `<logs>/agent/` (collectes comme artefacts, cf. task.toml), puis `<logs>/verifier/`.
AGENT_TRANSCRIPT = "bench-transcript.ndjson"
AGENT_STDERR = "bench-agent-stderr.txt"
AGENT_META = "bench-agent.json"
GRADE_REPORT = "grade_report.json"
REWARD = "reward.json"
# Dossiers de logs conventionnels de Harbor, crees au demarrage (sinon l'artefact
# conventionnel /logs/artifacts est note « failed », constate en phase 0).
LOG_SUBDIRS = ("/logs/agent", "/logs/verifier", "/logs/artifacts")

# Seules variables que le banc accepte de transmettre a un sandbox AGENT : de quoi appeler le
# modele, rien d'autre (jamais d'identifiants MLflow, S3 ou k8s - cf. README, « Identifiants »).
ALLOWED_SECRET_KEYS = frozenset({
    "OPENCODE_ONYXIA_BASE_URL", "OPENCODE_ONYXIA_API_KEY",
    "OPENCODE_CUSTOM_BASE_URL", "OPENCODE_CUSTOM_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",   # pas un secret : passerelle (ou faux modele de test) pour Claude Code
})


def detect_role(task_env: Mapping[str, str] | None, session_id: str) -> str:
    role = (task_env or {}).get(ROLE_ENV)
    if role in (ROLE_AGENT, ROLE_VERIFIER):
        return role
    # Repli : Harbor nomme la session du verifier `{trial}__verifier__{cle}`.
    return ROLE_VERIFIER if "__verifier__" in session_id else ROLE_AGENT


def secret_data_from_env(keys: Iterable[str], environ: Mapping[str, str]) -> dict[str, str]:
    """{cle: valeur} lue dans l'environnement du processus Harbor pour les cles demandees.
    Refuse une cle hors `ALLOWED_SECRET_KEYS` et une cle absente ; les messages ne citent que
    des NOMS, jamais de valeur."""
    keys = list(keys)
    refused = sorted(set(keys) - ALLOWED_SECRET_KEYS)
    if refused:
        raise ValueError(f"cles refusees pour un sandbox agent : {', '.join(refused)} "
                         f"(autorisees : {', '.join(sorted(ALLOWED_SECRET_KEYS))})")
    missing = sorted(k for k in keys if not environ.get(k))
    if missing:
        raise ValueError(f"variables absentes de l'environnement : {', '.join(missing)}")
    return {k: environ[k] for k in keys}


def bench_env(*, workdir: str, image: str, logs_dir: str = LOGS_DIR,
              lib_dir: str = LIB_DIR) -> dict[str, str]:
    return {WORKDIR_ENV: workdir, LOGS_ENV: logs_dir, LIB_ENV: lib_dir, IMAGE_ENV: image}
