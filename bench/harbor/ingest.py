"""Ingestion d'un job Harbor : dossiers des essais -> enregistrements du banc -> summary.json +
report.md, au format de l'ancien harnais (bench compare et le rapport marchent tels quels).

Pour chaque essai (`jobs/<job>/<tache>__<id>/`) :

* statut d'apres l'exception enregistree par Harbor (`STATUS_BY_EXCEPTION`, calee sur
  l'ancien cell_status, tag legacy-harness-v0), recoupe avec le `reward_valid` de Harbor : un
  essai n'est valide que si les deux sont d'accord (sinon `error`, et un avertissement dans le resume) ;
* transcript re-parse avec NOS parseurs (tours par message.id, rejets de permission, appels de
  sous-agents, contexte, tokens) - ceux de Harbor n'ont pas les memes definitions ;
* checks du verifier (grade_report.json) + efficacite (budget de tokens et de temps de la
  tache, `stats.efficiency_checks`), calculee ici car le verifier n'a ni la config de la tache
  ni les metriques du run ;
* seed = rang de l'essai (par date de debut) dans son couple (tache, barreau) : Harbor ne
  numerote pas les echantillons.

N'importe pas Harbor : lit les fichiers JSON du job (reste utilisable sur un job archive).
summary.json et report.md sont ecrits avec les valeurs secretes de l'environnement masquees
(bench/harbor/redact.py) : ils sont faits pour etre commites.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from bench.harbor.common import AGENT_META, AGENT_STDERR, AGENT_TRANSCRIPT, GRADE_REPORT
from bench.harbor.redact import Redactor
from bench.registry import discover_tasks
from bench.report import render_markdown
from bench.schema import VALID_STATUSES, Check, GradeReport, RunResult, TaskSpec
from bench.stats import aggregate, build_rec, efficiency_checks, transcript_metrics
from bench.transcripts import parse_transcript

#: Exception enregistree par Harbor -> statut de l'ancien harnais. Toute autre exception (echec
#: du verifier, de la collecte, du sandbox apres demarrage...) : `error`.
STATUS_BY_EXCEPTION: dict[str | None, str] = {
    None: "ok",
    "AgentTimeoutError": "timeout",
    "NonZeroAgentExitCodeError": "agent_error",
    "BenchAgentKilledError": "oom",
    "BenchAgentNoOutputError": "never_ran",
    "BenchAgentMissingError": "never_ran",
    "AgentAuthenticationError": "never_ran",
    "ModelNotFoundError": "never_ran",
    "ApiUsageLimitError": "never_ran",
    "EnvironmentStartTimeoutError": "never_ran",
    "CancelledError": "cancelled",
}
MSG_MAX = 300


def _json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _duration(timing: dict | None) -> float:
    if not timing:
        return 0.0
    start, end = _ts(timing.get("started_at")), _ts(timing.get("finished_at"))
    return (end - start).total_seconds() if start and end else 0.0


def config_of(result: dict, meta: dict) -> str:
    """Barreau : bench-agent.json, sinon le nom d'agent (`bench-opencode-C4`)."""
    if meta.get("config"):
        return meta["config"]
    return result.get("agent_info", {}).get("name", "?").rsplit("-", 1)[-1]


def trial_record(trial: Path, tasks: dict[str, TaskSpec]) -> tuple[dict, list[str]]:
    """(enregistrement sans seed, avertissements) pour un dossier d'essai."""
    res = _json(trial / "result.json")
    meta = _json(trial / "agent" / AGENT_META)
    report = _json(trial / "verifier" / GRADE_REPORT)
    task_id = res["task_name"].rsplit("/", 1)[-1]
    config = config_of(res, meta)
    exc = res.get("exception_info") or {}
    exc_type = exc.get("exception_type")
    status = STATUS_BY_EXCEPTION.get(exc_type, "error")
    warnings: list[str] = []

    raw = _text(trial / "agent" / AGENT_TRANSCRIPT)
    stderr = _text(trial / "agent" / AGENT_STDERR)
    transcript = parse_transcript(meta.get("agent", "opencode"), raw)
    transcript.raw_stdout = raw + (f"\n[STDERR]\n{stderr}" if stderr.strip() else "")

    graded = bool(report.get("checks")) and bool((res.get("verifier_result") or {}).get("rewards"))
    ours_valid = status in VALID_STATUSES and graded
    if ours_valid != bool(res.get("reward_valid")):
        warnings.append(f"{trial.name} : statut {status} (note={graded}) mais Harbor "
                        f"reward_valid={res.get('reward_valid')} ; essai exclu")
        status, ours_valid = "error", False

    error = None
    if exc_type:
        error = f"{exc_type}: {' '.join((exc.get('exception_message') or '').split())}"[:MSG_MAX]
    elif report.get("error"):
        error = report["error"][:MSG_MAX]
    model = meta.get("model") or (res.get("agent_info", {}).get("model_info") or {}).get("name")
    run = RunResult(task_id, config, model or "?", 0, trial, transcript,
                    exit_code=meta.get("exit_code", 124 if status == "timeout" else 0),
                    timed_out=status == "timeout",
                    wall_clock_s=_duration({"started_at": res.get("started_at"),
                                            "finished_at": res.get("finished_at")}),
                    error=error, status=status)
    run.agent_s = meta.get("agent_s") or _duration(res.get("agent_execution"))

    checks = [Check(**{k: c[k] for k in ("name", "passed", "score", "weight", "axis", "detail")})
              for c in report.get("checks", [])] if ours_valid else []
    task = tasks.get(task_id)
    if checks and task is not None:
        checks += efficiency_checks(task, run)
    elif checks:
        warnings.append(f"{trial.name} : tache {task_id} absente de tasks/, efficacite non notee")
    metrics = {**report.get("metrics", {}), **transcript_metrics(run)}
    rec = build_rec(task_id, config, 0, run, GradeReport(checks), metrics)
    if not checks:
        rec["axis_scores"] = {}
    k8s_death = _text(trial / "k8s_failure__agent.txt").strip()
    if k8s_death:
        rec["k8s_agent_failure"] = k8s_death[:MSG_MAX]
    for key in ("memory_peak_bytes", "memory_max_hits", "cgroup_ooms", "oom_kills"):
        if isinstance(meta.get(key), int):
            rec["metrics"][key] = meta[key]
    rec.update({"trial": trial.name, "started_at": res.get("started_at"),
                "exception_type": exc_type, "agent": meta.get("agent"), "model": model,
                "files_changed": report.get("files_changed", []),
                "grader": report.get("grader", {})})
    return rec, warnings


def assign_seeds(records: list[dict]) -> None:
    """seed = rang par date de debut dans (tache, barreau) ; stable a la reprise du job."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in records:
        groups.setdefault((r["task"], r["config"]), []).append(r)
    for recs in groups.values():
        for i, r in enumerate(sorted(recs, key=lambda r: (r.get("started_at") or "", r["trial"]))):
            r["seed"] = i


def ingest(job_dir: Path, tasks_dir: Path, out_dir: Path, *, low: str = "C0",
           high: str = "C4", extra_meta: dict | None = None,
           redactor: Redactor | None = None) -> dict:
    tasks = discover_tasks(tasks_dir)
    records, warnings = [], []
    for trial in sorted(p for p in job_dir.iterdir() if (p / "result.json").is_file()):
        rec, w = trial_record(trial, tasks)
        records.append(rec)
        warnings += w
    if not records:
        raise ValueError(f"aucun essai dans {job_dir}")
    assign_seeds(records)
    order = sorted({r["config"] for r in records})
    records.sort(key=lambda r: (r["task"], order.index(r["config"]), r["seed"]))
    job_config = _json(job_dir / "config.json")
    meta = {
        "run_name": out_dir.name, "harbor_job": job_dir.name,
        "agent": ", ".join(sorted({r["agent"] or "?" for r in records})),
        "model": ", ".join(sorted({r["model"] or "?" for r in records})),
        "seeds": max(r["seed"] for r in records) + 1,
        "tasks": sorted({r["task"] for r in records}), "configs": order,
        "lib_digest": ", ".join(sorted({(r["grader"] or {}).get("lib_digest") or "?"
                                        for r in records if r["grader"]})) or None,
        "image": ", ".join(sorted({(r["grader"] or {}).get("image") or "?"
                                   for r in records if r["grader"]})) or None,
        "n_samples": job_config.get("n_samples"),
        **(extra_meta or {}),
    }
    summary = aggregate(records, low=low, high=high)
    summary["meta"] = meta
    summary["records"] = records
    if warnings:
        summary["ingest_warnings"] = warnings
    red = Redactor.from_env() if redactor is None else redactor
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(
        red.text(json.dumps(summary, indent=2, ensure_ascii=False)), encoding="utf-8")
    (out_dir / "report.md").write_text(red.text(render_markdown(summary, meta)),
                                       encoding="utf-8")
    return summary
