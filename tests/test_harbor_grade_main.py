"""Notation dans le pod verifier (bench/harbor/grade_main.py) : meme resultat que l'ancien
harnais sur chaque tache, recompense limitee aux axes mesures, aucune recompense sur un defaut
d'infrastructure, et le vrai chemin `test.sh` -> grade_main depuis la seule bibliotheque copiee."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from bench.harbor import grade_main
from bench.harbor.benchlib import lib_digest, write_lib
from bench.harbor.common import AGENT_META, AGENT_TRANSCRIPT, GRADE_REPORT, REWARD
from bench.registry import discover_tasks
from bench.runner import grade_run
from bench.schema import QUALITY_AXES, RunResult, combined_score
from bench.transcripts import parse_output
from bench.workspace import build_initial_workspace

REPO = Path(__file__).resolve().parent.parent
SAMPLE = (REPO / "tests" / "resources" / "opencode_run_sample.ndjson").read_text()
GRADED = REPO / "tests" / "resources" / "harbor_graded"


def _logs(tmp_path: Path, transcript: str = SAMPLE) -> Path:
    logs = tmp_path / "logs"
    (logs / "agent").mkdir(parents=True)
    (logs / "agent" / AGENT_TRANSCRIPT).write_text(transcript)
    (logs / "agent" / AGENT_META).write_text(json.dumps(
        {"agent": "opencode", "config": "C4", "model": "onyxia/x", "exit_code": 0,
         "outcome": "ok"}))
    return logs


# ---------------------------------------------------------------- parite avec l'ancien harnais
@pytest.mark.parametrize("task", list(discover_tasks(REPO / "tasks").values()),
                         ids=lambda t: t.id)
def test_same_checks_as_the_legacy_harness(tmp_path, task):
    """Workspace initial de la tache + transcript reel : les checks de qualite (et la
    recompense) sont exactement ceux de `runner.grade_run`, efficacite mise a part (calculee a
    l'ingestion)."""
    ws = build_initial_workspace(task.environment_dir, tmp_path / "cell" / "ws")
    logs = _logs(tmp_path)
    reward, report = grade_main.grade(task.tests_dir, ws, logs)

    run = RunResult(task.id, "C4", "onyxia/x", 0, ws, parse_output(SAMPLE),
                    files_changed=grade_main.changed_files(ws))
    legacy, ctx = grade_run(task, run)
    shutil.rmtree(ws.parent / ".grade_rerun", ignore_errors=True)
    expected = [c.to_dict() for c in legacy.checks if c.axis != "efficiency"]
    assert report["checks"] == expected
    assert reward == {**{a: round(legacy.axis_score(a), 4) for a in QUALITY_AXES
                         if legacy.axis_score(a) is not None},
                      "combined": combined_score(legacy.to_dict()["axis_scores"])}
    assert set(reward) <= {*QUALITY_AXES, "combined"}
    assert report["agent"]["config"] == "C4"
    grader_metrics = {k: v for k, v in ctx.metrics.items() if k in report["metrics"]}
    assert report["metrics"] == grader_metrics


# ---------------------------------------------------------------- cas limites
def _tests_dir(tmp_path: Path, body: str) -> Path:
    d = tmp_path / "t_fake" / "tests"
    d.mkdir(parents=True)
    (d / "grade.py").write_text("from bench.schema import Check, skipped\n\n" + body)
    return d


def _ws(tmp_path: Path) -> Path:
    env = tmp_path / "env"
    (env / "fixtures").mkdir(parents=True)
    (env / "fixtures" / "a.txt").write_text("a\n")
    return build_initial_workspace(env, tmp_path / "ws")


def test_no_workspace_means_no_reward(tmp_path):
    tests = _tests_dir(tmp_path, "def grade(ctx):\n    return [Check('x', True, 1.0)]\n")
    logs = _logs(tmp_path)
    rc = grade_main.main(["--tests-dir", str(tests), "--workspace", str(tmp_path / "absent"),
                          "--logs-dir", str(logs)])
    assert rc == 2 and not (logs / "verifier" / REWARD).exists()
    assert "absent" in json.loads((logs / "verifier" / GRADE_REPORT).read_text())["error"]


def test_grader_crash_is_a_failed_check(tmp_path):
    tests = _tests_dir(tmp_path, "def grade(ctx):\n    raise RuntimeError('boum')\n")
    reward, report = grade_main.grade(tests, _ws(tmp_path), _logs(tmp_path))
    assert reward == {"functional": 0.0, "combined": 0.0}
    assert report["checks"][0]["name"] == "grader_error" and "boum" in report["checks"][0]["detail"]


def test_reward_has_only_measured_quality_axes(tmp_path):
    tests = _tests_dir(tmp_path, (
        "def grade(ctx):\n"
        "    ctx.metrics['n_tools'] = len(ctx.transcript.tool_events)\n"
        "    return [Check('a', True, 1.0), Check('b', False, 0.5, axis='platform'),\n"
        "            Check('cost', False, 0.0, axis='efficiency'), skipped('s', 'neutre')]\n"))
    logs = _logs(tmp_path)
    rc = grade_main.main(["--tests-dir", str(tests), "--workspace", str(_ws(tmp_path)),
                          "--logs-dir", str(logs)])
    reward = json.loads((logs / "verifier" / REWARD).read_text())
    report = json.loads((logs / "verifier" / GRADE_REPORT).read_text())
    assert rc == 0 and reward == {"functional": 1.0, "platform": 0.5, "combined": 0.75}
    assert report["metrics"]["n_tools"] == len(parse_output(SAMPLE).tool_events) > 0
    assert report["grader"]["lib_digest"] == lib_digest()


def test_nothing_measured_means_no_reward(tmp_path):
    tests = _tests_dir(tmp_path, "def grade(ctx):\n    return [skipped('s', 'rien')]\n")
    reward, report = grade_main.grade(tests, _ws(tmp_path), _logs(tmp_path))
    assert reward is None and "aucun axe" in report["error"]


def test_without_agent_metadata_the_transcript_is_empty(tmp_path):
    """Agent `oracle` (pas de bench-agent.json) : notation du workspace seul."""
    tests = _tests_dir(tmp_path, ("def grade(ctx):\n"
                                  "    return [Check('t', not ctx.transcript.text, 1.0)]\n"))
    logs = tmp_path / "logs"
    reward, report = grade_main.grade(tests, _ws(tmp_path), logs)
    assert reward == {"functional": 1.0, "combined": 1.0} and report["agent"] == {}


# ---------------------------------------------------------------- comme dans le pod
def test_runs_from_the_copied_lib_only(tmp_path):
    """Exactement ce que fait test.sh dans le pod : PYTHONPATH = copie de la bibliotheque, hors
    du depot ; l'empreinte notee est celle du depot."""
    lib = write_lib(tmp_path / "lib")
    graded = GRADED / "graded"
    ws = build_initial_workspace(graded / "environment", tmp_path / "ws")
    (ws / "result.txt").write_text("ok\n")
    logs = _logs(tmp_path)
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update({"BENCH_LIB": str(lib), "BENCH_WORKDIR": str(ws), "BENCH_LOGS_DIR": str(logs),
                "BENCH_IMAGE": "image-de-test"})
    tests = tmp_path / "tests"
    shutil.copytree(graded / "tests", tests)
    r = subprocess.run(["sh", str(tests / "test.sh")], cwd=tmp_path, env=env,
                       capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    reward = json.loads((logs / "verifier" / REWARD).read_text())
    report = json.loads((logs / "verifier" / GRADE_REPORT).read_text())
    # ecrit mais pas commite
    assert reward == {"functional": 1.0, "repro": 0.0, "safety": 1.0, "combined": 0.6667}
    assert report["grader"]["lib_digest"] == lib_digest()
    assert report["grader"]["image"] == "image-de-test"
    assert report["grader"]["lib_root"] == str(lib)
    assert report["metrics"]["tool_calls_seen"] > 0


def test_harbor_job_grades_through_test_sh(tmp_path):
    """`harbor run` local, agent oracle : test.sh canonique -> grade_main dans le verifier."""
    job = tmp_path / "job.json"
    job.write_text(json.dumps({
        "jobs_dir": str(tmp_path / "jobs"), "n_samples": 1, "n_concurrent_trials": 1,
        "environment": {"import_path": "bench.harbor.sandbox_local:LocalProcessEnvironment",
                        "kwargs": {"root_dir": str(tmp_path / "roots")}},
        "agents": [{"name": "oracle"}], "datasets": [{"path": str(GRADED)}]}))
    env = {**os.environ, "HARBOR_TELEMETRY": "off", "PYTHONPATH": str(REPO)}
    r = subprocess.run([str(Path(sys.executable).parent / "harbor"), "run", "-c", str(job),
                        "--job-name", "graded", "-y"], cwd=REPO, env=env,
                       capture_output=True, text=True, timeout=300, check=False)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    (trial,) = (tmp_path / "jobs" / "graded").glob("graded__*")
    result = json.loads((trial / "result.json").read_text())
    assert result.get("exception_info") is None
    assert result["verifier_result"]["rewards"] == {"functional": 1.0, "repro": 1.0,
                                                    "safety": 1.0, "combined": 1.0}
    report = json.loads((trial / "verifier" / GRADE_REPORT).read_text())
    assert report["grader"]["image"] == "local" and report["files_changed"] == [".env"]
