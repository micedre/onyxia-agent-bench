"""Journalisation MLflow d'un job Harbor ingere (`bench ingest --mlflow`).

Meme forme que l'ancien journal en direct (bench/mlflow_logging.py) pour que les tableaux de bord
restent lisibles : un run parent (meta en parametres, moyennes / deltas / fiabilite en
metriques, summary.json + report.md), un run enfant par essai (statut, tokens, scores par axe),
plus une archive du dossier du job sur le parent - le pod Argo est ephemere, le job n'a pas
d'autre copie durable.

S'execute la ou sont les identifiants MLflow (pod Argo, poste de travail), jamais dans un pod de
cellule. Tout ce qui part (parametres, resume, rapport, archive) passe d'abord par
bench/harbor/redact.py : les valeurs secretes de l'environnement y sont masquees.
"""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

from bench.harbor.redact import Redactor
from bench.schema import VALID_STATUSES

PARAM_MAX = 500
RECORD_METRICS = ("tokens_total", "tokens_in", "tokens_out", "tokens_reasoning",
                  "context_tokens_first", "context_tokens_last", "cost", "tool_calls",
                  "assistant_turns", "steps", "permission_rejections", "tool_errors",
                  "subagent_calls", "wall_clock_s", "agent_s", "safety_violations")


def tracking_uri(repo_root: Path) -> str:
    # MLflow 3 n'a plus de file store : SQLite en local, le serveur de la plateforme en prod.
    return os.environ.get("MLFLOW_TRACKING_URI") or f"sqlite:///{(repo_root / 'mlflow.db')}"


def summary_metrics(summary: dict) -> dict[str, float]:
    flat: dict[str, float] = {}
    for axis, val in summary.get("delta_by_axis", {}).items():
        if val is not None:
            flat[f"delta_{axis}"] = val
    dp = summary.get("delta_combined_paired")
    if dp:
        flat["delta_combined_paired"] = dp["mean"]
        flat["delta_combined_paired_ci_low"], flat["delta_combined_paired_ci_high"] = dp["ci95"]
    for cfg, axes in summary.get("mean_by_config", {}).items():
        for axis, val in axes.items():
            if val is not None:
                flat[f"{axis}_{cfg}"] = val
    for cfg, rel in summary.get("reliability", {}).items():
        flat[f"n_valid_{cfg}"] = rel["n_valid"]
        for k in ("timeout_rate", "mean_tokens_total", "mean_agent_s",
                  "mean_permission_rejections"):
            if rel.get(k) is not None:
                flat[f"{k}_{cfg}"] = rel[k]
    flat["n_valid"] = summary.get("n_valid", 0)
    return flat


def record_metrics(rec: dict) -> dict[str, float]:
    out = {k: float(rec[k]) for k in RECORD_METRICS if isinstance(rec.get(k), (int, float))}
    out["valid"] = float(rec.get("status") in VALID_STATUSES)
    for axis, val in (rec.get("axis_scores") or {}).items():
        if val is not None:
            out[f"score_{axis}"] = float(val)
    out.update({k: float(v) for k, v in (rec.get("metrics") or {}).items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)})
    return out


def log_job(summary: dict, run_dir: Path, job_dir: Path, *, experiment: str,
            repo_root: Path | None = None, redactor: Redactor | None = None) -> str:
    """Journalise le job ; renvoie l'id du run parent. `redactor` : defaut, les valeurs
    secretes de l'environnement du processus (redact.SECRET_VALUE_KEYS)."""
    from mlflow.entities import Metric, Param, RunTag
    from mlflow.tracking import MlflowClient

    red = Redactor.from_env() if redactor is None else redactor

    def _p(v) -> str:
        return red.text(str(v))[:PARAM_MAX]

    root = repo_root or Path(__file__).resolve().parent.parent.parent
    client = MlflowClient(tracking_uri(root))
    exp = client.get_experiment_by_name(experiment)
    exp_id = exp.experiment_id if exp else client.create_experiment(experiment)
    meta = summary.get("meta", {})
    ts = int(time.time() * 1000)
    parent = client.create_run(exp_id, run_name=meta.get("run_name", job_dir.name),
                               tags={"bench.kind": "parent", "bench.harness": "harbor"})
    pid = parent.info.run_id
    status = "FINISHED"
    try:
        client.log_batch(pid, params=[Param(k, _p(v)) for k, v in meta.items() if v is not None],
                         metrics=[Metric(k, float(v), ts, 0)
                                  for k, v in summary_metrics(summary).items()])
        for rec in summary.get("records", []):
            rid = f"{rec['task']}/{rec['config']}/seed{rec['seed']}"
            child = client.create_run(exp_id, run_name=rid, tags={
                "mlflow.parentRunId": pid, "bench.kind": "cell", "bench.task": rec["task"],
                "bench.config": rec["config"], "bench.status": rec["status"]})
            params = {"task": rec["task"], "config": rec["config"], "seed": rec["seed"],
                      "model": rec.get("model"), "status": rec["status"],
                      "exit_code": rec.get("exit_code"), "trial": rec.get("trial"),
                      "error": rec.get("error") or ""}
            client.log_batch(child.info.run_id,
                             params=[Param(k, _p(v)) for k, v in params.items()],
                             metrics=[Metric(k, v, ts, 0)
                                      for k, v in record_metrics(rec).items()],
                             tags=[RunTag("bench.trial", rec.get("trial") or "")])
            client.set_terminated(child.info.run_id, status="FINISHED"
                                  if rec["status"] in VALID_STATUSES else "FAILED")
        with tempfile.TemporaryDirectory(prefix="bench-job-") as tmp:
            for name in ("summary.json", "report.md"):
                if (run_dir / name).is_file():
                    copy = Path(tmp) / name
                    with (run_dir / name).open("rb") as src, copy.open("wb") as dst:
                        red.stream(src, dst)
                    client.log_artifact(pid, str(copy), artifact_path="summary")
            archive = Path(tmp) / f"{job_dir.name}.tar.gz"
            red.archive(job_dir, archive)
            client.log_artifact(pid, str(archive), artifact_path="job")
        if red.count:
            print(f"[mlflow] {red.summary()}")
    except BaseException:
        status = "FAILED"
        raise
    finally:
        client.set_terminated(pid, status=status)
    return pid
