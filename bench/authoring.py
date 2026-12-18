"""Ecriture des taches : `bench task new` (squelette) et `bench task sync` (parties communes).

Une tache Harbor du banc ne contient que son contenu (consigne, fixtures, grader, verite
terrain, solution) ; le reste est commun et tenu ici :

* `tests/test.sh` : Harbor ignore sans bruit une tache sans ce fichier, et refuse un lien qui
  sortirait de la tache - d'ou une COPIE de `tasks/test.sh` dans chaque tache ;
* `[environment].docker_image` : la meme image pour toutes (`DEFAULT_POD_IMAGE`) ;
* artefacts, roles des sandboxes : rien dans la tache (cf. bench/jobgen.py, bench/core/common.py).

`sync --check` (tests/test_task_format.py) echoue si une tache a diverge.
"""
from __future__ import annotations

import re
import shutil
import stat
from pathlib import Path

from bench.sandbox_k8s import DEFAULT_POD_IMAGE

TEMPLATE_DIR = Path(__file__).resolve().parent / "task_template"
CANONICAL_TEST_SH = "test.sh"          # tasks/test.sh, a cote des taches
TEMPLATED = {"task.toml", "instruction.md", "README.md", "grade.py", "solve.sh"}
SUITES = ("context", "model", "candidate")
_IMAGE_RE = re.compile(r'(?m)^docker_image = "([^"]*)"$')
_ID_RE = re.compile(r"[a-z0-9][a-z0-9_]*")


def task_dirs(tasks_dir: Path) -> list[Path]:
    return sorted(d for d in tasks_dir.iterdir() if (d / "task.toml").is_file())


def _make_executable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def sync(tasks_dir: Path, *, check: bool = False, image: str = DEFAULT_POD_IMAGE) -> list[str]:
    """Remet test.sh (copie conforme, executable) et l'image dans chaque tache. Renvoie ce qui
    differait ; avec `check`, ne modifie rien."""
    canonical = (tasks_dir / CANONICAL_TEST_SH).read_bytes()
    issues = []
    for d in task_dirs(tasks_dir):
        test_sh = d / "tests" / "test.sh"
        if not test_sh.is_file() or test_sh.read_bytes() != canonical:
            issues.append(f"{d.name}: tests/test.sh differe de {CANONICAL_TEST_SH}")
            if not check:
                test_sh.parent.mkdir(exist_ok=True)
                test_sh.write_bytes(canonical)
        if test_sh.is_file() and not test_sh.stat().st_mode & stat.S_IXUSR:
            issues.append(f"{d.name}: tests/test.sh non executable")
            if not check:
                _make_executable(test_sh)
        toml = d / "task.toml"
        text = toml.read_text(encoding="utf-8")
        found = _IMAGE_RE.findall(text)
        if len(found) != 1:
            raise ValueError(f"{toml}: {len(found)} lignes docker_image (attendu : 1)")
        if found[0] != image:
            issues.append(f"{d.name}: docker_image {found[0]} (attendu : {image})")
            if not check:
                toml.write_text(_IMAGE_RE.sub(f'docker_image = "{image}"', text),
                                encoding="utf-8")
    return issues


def new(tasks_dir: Path, task_id: str, *, suite: str = "candidate",
        image: str = DEFAULT_POD_IMAGE) -> Path:
    """Cree `tasks_dir/task_id` depuis bench/task_template/ (hors de tasks/ : Harbor le
    prendrait pour une tache)."""
    if not _ID_RE.fullmatch(task_id):
        raise ValueError(f"id de tache invalide : {task_id!r} (minuscules, chiffres, _)")
    if suite not in SUITES:
        raise ValueError(f"suite inconnue : {suite} ({', '.join(SUITES)})")
    dest = tasks_dir / task_id
    if dest.exists():
        raise FileExistsError(f"{dest} existe deja")
    if not (tasks_dir / CANONICAL_TEST_SH).is_file():
        raise ValueError(f"{tasks_dir / CANONICAL_TEST_SH} absent : --tasks-dir doit designer un "
                         "dossier de taches du banc (tasks/), qui porte le test.sh commun")
    values = {"task_id": task_id, "suite": suite, "image": image}
    for src in sorted(TEMPLATE_DIR.rglob("*")):
        if src.is_dir() or "__pycache__" in src.parts:
            continue
        target = dest / src.relative_to(TEMPLATE_DIR)
        target.parent.mkdir(parents=True, exist_ok=True)
        if src.name in TEMPLATED:
            # `${nom}` remplaces a l'identique ; le reste (shell, TOML) n'est pas touche
            text = src.read_text(encoding="utf-8")
            for key, value in values.items():
                text = text.replace(f"${{{key}}}", value)
            target.write_text(text, encoding="utf-8")
            shutil.copymode(src, target)
        else:
            shutil.copy2(src, target)
    shutil.copy2(tasks_dir / CANONICAL_TEST_SH, dest / "tests" / "test.sh")
    _make_executable(dest / "tests" / "test.sh")
    return dest
