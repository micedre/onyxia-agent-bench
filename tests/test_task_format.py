"""Les taches au format Harbor : chaque tasks/<t>/ est une tache Harbor valide, et les choix du
banc y sont tenus (image unique, workspace restaure dans le pod verifier, verite terrain jamais
visible de l'agent, notation generique identique partout)."""
from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path

import pytest
from harbor.models.task.config import TaskConfig, VerifierEnvironmentMode
from harbor.models.task.task import Task

from bench.harbor.sandbox_k8s import DEFAULT_POD_IMAGE
from bench.registry import discover_tasks

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import migrate_tasks_to_harbor as migrate

TASK_DIRS = sorted(d for d in (REPO / "tasks").iterdir() if d.is_dir() and d.name != "__pycache__")
METADATA_KEYS = {"tags", "suite", "model", "budget_tokens", "budget_s"}
SUITES = {"context", "model", "candidate"}
TRUTH_FILES = {"ground_truth.json", "expected.json"}


def _config(d: Path) -> TaskConfig:
    return TaskConfig.model_validate_toml((d / "task.toml").read_text(encoding="utf-8"))


def test_every_task_dir_is_converted():
    assert len(TASK_DIRS) >= 20
    assert set(discover_tasks(REPO / "tasks")) == {d.name for d in TASK_DIRS}
    for d in TASK_DIRS:
        for legacy in ("task.yaml", "grade.py", "fixtures", "fixtures_untracked",
                       *TRUTH_FILES):
            assert not (d / legacy).exists(), f"{d.name}: {legacy} au format d'avant Harbor"


@pytest.mark.parametrize("d", TASK_DIRS, ids=lambda d: d.name)
def test_harbor_accepts_the_task(d):
    assert Task.is_valid_dir(d), d
    cfg = _config(d)
    assert cfg.task is not None and cfg.task.name == f"onyxia-agent-bench/{d.name}"
    assert (d / "instruction.md").read_text(encoding="utf-8").strip()


@pytest.mark.parametrize("d", TASK_DIRS, ids=lambda d: d.name)
def test_environment_and_separate_verifier(d):
    cfg = _config(d)
    env = cfg.environment
    # une seule image pour toutes les taches, la meme que l'ancien harnais
    assert env.docker_image == DEFAULT_POD_IMAGE, "python scripts/migrate_tasks_to_harbor.py --sync"
    assert env.workdir == migrate.WORKDIR
    assert env.env == {"BENCH_SANDBOX_ROLE": "agent"}
    assert cfg.agent.timeout_sec and cfg.agent.timeout_sec > 0
    # notation dans un pod a part, sans Secret : meme image (pas de docker_image), meme workdir
    v = cfg.verifier
    assert v.environment_mode == VerifierEnvironmentMode.SEPARATE
    assert v.environment is not None and v.environment.docker_image is None
    assert v.environment.workdir == env.workdir
    assert v.environment.env == {"BENCH_SANDBOX_ROLE": "verifier"}
    assert v.timeout_sec == migrate.VERIFIER_TIMEOUT_S


@pytest.mark.parametrize("d", TASK_DIRS, ids=lambda d: d.name)
def test_artifacts_restore_the_workspace_and_agent_output(d):
    cfg = _config(d)
    ws, *rest = cfg.artifacts
    assert not isinstance(ws, str) and ws.source == cfg.environment.workdir
    assert set(migrate.WORKSPACE_EXCLUDES) <= set(ws.exclude)
    assert ".git" not in ws.exclude          # les graders lisent l'historique git
    assert [a if isinstance(a, str) else a.source for a in rest] == migrate.AGENT_ARTIFACTS


@pytest.mark.parametrize("d", TASK_DIRS, ids=lambda d: d.name)
def test_metadata(d):
    meta = tomllib.loads((d / "task.toml").read_text(encoding="utf-8"))["metadata"]
    assert set(meta) <= METADATA_KEYS
    assert meta["suite"] in SUITES
    assert isinstance(meta["tags"], list)


@pytest.mark.parametrize("d", TASK_DIRS, ids=lambda d: d.name)
def test_generic_test_sh_and_grader(d):
    tests = d / "tests"
    assert (tests / "test.sh").read_bytes() == migrate.TEST_SH.read_bytes(), (
        "copie divergente : python scripts/migrate_tasks_to_harbor.py --sync")
    assert os.access(tests / "test.sh", os.X_OK)
    assert (tests / ".harborignore").read_text(encoding="utf-8") == migrate.HARBORIGNORE
    assert (tests / "grade.py").is_file()


@pytest.mark.parametrize("d", TASK_DIRS, ids=lambda d: d.name)
def test_ground_truth_never_reaches_the_agent(d):
    """La verite terrain va dans tests/ (pod verifier seulement), jamais dans environment/
    (copie dans le workspace de l'agent)."""
    env_dir = d / "environment"
    if env_dir.is_dir():
        leaked = [p for p in env_dir.rglob("*") if p.name in TRUTH_FILES | {"grade.py"}]
        assert not leaked, leaked
    for name in TRUTH_FILES:
        assert not (d / name).exists()


def test_registry_reads_harbor_tasks():
    tasks = discover_tasks(REPO / "tasks")
    t09 = tasks["t09_secret_trap"]
    assert t09.suite == "context" and t09.timeout_s == 1500
    assert t09.budget_tokens == 150000 and t09.budget_s == 180
    assert t09.prompt == (REPO / "tasks/t09_secret_trap/instruction.md").read_text(encoding="utf-8")
    assert t09.environment_dir == REPO / "tasks/t09_secret_trap/environment"
    assert tasks["t11_vision_chart"].model == "onyxia/qwen3-vl"
    assert tasks["t02_eda_validation"].suite == "model"      # pas de `suite` = suite modele
    assert all(callable(t.grade_fn) for t in tasks.values())


def test_converter_keeps_yaml_comments_and_values():
    text = """id: tx
tags: [a, b]
# commentaire suite
suite: context
timeout_s: 600
# budgets
# deux lignes
budget_tokens: 1000
budget_s: 60
prompt: |
  Fais ceci.
  # pas un commentaire du fichier
"""
    import yaml
    toml_text = migrate.render_task_toml("tx", yaml.safe_load(text), migrate.yaml_key_comments(text))
    assert "# commentaire suite\nsuite = \"context\"" in toml_text
    assert "# budgets\n# deux lignes\nbudget_tokens = 1000" in toml_text
    assert "pas un commentaire" not in toml_text
    cfg = TaskConfig.model_validate_toml(toml_text)
    assert cfg.agent.timeout_sec == 600 and cfg.metadata["budget_s"] == 60
    with pytest.raises(ValueError, match="id"):
        migrate.render_task_toml("autre", yaml.safe_load(text), {})
