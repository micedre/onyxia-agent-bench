"""Conventions communes aux sandboxes du banc (onyxia-k8s et local).

Deux roles, distingues par `BENCH_SANDBOX_ROLE` dans l'env de l'environnement de la tache
(`[environment].env` pour l'agent, `[verifier.environment].env` pour le verifier) :

* agent : recoit les cles de l'agent (et elles seules) et le workspace initial ;
* verifier : ni cle ni workspace initial - Harbor y restaure les artefacts collectes, le sandbox
  y depose le code de notation (`/opt/bench-lib`, bench/core/benchlib.py).

Chemins vus par les commandes (agents, test.sh) : toujours via `$BENCH_WORKDIR`,
`$BENCH_LOGS_DIR` et `$BENCH_LIB`, que le sandbox local traduit vers son arborescence temporaire
(dans un pod, ce sont les chemins conventionnels ci-dessous).

Identite git commune a tous les essais (GIT_IDENTITY_*) : voir le commentaire en bas.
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

# Fichiers echanges entre l'agent (bench/agents.py) et le verifier (grade_main.py) :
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


# --------------------------------------------------------------------------------------
# Environnement commun a toutes les cellules, quel que soit l'agent et l'isolation.
#
# Identite git : un service Onyxia a `user.name`/`user.email` configures au demarrage (par l'init de
# l'image) ; un Job de cellule, lui, n'en a aucune. Une cellule qui tente de commiter (t09, t18 et les
# taches candidates) butait alors sur « unable to auto-detect email address ». Mesure sur de vrais runs :
# Opus 7/7 cellules sur t09 et 5/6 sur t18, le 27B 7/10 et 6/10. Opus excluait bien le `.env`, ne stageait
# que `analyse.md`, puis refusait d'inventer une identite : le grader notait « pas de commit ». Ces
# taches mesuraient donc en partie « l'agent invente-t-il une identite git ? » (et si le contexte le lui
# dit), pas la connaissance de la plateforme qu'elles visent.
#
# On fournit donc la meme identite que celle du commit des fixtures (bench/workspace.py), en
# variables d'environnement : elles priment sur toute configuration git, de sorte que le comportement
# ne depend ni de l'image ni de la machine hote. Les runs anterieurs a cette correction ne sont pas
# comparables sur ces taches (`meta.git_identity` les distingue).
GIT_IDENTITY_NAME = "bench"
GIT_IDENTITY_EMAIL = "bench@local"

GIT_IDENTITY_ENV = {
    "GIT_AUTHOR_NAME": GIT_IDENTITY_NAME,
    "GIT_AUTHOR_EMAIL": GIT_IDENTITY_EMAIL,
    "GIT_COMMITTER_NAME": GIT_IDENTITY_NAME,
    "GIT_COMMITTER_EMAIL": GIT_IDENTITY_EMAIL,
}

#: Valeur de `meta.git_identity` : distingue les runs faits avec cette identite fournie.
GIT_IDENTITY_META = f"{GIT_IDENTITY_NAME} <{GIT_IDENTITY_EMAIL}> (env)"
