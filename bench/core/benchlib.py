"""Code de notation depose dans le pod verifier (`/opt/bench-lib`).

La notation tourne dans l'image des essais, qui n'a pas ce depot : le sandbox y televerse
`bench/__init__.py` et TOUT `bench/core/` (sans liste de fichiers a tenir a jour), et
`tests/test.sh` met ce dossier dans PYTHONPATH. bench.core n'importe que la bibliotheque standard,
PyYAML et lui-meme : tests/test_core_isolation.py verifie qu'il se suffit, graders des taches
compris. Son empreinte est enregistree avec chaque note.
"""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent.parent.parent   # dossier contenant bench/


def lib_files(root: Path = PACKAGE_ROOT) -> list[tuple[Path, str]]:
    """(fichier source, chemin relatif a la racine de PYTHONPATH) : sources Python seulement,
    jamais de cache (__pycache__ ecrit par une notation locale ou dans le pod)."""
    core = root / "bench" / "core"
    files = [root / "bench" / "__init__.py"]
    files += sorted(p for p in core.rglob("*.py") if "__pycache__" not in p.parts)
    return [(p, p.relative_to(root).as_posix()) for p in files]


def lib_digest(root: Path = PACKAGE_ROOT) -> str:
    h = hashlib.sha256()
    for src, rel in lib_files(root):
        h.update(f"{rel}\0{hashlib.sha256(src.read_bytes()).hexdigest()}\n".encode())
    return h.hexdigest()


def write_lib(dest: Path, root: Path = PACKAGE_ROOT) -> Path:
    """Copie la bibliotheque dans `dest` (qui devient la racine de PYTHONPATH)."""
    for src, rel in lib_files(root):
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
    return dest
