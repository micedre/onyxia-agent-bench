"""Ingestion d'un job Harbor (bench/harbor/ingest.py) : statuts de l'ancien harnais d'apres les
exceptions de Harbor, recoupes avec `reward_valid`, seeds, efficacite, resume au format d'avant."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from bench.compare import load_run, render
from bench.harbor.common import AGENT_META, AGENT_TRANSCRIPT, GRADE_REPORT
from bench.harbor.ingest import STATUS_BY_EXCEPTION, ingest
from bench.stats import is_systematic_failure

REPO = Path(__file__).resolve().parent.parent
SAMPLE = (REPO / "tests" / "resources" / "opencode_run_sample.ndjson").read_text()
TASKS = REPO / "tests" / "resources" / "harbor_graded"     # tache `graded`, budgets par defaut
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


@pytest.fixture
def job(tmp_path):
    j = tmp_path / "jobs" / "essai"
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
    from bench.harbor.agents import BENCH_ERROR_POLICY
    for name in BENCH_ERROR_POLICY:
        assert STATUS_BY_EXCEPTION[name] in ("never_ran", "oom")


def test_mlflow_log(job, tmp_path, monkeypatch):
    """Run parent (meta, moyennes, rapport, archive du job) + un run enfant par essai."""
    pytest.importorskip("mlflow")
    from mlflow.tracking import MlflowClient

    from bench.harbor.mlflow_log import log_job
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


def test_secret_values_never_reach_the_summary_nor_mlflow(job, tmp_path, monkeypatch):
    """Un agent qui affiche son environnement ecrit sa cle dans son transcript (et ailleurs) :
    ni le resume ecrit, ni les parametres, ni l'archive envoyee a MLflow ne la contiennent."""
    pytest.importorskip("mlflow")
    import tarfile

    from mlflow.tracking import MlflowClient

    from bench.harbor.mlflow_log import log_job
    from bench.harbor.redact import token
    key = "sk-fake-test-key-0123456789"
    monkeypatch.setenv("OPENCODE_ONYXIA_API_KEY", key)
    uri = f"sqlite:///{tmp_path / 'mlflow.db'}"
    monkeypatch.setenv("MLFLOW_TRACKING_URI", uri)
    with (job / "graded__a1" / "agent" / AGENT_TRANSCRIPT).open("a") as f:
        f.write(json.dumps({"type": "tool_use", "part": {"state": {
            "output": f"HOME=/home/onyxia\nOPENCODE_ONYXIA_API_KEY={key}\n"}}}) + "\n")
    res = job / "graded__b3" / "result.json"
    result = json.loads(res.read_text())
    result["exception_info"]["exception_message"] = f"stderr: OPENCODE_ONYXIA_API_KEY={key}"
    res.write_text(json.dumps(result))

    out = tmp_path / "runs" / "essai"
    summary = ingest(job, TASKS, out)
    assert key in json.dumps(summary)                   # en memoire : la donnee brute
    for name in ("summary.json", "report.md"):
        assert key not in (out / name).read_text()
    assert token("OPENCODE_ONYXIA_API_KEY") in (out / "summary.json").read_text()

    pid = log_job(summary, out, job, experiment="bench-test")
    client = MlflowClient(uri)
    children = client.search_runs([client.get_run(pid).info.experiment_id],
                                  f"tags.mlflow.parentRunId = '{pid}'")
    params = [v for c in children for v in c.data.params.values()]
    assert params and not any(key in v for v in params)
    assert any(token("OPENCODE_ONYXIA_API_KEY") in v for v in params)
    local = tmp_path / "dl"
    local.mkdir()
    arch = client.download_artifacts(pid, "job/essai.tar.gz", str(local))
    with tarfile.open(arch) as tf:
        bodies = [tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()]
    assert not any(key.encode() in b for b in bodies)
    assert any(token("OPENCODE_ONYXIA_API_KEY").encode() in b for b in bodies)
    summ = client.download_artifacts(pid, "summary/summary.json", str(local))
    assert key not in Path(summ).read_text()
    assert key in (job / "graded__a1" / "agent" / AGENT_TRANSCRIPT).read_text()
