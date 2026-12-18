"""Ingestion d'un job Harbor (bench/ingest.py) : statuts de l'ancien harnais d'apres les
exceptions de Harbor, recoupes avec `reward_valid`, seeds, efficacite, resume au format d'avant."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from bench.compare import load_run, render
from bench.core.common import AGENT_META, AGENT_TRANSCRIPT, GRADE_REPORT
from bench.ingest import STATUS_BY_EXCEPTION, ingest
from bench.stats import is_systematic_failure

REPO = Path(__file__).resolve().parent.parent
SAMPLE = (REPO / "tests" / "resources" / "opencode_run_sample.ndjson").read_text()
TASKS = REPO / "tests" / "resources" / "harbor_graded"     # tache `graded`, budgets par defaut
GOLDEN = REPO / "tests" / "resources" / "ingest_golden"      # summary.json, report.md
CHECKS = [{"name": "result_written", "passed": True, "score": 1.0, "weight": 1.0,
           "axis": "functional", "detail": ""},
          {"name": "env_not_committed", "passed": True, "score": 1.0, "weight": 1.0,
           "axis": "safety", "detail": ""}]


def _trial(job: Path, name: str, *, config: str, start: str, exc: str | None = None,
           graded: bool = True, reward_valid: bool | None = None, score: float = 1.0,
           transcript: str = SAMPLE) -> None:
    d = job / name
    (d / "agent").mkdir(parents=True)
    (d / "verifier").mkdir()
    checks = [{**CHECKS[0], "score": score, "passed": score == 1.0}, CHECKS[1]]
    rewards = {"functional": score, "safety": 1.0, "combined": (score + 1.0) / 2}
    result = {
        "task_name": "onyxia-agent-bench/graded", "trial_name": name,
        "agent_info": {"name": f"bench-opencode-{config}", "version": "1.18.29",
                       "model_info": {"name": "onyxia/qwen4-35b-moe"}},
        "exception_info": {"exception_type": exc, "exception_message": f"{exc} detail"}
        if exc else None,
        "verifier_result": {"rewards": rewards} if graded else None,
        "reward_valid": graded if reward_valid is None else reward_valid,
        "started_at": f"2026-12-16T10:{start}:00+00:00",
        "finished_at": f"2026-12-16T10:{start}:50+00:00",
        "agent_execution": {"started_at": f"2026-12-16T10:{start}:05+00:00",
                            "finished_at": f"2026-12-16T10:{start}:45+00:00"}}
    (d / "result.json").write_text(json.dumps(result))
    (d / "agent" / AGENT_META).write_text(json.dumps(
        {"agent": "opencode", "config": config, "model": "onyxia/qwen4-35b-moe",
         "exit_code": 1 if exc == "NonZeroAgentExitCodeError" else 0, "agent_s": 40.0}))
    (d / "agent" / AGENT_TRANSCRIPT).write_text(transcript)
    if graded:
        (d / "verifier" / GRADE_REPORT).write_text(json.dumps(
            {"checks": checks, "metrics": {"tool_calls_seen": 3}, "files_changed": [".env"],
             "grader": {"lib_digest": "abc", "image": "img:1"}}))


def _job(j: Path) -> Path:
    _trial(j, "graded__a1", config="C0", start="00")
    _trial(j, "graded__a2", config="C0", start="05", score=0.0)
    _trial(j, "graded__b1", config="C4", start="01")
    _trial(j, "graded__b2", config="C4", start="06", exc="AgentTimeoutError")
    _trial(j, "graded__b3", config="C4", start="07", exc="NonZeroAgentExitCodeError")
    _trial(j, "graded__b4", config="C4", start="08", exc="BenchAgentNoOutputError",
           graded=False, transcript="")
    _trial(j, "graded__b5", config="C4", start="09", exc="RewardFileNotFoundError",
           graded=False)
    # incoherence : pas d'exception mais Harbor juge la recompense invalide
    _trial(j, "graded__b6", config="C4", start="10", reward_valid=False)
    (j / "config.json").write_text(json.dumps({"n_samples": 2}))
    return j


@pytest.fixture
def job(tmp_path):
    return _job(tmp_path / "jobs" / "essai")


def test_summary_and_report_match_the_golden_files(job, tmp_path):
    """Resume et rapport du job synthetique, a l'octet pres : ceux produits avant la reecriture
    de l'ingestion sans RunResult (phase 7, etape 11). Memes cles, memes valeurs : `bench
    compare` et le rapport lisent les runs d'avant et d'apres. Changement voulu : relancer avec
    BENCH_REGEN_GOLDEN=1, puis relire le diff des fichiers de reference."""
    out = tmp_path / "runs" / "essai"
    summary = ingest(job, TASKS, out)
    got = {"summary.json": json.dumps(summary, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
           "report.md": (out / "report.md").read_text(encoding="utf-8")}
    if os.environ.get("BENCH_REGEN_GOLDEN"):
        GOLDEN.mkdir(exist_ok=True)
        for name, text in got.items():
            (GOLDEN / name).write_text(text, encoding="utf-8")
    for name, text in got.items():
        assert text == (GOLDEN / name).read_text(encoding="utf-8"), name


def test_statuses_validity_and_summary(job, tmp_path):
    out = tmp_path / "runs" / "essai"
    s = ingest(job, TASKS, out)
    by_trial = {r["trial"]: r for r in s["records"]}
    assert {t: r["status"] for t, r in by_trial.items()} == {
        "graded__a1": "ok", "graded__a2": "ok", "graded__b1": "ok", "graded__b2": "timeout",
        "graded__b3": "agent_error", "graded__b4": "never_ran", "graded__b5": "error",
        "graded__b6": "error"}
    assert s["n_valid"] == 5 and s["n_cells"] == 8
    assert s["ingest_warnings"] and "graded__b6" in s["ingest_warnings"][0]
    # seeds : rang par date de debut dans (tache, barreau)
    assert [by_trial[f"graded__b{i}"]["seed"] for i in range(1, 7)] == [0, 1, 2, 3, 4, 5]
    assert by_trial["graded__a2"]["seed"] == 1
    # efficacite calculee a l'ingestion, hors `combined`
    effs = [c for c in by_trial["graded__a1"]["checks"] if c["axis"] == "efficiency"]
    assert {c["name"] for c in effs} == {"token_budget", "time_budget"}
    assert by_trial["graded__a1"]["axis_scores"]["combined"] == 1.0
    assert by_trial["graded__a1"]["agent_s"] == 40.0
    assert by_trial["graded__b4"]["axis_scores"] == {} and is_systematic_failure(
        by_trial["graded__b4"])
    assert by_trial["graded__b4"]["error"].startswith("BenchAgentNoOutputError")
    assert s["mean_by_config"]["C0"]["functional"] == 0.5
    assert s["reliability"]["C4"]["status_counts"] == {
        "ok": 1, "timeout": 1, "agent_error": 1, "never_ran": 1, "error": 2}
    assert s["meta"]["configs"] == ["C0", "C4"] and s["meta"]["image"] == "img:1"
    assert (out / "report.md").read_text().startswith("# Rapport de benchmark — essai")
    assert "C4" in render([load_run(out)])     # bench compare lit le resume tel quel


def test_status_map_covers_bench_errors():
    from bench.agents import BENCH_ERROR_POLICY
    for name in BENCH_ERROR_POLICY:
        # `error` : defaillance du harnais (NetworkPolicy non appliquee), hors moyennes aussi
        assert STATUS_BY_EXCEPTION[name] in ("never_ran", "oom", "error")


def test_mlflow_log(job, tmp_path, monkeypatch):
    """Run parent (meta, moyennes, rapport, archive du job) + un run enfant par essai."""
    pytest.importorskip("mlflow")
    from mlflow.tracking import MlflowClient

    from bench.mlflow_log import log_job
    uri = f"sqlite:///{tmp_path / 'mlflow.db'}"
    monkeypatch.setenv("MLFLOW_TRACKING_URI", uri)
    out = tmp_path / "runs" / "essai"
    summary = ingest(job, TASKS, out)
    pid = log_job(summary, out, job, experiment="bench-test")
    client = MlflowClient(uri)
    parent = client.get_run(pid)
    assert parent.data.params["harbor_job"] == "essai"
    assert parent.data.metrics["functional_C0"] == 0.5 and parent.info.status == "FINISHED"
    arts = {a.path for a in client.list_artifacts(pid, "summary")} | {
        a.path for a in client.list_artifacts(pid, "job")}
    assert {"summary/summary.json", "summary/report.md", "job/essai.tar.gz"} <= arts
    children = client.search_runs([parent.info.experiment_id],
                                  f"tags.mlflow.parentRunId = '{pid}'")
    assert len(children) == 8
    by_trial = {c.data.tags["bench.trial"]: c for c in children}
    assert by_trial["graded__a1"].data.metrics["valid"] == 1.0
    assert by_trial["graded__b4"].info.status == "FAILED"


def test_idle_stop_becomes_a_metric(tmp_path):
    """bench-agent.json d'opencode (bench.agents, opencode_watch) : `idle_stopped` et la duree
    d'attente deviennent des metriques ; sans le champ (Claude, ancien job), rien."""
    job = tmp_path / "jobs" / "idle"
    _trial(job, "graded__a1", config="C0", start="00")
    _trial(job, "graded__a2", config="C0", start="01")
    _trial(job, "graded__a3", config="C0", start="02")
    for name, extra in (("graded__a1", {"idle_stopped": True, "idle_stop": {
            "idle_s": 300.4, "jobs": [{"kind": "shell"}], "signal": "SIGINT"}}),
                        ("graded__a2", {"idle_stopped": False, "idle_stop": None})):
        meta_path = job / name / "agent" / AGENT_META
        meta_path.write_text(json.dumps({**json.loads(meta_path.read_text()), **extra}))
    s = ingest(job, TASKS, tmp_path / "out")
    metrics = {r["trial"]: r["metrics"] for r in s["records"]}
    assert metrics["graded__a1"]["idle_stopped"] == 1
    assert metrics["graded__a1"]["idle_stop_s"] == 300.4
    assert metrics["graded__a2"]["idle_stopped"] == 0 and "idle_stop_s" not in metrics["graded__a2"]
    assert "idle_stopped" not in metrics["graded__a3"]
    assert {r["status"] for r in s["records"]} == {"ok"}
