"""Conventions communes aux sandboxes du banc (onyxia-k8s et local).

Deux roles, distingues par le nom de session que Harbor donne au sandbox (`detect_role`) - aucun
marqueur dans les task.toml ; le role est exporte dans `$BENCH_SANDBOX_ROLE` (diagnostic) :

* agent : recoit le workspace initial ; les cles de l'agent arrivent par Harbor (`agents[].env`
  du job, bench/jobgen.py), qui ne les injecte que dans les exec de l'agent ;
* verifier : ni cle ni workspace initial - Harbor y restaure les artefacts collectes, le sandbox
  y depose le code de notation (`/opt/bench-lib`, bench/core/benchlib.py) et lui seul recoit
  `$BENCH_IMAGE` (le nom de l'image menait les agents au depot public et a ses graders).

Chemins vus par les commandes (agents, test.sh) : toujours via `$BENCH_WORKDIR`,
`$BENCH_LOGS_DIR` et `$BENCH_LIB`, que le sandbox local traduit vers son arborescence temporaire
(dans un pod, ce sont les chemins conventionnels ci-dessous).

Identite git commune a tous les essais (GIT_IDENTITY_*) : voir le commentaire en bas.
"""
from __future__ import annotations

ROLE_ENV = "BENCH_SANDBOX_ROLE"
ROLE_AGENT = "agent"
ROLE_VERIFIER = "verifier"

WORKDIR_ENV = "BENCH_WORKDIR"
LOGS_ENV = "BENCH_LOGS_DIR"
LIB_ENV = "BENCH_LIB"
IMAGE_ENV = "BENCH_IMAGE"      # image du sandbox (« local » hors pod) : verifier seulement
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

# Artefacts de tout job du banc (`artifacts` du job, bench/jobgen.py ; Harbor les ajoute a ceux de
# chaque tache) : le workspace, sans ce qui est reconstructible et volumineux, et la sortie brute
# de l'agent. Restaures dans le pod verifier a leur chemin d'origine (mode `separate`). Sans eux,
# le verifier ne trouve pas de `.git` : pas de recompense, essai invalide.
WORKSPACE_EXCLUDES = (".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache",
                      ".mypy_cache", ".ipynb_checkpoints", ".cache")
AGENT_ARTIFACTS = (f"{LOGS_DIR}/agent/{AGENT_TRANSCRIPT}", f"{LOGS_DIR}/agent/{AGENT_META}")


AGENT_SESSION_SUFFIX = "__env"


def detect_role(session_id: str) -> str:
    """Harbor 0.28 nomme la session de l'agent `{trial}__env` (Trial, et `harbor tasks
    start-env`), celle du verifier separe `{trial}__verifier__{cle}` - tronquee a 63 caracteres
    plus une empreinte, d'ou le test sur le seul suffixe de l'agent (tests/test_harbor_contract.py
    epingle ces noms)."""
    return ROLE_AGENT if session_id.endswith(AGENT_SESSION_SUFFIX) else ROLE_VERIFIER


def bench_env(*, role: str, workdir: str, image: str | None = None, logs_dir: str = LOGS_DIR,
              lib_dir: str = LIB_DIR) -> dict[str, str]:
    """Role et chemins conventionnels ; l'image seulement si donnee (verifier)."""
    out = {ROLE_ENV: role, WORKDIR_ENV: workdir, LOGS_ENV: logs_dir, LIB_ENV: lib_dir}
    if image is not None:
        out[IMAGE_ENV] = image
    return out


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
