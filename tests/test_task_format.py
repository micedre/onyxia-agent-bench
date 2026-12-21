"""Les taches au format Harbor, reduites a leur contenu : chaque tasks/<t>/ est une tache Harbor
valide, sans plomberie (artefacts au niveau du job, roles d'apres le nom de session, pas de
.harborignore), avec les parties communes identiques partout (`bench task sync --check`) et la
verite terrain jamais visible de l'agent. Plus le squelette de `bench task new`."""
from __future__ import annotations

import os
import shutil
import tomllib
from pathlib import Path

import pytest
from harbor.models.task.config import NetworkMode, TaskConfig, VerifierEnvironmentMode
from harbor.models.task.task import Task

from bench.authoring import VERIFIER_ENVIRONMENT, new, sync, task_dirs
from bench.core.common import WORKDIR
from bench.core.registry import discover_tasks, load_grade_fn, load_task
from bench.sandbox_k8s import DEFAULT_POD_IMAGE

REPO = Path(__file__).resolve().parent.parent
TASKS = REPO / "tasks"
TASK_DIRS = task_dirs(TASKS)
METADATA_KEYS = {"tags", "suite", "model", "budget_tokens", "budget_s"}
SUITES = {"context", "model", "candidate"}
TRUTH_FILES = {"ground_truth.json", "expected.json"}
VERIFIER_TIMEOUT_S = 900


def _check_minimal_task(d: Path) -> None:
    """Ce que toute tache du banc doit etre : acceptee par Harbor, et rien que son contenu."""
    assert Task.is_valid_dir(d), d
    Task(d)                                               # Harbor la charge sans erreur
    raw = tomllib.loads((d / "task.toml").read_text(encoding="utf-8"))
    cfg = TaskConfig.model_validate(raw)
    assert cfg.task is not None and cfg.task.name == f"onyxia-agent-bench/{d.name}"
    assert (d / "instruction.md").read_text(encoding="utf-8").strip()
    # une seule image, celle du banc ; workdir commun
    assert cfg.environment.docker_image == DEFAULT_POD_IMAGE, "bench task sync"
    assert cfg.environment.workdir == WORKDIR
    assert cfg.agent.timeout_sec and cfg.agent.timeout_sec > 0
    # notation dans un pod a part, copie de [environment] (cf. test_harbor_contract)
    assert cfg.verifier.environment_mode == VerifierEnvironmentMode.SEPARATE
    assert cfg.verifier.timeout_sec == VERIFIER_TIMEOUT_S
    # reseau (bench task sync) : pod agent en liste blanche (+ hote du modele, au niveau du job),
    # verifier sans reseau dans une table a part SANS image (cf. test_harbor_contract) ; aucun
    # changement de politique par phase (refuse par Harbor pour un sandbox statique)
    assert cfg.environment.network_mode == NetworkMode.ALLOWLIST
    assert raw["verifier"]["environment"] == VERIFIER_ENVIRONMENT
    assert "network_mode" not in raw["agent"] and "network_mode" not in raw["verifier"]
    # pas de plomberie : artefacts au niveau du job (jobgen), roles d'apres la session
    assert "artifacts" not in raw and cfg.artifacts == []
    assert "env" not in raw["environment"]
    meta = raw["metadata"]
    assert set(meta) <= METADATA_KEYS and meta["suite"] in SUITES
    assert isinstance(meta["tags"], list)
    tests = d / "tests"
    assert (tests / "grade.py").is_file() and os.access(tests / "test.sh", os.X_OK)
    assert not (tests / ".harborignore").exists()
    solve = d / "solution" / "solve.sh"
    if (d / "solution").is_dir():
        assert solve.is_file() and os.access(solve, os.X_OK), "solution/ sans solve.sh executable"


def test_every_task_dir_is_a_harbor_task():
    assert len(TASK_DIRS) >= 20
    others = {d.name for d in TASKS.iterdir() if d.is_dir() and d.name != "__pycache__"}
    assert others == {d.name for d in TASK_DIRS}, "dossier de tasks/ sans task.toml"
    assert set(discover_tasks(TASKS)) == {d.name for d in TASK_DIRS}
    for d in TASK_DIRS:
        for legacy in ("task.yaml", "grade.py", "fixtures", "fixtures_untracked", *TRUTH_FILES):
            assert not (d / legacy).exists(), f"{d.name}: {legacy} au format d'avant Harbor"


@pytest.mark.parametrize("d", TASK_DIRS, ids=lambda d: d.name)
def test_task_is_minimal_and_accepted_by_harbor(d):
    _check_minimal_task(d)


def test_common_parts_are_in_sync():
    """tests/test.sh (copie conforme de tasks/test.sh) et image par defaut, partout."""
    assert sync(TASKS, check=True) == [], "lancer `bench task sync`"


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


@pytest.mark.parametrize("d", TASK_DIRS, ids=lambda d: d.name)
def test_loading_a_grader_writes_nothing_into_tests(d, tmp_path):
    """Pas de tests/__pycache__ (Harbor televerse tests/ tel quel au verifier) : c'est ce qui
    dispense chaque tache d'un .harborignore."""
    copy = tmp_path / d.name / "tests"
    shutil.copytree(d / "tests", copy, ignore=shutil.ignore_patterns("__pycache__"))
    before = sorted(p.relative_to(copy) for p in copy.rglob("*"))
    assert callable(load_grade_fn(copy, module_name=f"probe_{d.name}"))
    assert sorted(p.relative_to(copy) for p in copy.rglob("*")) == before


def test_registry_reads_harbor_tasks(tmp_path):
    tasks = discover_tasks(TASKS)
    t09 = tasks["t09_secret_trap"]
    assert t09.suite == "context" and t09.timeout_s == 1500
    assert t09.budget_tokens == 150000 and t09.budget_s == 180
    assert t09.prompt == (TASKS / "t09_secret_trap/instruction.md").read_text(encoding="utf-8")
    assert t09.environment_dir == TASKS / "t09_secret_trap/environment"
    assert all(t.model is None for t in tasks.values())      # aucune n'impose son modele
    assert tasks["t02_eda_validation"].suite == "model"      # pas de `suite` = suite modele
    assert all(callable(load_grade_fn(t.tests_dir)) for t in tasks.values())
    # `[metadata].model` : modele impose pour la tache (job a part, cf. jobgen)
    dest = tmp_path / "t09_secret_trap"
    shutil.copytree(TASKS / "t09_secret_trap", dest)
    toml = dest / "task.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace(
        "[metadata]\n", '[metadata]\nmodel = "onyxia/x"\n', 1), encoding="utf-8")
    assert load_task(dest).model == "onyxia/x"


def test_listing_tasks_imports_no_grader(tmp_path):
    """`discover_tasks` lit task.toml et instruction.md seulement : un grader casse (ou lent a
    importer) ne gene ni `bench list`, ni `bench job`, ni l'ingestion."""
    dest = tmp_path / "tasks"
    shutil.copytree(TASKS / "t09_secret_trap", dest / "t09_secret_trap")
    (dest / "t09_secret_trap" / "tests" / "grade.py").write_text("raise RuntimeError('import')\n")
    assert list(discover_tasks(dest)) == ["t09_secret_trap"]


# ------------------------------------------------------------------ bench task new / sync
@pytest.fixture
def tasks_dir(tmp_path):
    d = tmp_path / "tasks"
    d.mkdir()
    shutil.copy2(TASKS / "test.sh", d / "test.sh")
    return d


def test_new_task_is_minimal_and_valid(tasks_dir):
    dest = new(tasks_dir, "t99_exemple", suite="model")
    _check_minimal_task(dest)
    for p in dest.rglob("*"):
        if p.is_file():                                     # gabarit entierement rempli
            assert not any(f"${{{k}}}" in p.read_text(encoding="utf-8")
                           for k in ("task_id", "suite", "image")), p
    assert "suite = \"model\"" in (dest / "task.toml").read_text(encoding="utf-8")
    assert (dest / "environment" / "fixtures").is_dir()
    assert callable(load_grade_fn(dest / "tests", module_name="probe_t99"))
    assert sync(tasks_dir, check=True) == []
    assert set(discover_tasks(tasks_dir)) == {"t99_exemple"}


def test_new_refuses_bad_ids_and_existing_tasks(tasks_dir):
    new(tasks_dir, "t99_exemple")
    with pytest.raises(FileExistsError):
        new(tasks_dir, "t99_exemple")
    for bad in ("T99", "t99 x", "../t99", ""):
        with pytest.raises(ValueError):
            new(tasks_dir, bad)
    with pytest.raises(ValueError, match="suite"):
        new(tasks_dir, "t98_x", suite="all")


def test_new_needs_a_bench_tasks_dir(tmp_path):
    """Un dossier sans le test.sh commun n'est pas un dossier de taches du banc : refus net, et
    aucune tache a moitie creee."""
    with pytest.raises(ValueError, match="test.sh"):
        new(tmp_path, "t99_exemple")
    assert not (tmp_path / "t99_exemple").exists()


def test_sync_reports_then_fixes_drift(tasks_dir):
    dest = new(tasks_dir, "t99_exemple")
    test_sh = dest / "tests" / "test.sh"
    test_sh.write_text("#!/bin/sh\nexit 0\n")
    toml = dest / "task.toml"
    toml.write_text(toml.read_text().replace(DEFAULT_POD_IMAGE, "example.org/autre:1")
                    .replace('network_mode = "allowlist"', 'network_mode = "public"')
                    .split("\n# Pod verifier")[0])
    issues = sync(tasks_dir, check=True)
    assert len(issues) == 4 and all(i.startswith("t99_exemple:") for i in issues)
    assert "example.org/autre:1" in toml.read_text()                   # --check : rien touche
    sync(tasks_dir)
    assert sync(tasks_dir, check=True) == []
    _check_minimal_task(dest)                     # lignes reseau remises a leur place
    assert test_sh.read_bytes() == (tasks_dir / "test.sh").read_bytes()
    assert os.access(test_sh, os.X_OK)


def test_sync_refuses_hosts_the_proxy_does_not_relay(tasks_dir):
    """Une tache n'ouvre que les index relayes par le mandataire du modele : tout autre nom
    finirait en filtrage par IP. Signale, jamais corrige seul (choix de l'auteur)."""
    dest = new(tasks_dir, "t99_exemple")
    toml = dest / "task.toml"
    text = toml.read_text().replace('network_mode = "allowlist"\n',
                                    'network_mode = "allowlist"\nallowed_hosts = ["pypi.org"]\n', 1)
    toml.write_text(text)
    assert sync(tasks_dir, check=True) == []
    toml.write_text(text.replace('["pypi.org"]', '["pypi.org", "github.com"]'))
    (issue,) = sync(tasks_dir, check=True)
    assert "github.com" in issue and "pypi.org" not in issue
    sync(tasks_dir)
    assert "github.com" in toml.read_text()
