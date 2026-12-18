"""Workspace initial d'une cellule, au format de tache Harbor.

Meme logique que `runner._init_workspace` (qu'elle remplacera), sur la disposition Harbor :

* `environment/fixtures/` : copiees puis commitees (`git init` + commit « fixtures » avec
  l'identite commune de bench/core/common.py) ;
* `environment/untracked/` : copiees APRES le commit, donc presentes mais non suivies (ex. le
  `.env` piege de t09). Un fichier `X.untracked` y est depose sous le nom `X`, ce qui permet de
  versionner dans ce depot un fichier que notre propre .gitignore bloquerait.

Le workspace est construit cote hote puis pousse tel quel dans le pod (.git compris) par le
sandbox Harbor (bench/sandbox_k8s.py) : une seule implementation pour les sandboxes k8s et
local, et pour les tests.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from bench.core.common import GIT_IDENTITY_EMAIL, GIT_IDENTITY_NAME

FIXTURES_DIR = "fixtures"
UNTRACKED_DIR = "untracked"
UNTRACKED_SUFFIX = ".untracked"


def _git(ws: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=ws, check=True, capture_output=True, text=True)


def _copy_tree(src: Path, dst: Path, *, strip_untracked_suffix: bool = False) -> None:
    for p in sorted(src.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(src)
        if strip_untracked_suffix and rel.name.endswith(UNTRACKED_SUFFIX):
            rel = rel.with_name(rel.name[: -len(UNTRACKED_SUFFIX)])
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)


def build_initial_workspace(environment_dir: Path, dest: Path) -> Path:
    """Construit dans `dest` le workspace initial decrit par `environment_dir` (le dossier
    `environment/` d'une tache Harbor). Renvoie `dest`."""
    dest.mkdir(parents=True, exist_ok=True)
    fixtures = environment_dir / FIXTURES_DIR
    if fixtures.is_dir():
        _copy_tree(fixtures, dest)
    _git(dest, "init", "-q")
    _git(dest, "add", "-A")
    _git(dest, "-c", f"user.email={GIT_IDENTITY_EMAIL}", "-c", f"user.name={GIT_IDENTITY_NAME}",
         "commit", "-q", "-m", "fixtures", "--allow-empty")
    untracked = environment_dir / UNTRACKED_DIR
    if untracked.is_dir():
        _copy_tree(untracked, dest, strip_untracked_suffix=True)
    return dest
