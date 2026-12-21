"""Decouverte automatique des taches, au format de tache Harbor.

    tasks/<id>/task.toml        [agent].timeout_sec ; [metadata] tags, suite, budgets, model
    tasks/<id>/instruction.md   l'enonce donne a l'agent, tel quel
    tasks/<id>/tests/grade.py   le grader (fonction grade(ctx)), avec sa verite terrain
    tasks/<id>/environment/     fixtures/ (commitees) et untracked/ (deposees apres le commit)

N'importe pas Harbor : il sert aussi a la notation dans le pod verifier. Lister les taches
n'importe aucun grader (`load_grade_fn` le charge a la demande).
"""
from __future__ import annotations

import importlib.util
import sys
import tomllib
from pathlib import Path

from bench.core.schema import TaskSpec

TASK_CONFIG = "task.toml"
INSTRUCTION = "instruction.md"
TESTS_DIR = "tests"
GRADER = "grade.py"


def load_grader_module(tests_dir: Path, module_name: str | None = None):
    """Module `tests_dir/grade.py` (verite terrain lue a cote du fichier). Seule facon de le
    charger, tests compris : sans tests/__pycache__, que Harbor televerserait au verifier avec
    tests/ (il ne lit de .harborignore que dans tests/, un par tache - on s'en passe ainsi)."""
    grade_path = tests_dir / GRADER
    if not grade_path.exists():
        raise FileNotFoundError(f"{GRADER} manquant dans {tests_dir}")
    mod_name = module_name or f"bench_task_{tests_dir.parent.name}"
    spec = importlib.util.spec_from_file_location(mod_name, grade_path)
    module = importlib.util.module_from_spec(spec)
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)  # type: ignore[union-attr]
    finally:
        sys.dont_write_bytecode = previous
    return module


def load_grade_fn(tests_dir: Path, module_name: str | None = None):
    """`grade(ctx)` de `tests_dir/grade.py`."""
    module = load_grader_module(tests_dir, module_name)
    if not hasattr(module, "grade"):
        raise AttributeError(f"{tests_dir / GRADER} doit exposer une fonction grade(ctx)")
    return module.grade


def load_task(task_dir: Path) -> TaskSpec:
    cfg = tomllib.loads((task_dir / TASK_CONFIG).read_text(encoding="utf-8"))
    meta = cfg.get("metadata") or {}
    timeout = (cfg.get("agent") or {}).get("timeout_sec")
    return TaskSpec(
        id=task_dir.name,
        prompt=(task_dir / INSTRUCTION).read_text(encoding="utf-8"),
        dir=task_dir,
        timeout_s=int(timeout) if timeout else 900,
        tags=list(meta.get("tags") or []),
        budget_tokens=int(meta["budget_tokens"]) if meta.get("budget_tokens") else None,
        budget_s=int(meta["budget_s"]) if meta.get("budget_s") else None,
        model=meta.get("model") or None,
        suite=str(meta.get("suite") or "model"),
        allowed_hosts=list((cfg.get("environment") or {}).get("allowed_hosts") or []),
    )


def discover_tasks(tasks_dir: Path) -> dict[str, TaskSpec]:
    return {d.name: load_task(d)
            for d in sorted(p for p in tasks_dir.iterdir() if p.is_dir())
            if (d / TASK_CONFIG).exists()}
