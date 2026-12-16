"""Orchestrateur : pour chaque (task x config x seed), isole, execute, note.

Les cellules sont independantes (repertoire/pod dedie chacune) et executees en parallele
via un ThreadPoolExecutor (`workers`) - adapte ici puisque le cout dominant par cellule est
l'appel agent (subprocess `opencode`, ou cycle de vie complet d'un Job k8s), domine par de
l'attente I/O qui libere le GIL. Seule la finalisation d'une cellule (bookkeeping +
`logger.log_cell` + affichage) est serialisee derriere un verrou.

L'ordre des cellules est melange (graine fixe) : sans ca, elles tournent dans l'ordre
task x config x seed et une saturation du cluster en fin de run efface entierement la
derniere tache (constate : t10 = 15/15 cellules "pod jamais pret" sur un run reel)."""
from __future__ import annotations

import json
import random
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from bench.agents import materialize, parse_transcript
from bench.opencode_driver import BaseDriver
from bench.report import render_markdown
from bench.schema import (
    AXES,
    Check,
    ConfigSpec,
    GradeContext,
    GradeReport,
    RunResult,
    TaskSpec,
    cell_status,
)
from bench.stats import (  # noqa: F401  (reexportes : scripts/merge_runs.py, tests du disjoncteur)
    DEFAULT_BUDGET_TOKENS,
    DEFAULT_MAX_CONSECUTIVE_FAILURES,
    MSG_MAX,
    agent_message,
    aggregate,
    build_rec,
    crashed_rec,
    efficiency_checks,
    is_systematic_failure,
    transcript_metrics,
)
from bench.workspace import build_initial_workspace

SHUFFLE_SEED = 20260902


def _git(ws: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(ws), *args], capture_output=True, text=True)
    return r.stdout


def _init_workspace(ws: Path, task: TaskSpec):
    """Workspace initial : environment/fixtures commitees, puis environment/untracked deposees
    non suivies (voir bench/workspace.py, partage avec les sandboxes Harbor)."""
    build_initial_workspace(task.environment_dir, ws)


def _prune_noise(ws: Path):
    """Supprime les caches d'installation (ex. `.opencode/node_modules`, installes par
    opencode lui-meme pour les providers npm) avant capture/artefacts : ce ne sont pas des
    sorties de l'agent et leur volume (des milliers de fichiers) rend l'upload MLflow
    impraticable."""
    for nm in ws.rglob("node_modules"):
        if nm.is_dir():
            shutil.rmtree(nm, ignore_errors=True)


def _changed_files(ws: Path) -> list[str]:
    out = _git(ws, "status", "--porcelain", "--untracked-files=all")
    files = []
    for line in out.splitlines():
        path = line[3:].strip()
        if path and not path.endswith("/"):
            files.append(path)
    return files


def grade_run(task: TaskSpec, run: RunResult) -> tuple[GradeReport, GradeContext]:
    """Note un RunResult (fichiers deja rapatries dans run.workspace)."""
    run.status = cell_status(run)
    ctx = GradeContext(run.workspace, run.transcript, run.files_changed, run, task=task)
    try:
        checks: list[Check] = task.grade_fn(ctx)
    except Exception as e:  # une task ne doit pas casser le benchmark
        checks = [Check("grader_error", False, 0.0, detail=repr(e))]
    checks += efficiency_checks(task, run)
    ctx.metrics.update(transcript_metrics(run))
    return GradeReport(checks), ctx


#: Copie de travail creee par `bench.outcome.reexecute` pour reexecuter le script de l'agent
#: sans toucher au workspace note. Une fois la cellule notee elle n'a plus d'utilite (les
#: livrables d'origine sont intacts dans `ws/`) et peut peser autant que le workspace.
RERUN_DIR = ".grade_rerun"


def _cleanup_rerun(cell_dir: Path) -> None:
    shutil.rmtree(cell_dir / RERUN_DIR, ignore_errors=True)


def _write_cell_artifacts(cell_dir: Path, run: RunResult, report: GradeReport,
                          ctx: GradeContext):
    cell_dir.mkdir(parents=True, exist_ok=True)
    t = run.transcript
    (cell_dir / "transcript.json").write_text(json.dumps(
        {"text": t.text,
         "events": [e.__dict__ for e in t.events],
         "tokens_in": t.tokens_in, "tokens_out": t.tokens_out,
         "tokens_reasoning": t.tokens_reasoning, "cost": t.cost,
         "assistant_turns": t.assistant_turns,
         "context_tokens_first": t.context_tokens_first,
         "context_tokens_last": t.context_tokens_last,
         "permission_rejections": t.permission_rejections, "tool_errors": t.tool_errors,
         "subagent_calls": t.subagent_calls},
        indent=2, ensure_ascii=False), encoding="utf-8")
    # Sortie brute d'opencode (nd-JSON + [STDERR]/[TIMEOUT]) : la seule source pour
    # re-noter/re-parser une cellule apres coup (voir `bench regrade`).
    if t.raw_stdout:
        (cell_dir / "raw.ndjson").write_text(t.raw_stdout, encoding="utf-8")
    (cell_dir / "grade_report.json").write_text(json.dumps(
        {**report.to_dict(), "metrics": ctx.metrics, "files_changed": run.files_changed,
         "error": run.error, "status": run.status, "exit_code": run.exit_code,
         "timed_out": run.timed_out, "wall_clock_s": round(run.wall_clock_s, 3),
         "agent_s": round(run.agent_s, 3)},
        indent=2, ensure_ascii=False), encoding="utf-8")


def run_cell(task: TaskSpec, config: ConfigSpec, base: str, configs_dir: Path,
             model: str, seed: int, driver: BaseDriver, cell_dir: Path,
             agent: str = "opencode") -> tuple:
    ws = cell_dir / "ws"
    _init_workspace(ws, task)
    # `task.model` (ex. modele vision de t11) est un modele du fournisseur opencode : il ne
    # s'applique pas a un autre agent, dont le --model est celui du run.
    cell_model = (task.model or model) if agent == "opencode" else model
    materialize(agent, config, configs_dir, base, ws, model=cell_model)

    run: RunResult = driver.run(task, ws, cell_model, seed, config.id)
    _prune_noise(ws)
    run.files_changed = _changed_files(ws)
    report, ctx = grade_run(task, run)
    _write_cell_artifacts(cell_dir, run, report, ctx)
    _cleanup_rerun(cell_dir)
    return run, report, ctx


def _finalize(records: list[dict], out_dir: Path, meta: dict, low: str, high: str) -> dict:
    summary = aggregate(records, low=low, high=high)
    summary["meta"] = meta
    summary["records"] = records
    (out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    report_md = render_markdown(summary, meta)
    (out_dir / "report.md").write_text(report_md, encoding="utf-8")
    return summary, report_md


def run_benchmark(tasks: list[TaskSpec], configs: list[ConfigSpec], base: str,
                  configs_dir: Path, model: str, seeds: int, driver: BaseDriver,
                  out_dir: Path, logger, workers: int = 1, meta: dict | None = None,
                  agent: str = "opencode",
                  max_consecutive_failures: int = DEFAULT_MAX_CONSECUTIVE_FAILURES) -> dict:
    records: list[dict] = []
    lock = threading.Lock()
    abort = threading.Event()
    state = {"streak": 0, "skipped": 0, "aborted": None}
    cells = [(task, config, seed, out_dir / task.id / config.id / f"seed{seed}")
             for task in tasks for config in configs for seed in range(seeds)]
    random.Random(SHUFFLE_SEED).shuffle(cells)

    def run_and_finalize(task: TaskSpec, config: ConfigSpec, seed: int, cell_dir: Path):
        if abort.is_set():            # run interrompu : on ne lance plus de cellule
            with lock:
                state["skipped"] += 1
            return
        try:
            run, report, ctx = run_cell(task, config, base, configs_dir,
                                        model, seed, driver, cell_dir, agent=agent)
            rec = build_rec(task.id, config.id, seed, run, report, ctx.metrics)
        except Exception as e:  # une cellule ne doit jamais casser tout le run
            run = None
            rec = crashed_rec(task.id, config.id, seed, repr(e))
        # Seule etape serialisee : le reste (isolation, execution agent, notation) tourne
        # deja en parallele au-dessus, sans etat partage.
        with lock:
            records.append(rec)
            if run is not None:
                logger.log_cell(run, report, ctx.metrics, cell_dir)
            _print_cell(rec)
            state["streak"] = state["streak"] + 1 if is_systematic_failure(rec) else 0
            if (max_consecutive_failures and state["streak"] >= max_consecutive_failures
                    and not abort.is_set()):
                last = rec.get("agent_message") or rec.get("error") or "(pas de message)"
                state["aborted"] = {
                    "reason": f"{state['streak']} cellules perdues d'affilee sans aucun token",
                    "last_message": last[:MSG_MAX]}
                abort.set()
                print(f"\n!!! RUN INTERROMPU : {state['aborted']['reason']}. Dernier message : "
                      f"{last[:200]}\n!!! Les cellules deja lancees se terminent, les autres sont "
                      "abandonnees.\n", flush=True)

    meta = dict(meta or {})
    meta.update({"run_name": out_dir.name, "agent": agent, "model": model, "seeds": seeds,
                 "tasks": [t.id for t in tasks], "configs": [c.id for c in configs]})
    with logger:
        if hasattr(logger, "log_meta"):
            logger.log_meta(meta)
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = [pool.submit(run_and_finalize, *cell) for cell in cells]
            for future in as_completed(futures):
                future.result()  # relance ici toute exception non-cellule (bug reel)
        if state["aborted"]:
            meta["aborted"] = {**state["aborted"], "cells_skipped": state["skipped"]}
        # ordre stable dans summary/report quel que soit l'ordre d'execution
        records.sort(key=lambda r: (r["task"], r["config"], r["seed"]))
        summary, report_md = _finalize(records, out_dir, meta, configs[0].id, configs[-1].id)
        logger.log_summary(summary, report_md)
    return summary


# --------------------------------------------------------------------------------------
# Re-notation d'un run existant (graders/parseur modifies) sans relancer les agents
# --------------------------------------------------------------------------------------
def regrade_run(run_dir: Path, tasks: dict[str, TaskSpec], out_dir: Path | None = None) -> dict:
    """Recharge chaque cellule (`ws/` + `raw.ndjson` ou l'ancien `transcript.json`), re-parse
    le transcript, re-execute grade(ctx) et reconstruit summary/report dans `out_dir`
    (defaut : `<run_dir>/regrade/`). Les cellules dont la tache n'existe plus sont ignorees."""
    old = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    old_recs = {(r["task"], r["config"], r["seed"]): r for r in old.get("records", [])}
    meta = old.get("meta") or {"run_name": run_dir.name, "model": "?", "seeds": "?",
                               "tasks": sorted({k[0] for k in old_recs}),
                               "configs": sorted({k[1] for k in old_recs})}
    out_dir = out_dir or (run_dir / "regrade")
    out_dir.mkdir(parents=True, exist_ok=True)
    records = []
    for (task_id, config_id, seed), orec in sorted(old_recs.items()):
        task = tasks.get(task_id)
        cell_dir = run_dir / task_id / config_id / f"seed{seed}"
        ws = cell_dir / "ws"
        if task is None or not ws.is_dir():
            continue
        raw_path = cell_dir / "raw.ndjson"
        if raw_path.is_file():
            raw = raw_path.read_text(encoding="utf-8", errors="replace")
        else:
            tj = json.loads((cell_dir / "transcript.json").read_text(encoding="utf-8"))
            raw = tj.get("text", "")  # anciens runs : le texte etait le stdout brut
        transcript = parse_transcript(meta.get("agent", "opencode"), raw)
        run = RunResult(task_id, config_id, meta.get("model", "?"), seed, ws, transcript,
                        exit_code=orec.get("exit_code", 1 if orec.get("error") else 0),
                        timed_out=bool(orec.get("timed_out")) or "exit=124" in (orec.get("error") or ""),
                        wall_clock_s=orec.get("wall_clock_s", 0.0), error=orec.get("error"))
        run.agent_s = orec.get("agent_s", 0.0)
        run.files_changed = _changed_files(ws)
        report, ctx = grade_run(task, run)
        (out_dir / task_id / config_id / f"seed{seed}").mkdir(parents=True, exist_ok=True)
        (out_dir / task_id / config_id / f"seed{seed}" / "grade_report.json").write_text(
            json.dumps({**report.to_dict(), "metrics": ctx.metrics, "status": run.status,
                        "error": run.error}, indent=2, ensure_ascii=False), encoding="utf-8")
        records.append(build_rec(task_id, config_id, seed, run, report, ctx.metrics))
        _cleanup_rerun(cell_dir)
    configs = meta.get("configs") or sorted({r["config"] for r in records})
    summary, _ = _finalize(records, out_dir, meta, configs[0], configs[-1])
    return summary


def _print_cell(rec: dict):
    scores = " ".join(f"{a[:4]}={rec['axis_scores'][a]:.2f}"
                      for a in AXES + ["combined"] if rec["axis_scores"].get(a) is not None)
    extra = f" steps2diag={rec['metrics'].get('steps_to_diagnosis')}" \
        if "steps_to_diagnosis" in rec["metrics"] else ""
    status = "" if rec.get("status", "ok") == "ok" else f" [{rec['status']}]"
    msg = f' msg="{rec["agent_message"][:120]}"' if rec.get("agent_message") else ""
    print(f"  [{rec['task']:16s} {rec['config']:3s} s{rec['seed']}]{status} {scores} "
          f"tok={rec['tokens_total']} turns={rec.get('assistant_turns', 0)} "
          f"tools={rec['tool_calls']} rej={rec.get('permission_rejections', 0)}{extra}{msg}")
