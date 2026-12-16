"""Code de notation depose dans le pod verifier (`/opt/bench-lib`).

La notation tourne dans l'image des cellules, qui n'a pas ce depot : le sandbox y televerse ce
sous-ensemble du paquet `bench`, et `tests/test.sh` le met dans PYTHONPATH. Il ne contient que le
coeur de mesure, sans Harbor, k8s ni MLflow (tests/test_core_isolation.py verifie qu'il se suffit
a lui-meme, graders des taches compris). Son empreinte est enregistree avec chaque note.
"""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent.parent.parent   # dossier contenant bench/

BENCH_LIB_FILES = (
    "bench/__init__.py",
    "bench/schema.py",
    "bench/grading.py",
    "bench/outcome.py",
    "bench/transcripts.py",
    "bench/registry.py",
    "bench/cellenv.py",
    "bench/harbor/__init__.py",
    "bench/harbor/common.py",
    "bench/harbor/benchlib.py",     # pour que le verifier note l'empreinte de ce qu'il a recu
    "bench/harbor/grade_main.py",   # point d'entree de tests/test.sh
)


def lib_files(root: Path = PACKAGE_ROOT) -> list[tuple[Path, str]]:
    return [(root / rel, rel) for rel in BENCH_LIB_FILES]


def lib_digest(root: Path = PACKAGE_ROOT) -> str:
    h = hashlib.sha256()
    for src, rel in lib_files(root):
        h.update(f"{rel}\0{hashlib.sha256(src.read_bytes()).hexdigest()}\n".encode())
    return h.hexdigest()


def write_lib(dest: Path, root: Path = PACKAGE_ROOT) -> Path:
    """Copie le sous-ensemble dans `dest` (qui devient la racine de PYTHONPATH)."""
    for src, rel in lib_files(root):
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
    return dest
