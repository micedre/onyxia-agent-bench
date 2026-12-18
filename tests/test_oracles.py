"""Solutions de reference (`tasks/<t>/solution/`) et workspace vide, comme les agents `oracle` et
`nop` de Harbor : workspace initial de la tache -> `solve.sh` (ou rien) -> notation par
grade_main, le chemin du verifier.

Une solution doit obtenir le plein score : sinon le grader ou la solution a derive. Un workspace
laisse tel quel doit rester bas : sinon la tache recompense l'inaction. Meme verification sur un
vrai job (cf. README, « Ajouter une tache ») : `bench job --sandbox local --seeds 1 --tasks
<taches avec solution/>`, puis la commande `harbor run` affichee suivie de `-a oracle` (ou
`-a nop`) ; une tache sans `solution/` y finit en erreur."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from bench import jobgen
from bench.core import grade_main
from bench.core.common import GIT_IDENTITY_ENV, WORKDIR_ENV
from bench.core.registry import discover_tasks
from bench.workspace import build_initial_workspace

REPO = Path(__file__).resolve().parent.parent
TASKS = discover_tasks(REPO / "tasks")
ORACLES = [t for t in TASKS.values() if (t.dir / "solution" / "solve.sh").is_file()]

# Score maximal d'un workspace inchange. Exception connue, a reprendre dans le grader : t14
# fournit le script bugge, qui se re-execute (repro = 1) et dont la moyenne tombe dans la
# tolerance sur 11 departements sur 13 -> 0.71 sans rien faire.
NOP_CEILING = 0.2
NOP_CEILING_BY_TASK = {"t14_fix_bug_script": 0.75}


def _grade(task, ws: Path, logs: Path) -> tuple[dict | None, dict]:
    reward, report = grade_main.grade(task.tests_dir, ws, logs)
    assert not [c for c in report["checks"] if c["name"] == "grader_error"], report["checks"]
    return reward, report


def _solve(task, ws: Path, home: Path) -> subprocess.CompletedProcess:
    """`solve.sh` comme dans le sandbox de l'agent : `$BENCH_WORKDIR`, identite git, le python
    de l'environnement de notation (pandas)."""
    env = {"PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
           "HOME": str(home), WORKDIR_ENV: str(ws), **GIT_IDENTITY_ENV}
    return subprocess.run(["sh", str(task.dir / "solution" / "solve.sh")], cwd=ws, env=env,
                          capture_output=True, text=True, timeout=300, check=False)


def test_some_tasks_have_a_solution():
    assert len(ORACLES) >= 9, [t.id for t in ORACLES]


@pytest.mark.parametrize("task", ORACLES, ids=lambda t: t.id)
def test_solution_gets_full_score(tmp_path, task):
    ws = build_initial_workspace(task.environment_dir, tmp_path / "cell" / "ws")
    done = _solve(task, ws, tmp_path)
    assert done.returncode == 0, done.stderr
    reward, report = _grade(task, ws, tmp_path / "logs")
    missed = {c["name"]: c["detail"] for c in report["checks"]
              if c["axis"] != "skipped" and c["score"] < 1.0}
    assert reward is not None and reward["combined"] == 1.0, missed


@pytest.mark.parametrize("task", list(TASKS.values()), ids=lambda t: t.id)
def test_untouched_workspace_scores_low(tmp_path, task):
    ws = build_initial_workspace(task.environment_dir, tmp_path / "cell" / "ws")
    reward, _ = _grade(task, ws, tmp_path / "logs")
    combined = 0.0 if reward is None else reward["combined"]
    assert combined <= NOP_CEILING_BY_TASK.get(task.id, NOP_CEILING)


def test_harbor_oracle_on_a_generated_job(tmp_path):
    """Le chemin documente : config de `bench job --sandbox local`, agent remplace par
    `-a oracle`. Workspace restaure au verifier par les artefacts du job, roles lus dans les noms
    de session, recompense valide."""
    task = TASKS["t23_code_review"]
    (cfg,) = jobgen.build_jobs(
        name="oracle", agent="opencode", model="onyxia/x", configs=["C0"], tasks=[task],
        tasks_dir=REPO / "tasks", seeds=1, workers=1, sandbox="local",
        jobs_dir=tmp_path / "jobs", sandbox_kwargs={"root_dir": str(tmp_path / "roots")},
        environ={"OPENCODE_ONYXIA_BASE_URL": "https://llm.example.org/api"})
    job = tmp_path / "job.yaml"
    job.write_text(json.dumps(cfg))
    harbor = Path(sys.executable).parent / "harbor"            # console script du venv
    r = subprocess.run([str(harbor), "run", "-c", str(job), "-a", "oracle",
                        "--plugin", jobgen.PLUGIN, "-y"],
                       cwd=REPO, env={**os.environ, "HARBOR_TELEMETRY": "off"},
                       capture_output=True, text=True, timeout=300, check=False)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    (trial,) = (tmp_path / "jobs" / "oracle").glob(f"{task.id}__*")
    assert json.loads((trial / "result.json").read_text()).get("exception_info") is None
    assert json.loads((trial / "verifier" / "reward.json").read_text())["combined"] == 1.0
    assert list((tmp_path / "roots").iterdir()) == []
