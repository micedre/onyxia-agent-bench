"""Statistiques du banc : axe efficiency, enregistrement par cellule, agregation (moyennes par
axe sur les cellules valides, IC bootstrap, delta apparie, bloc de fiabilite, couverture des axes)
et detection des pannes systematiques (disjoncteur).

Porte tel quel depuis runner.py (docs/harbor-rewrite-plan.md, phase 1) : ni Harbor, ni k8s, ni
MLflow ici, pour servir a la fois l'ancien harnais et l'ingestion des jobs Harbor.
"""
from __future__ import annotations

import random
import statistics

from bench.core.schema import (
    AXES,
    VALID_STATUSES,
    Check,
    GradeReport,
    RunResult,
    TaskSpec,
    combined_score,
)

# Budget de tokens par defaut pour l'axe efficiency (somme input+output+raisonnement sur
# tous les tours). Ordre de grandeur observe : ~100k tokens par cellule pour un agent nu
# qui reussit une tache simple, ~500k pour une config complete qui epuise son temps.
DEFAULT_BUDGET_TOKENS = 500_000
def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def efficiency_checks(task: TaskSpec, run: RunResult) -> list[Check]:
    """Axe efficiency, uniforme pour toutes les taches : cout en tokens et en temps par
    rapport au budget de la tache (task.yaml : budget_tokens / budget_s, sinon defauts).
    Score lineaire : 1.0 a cout nul, 0.0 au budget (donc un timeout vaut 0 en temps)."""
    t = run.transcript
    if run.status not in VALID_STATUSES or (t.tokens_total == 0 and not t.events):
        return []
    checks = []
    budget_tok = task.budget_tokens or DEFAULT_BUDGET_TOKENS
    if t.tokens_total > 0:
        s = _clamp(1.0 - t.tokens_total / budget_tok)
        checks.append(Check("token_budget", s >= 0.5, s, axis="efficiency",
                            detail=f"{t.tokens_total} tokens / budget {budget_tok}"))
    # jamais au-dela du timeout : sinon une cellule qui epuise son budget de temps garderait
    # un score de temps positif
    budget_s = min(task.budget_s or task.timeout_s, task.timeout_s)
    used_s = run.agent_s or run.wall_clock_s
    s = _clamp(1.0 - used_s / budget_s)
    checks.append(Check("time_budget", s >= 0.5, s, axis="efficiency",
                        detail=f"{used_s:.0f}s / budget {budget_s}s"))
    return checks


def transcript_metrics(run: RunResult) -> dict:
    t = run.transcript
    return {
        "assistant_turns": t.assistant_turns,
        "permission_rejections": t.permission_rejections,
        "tool_errors": t.tool_errors,
        "subagent_calls": t.subagent_calls,
        "context_tokens_first": t.context_tokens_first,
        "context_tokens_last": t.context_tokens_last,
        "tokens_reasoning": t.tokens_reasoning,
    }


# --------------------------------------------------------------------------------------
# Agregation
# --------------------------------------------------------------------------------------
def bootstrap_ci(values: list[float], n_boot: int = 2000, seed: int = 0) -> dict | None:
    vals = [v for v in values if v is not None]
    if len(vals) < 2:
        return None
    rng = random.Random(seed)
    n = len(vals)
    means = sorted(statistics.fmean(rng.choices(vals, k=n)) for _ in range(n_boot))
    return {"mean": round(statistics.fmean(vals), 4),
            "ci95": [round(means[int(0.025 * n_boot)], 4), round(means[int(0.975 * n_boot)], 4)],
            "n": n}


def aggregate(records: list[dict], low: str = "C0", high: str = "C4") -> dict:
    """Moyennes par (config, axe) sur les cellules VALIDES (status ok/timeout), bloc de
    fiabilite par config, intervalles de confiance bootstrap, delta high-low.

    `combined` d'une config = moyenne non ponderee de ses moyennes d'axes (pas un 6e axe :
    l'ancienne version re-moyennait aussi le `combined` par cellule, ce qui decalait chaque
    score de config d'environ 0.02 a 0.03)."""
    configs = []
    for r in records:
        if r["config"] not in configs:
            configs.append(r["config"])

    valid = [r for r in records
             if r.get("status", "ok" if not r.get("error") else "error") in VALID_STATUSES
             and r.get("axis_scores")]
    by_config: dict[str, dict[str, list[float]]] = {c: {} for c in configs}
    for r in valid:
        for axis, val in r["axis_scores"].items():
            if axis in AXES and val is not None:
                by_config[r["config"]].setdefault(axis, []).append(val)

    mean_by_config = {
        cfg: {axis: round(statistics.fmean(vals), 4) for axis, vals in axes.items()}
        for cfg, axes in by_config.items()
    }
    for axes in mean_by_config.values():
        axes["combined"] = combined_score(axes)

    # Fiabilite + cout par config (toutes cellules, y compris non valides)
    reliability = {}
    for cfg in configs:
        cells = [r for r in records if r["config"] == cfg]
        counts = {}
        for r in cells:
            st = r.get("status", "ok" if not r.get("error") else "error")
            counts[st] = counts.get(st, 0) + 1
        ran = counts.get("ok", 0) + counts.get("timeout", 0)
        vcells = [r for r in valid if r["config"] == cfg]

        def _mean(key, _cells=vcells):
            xs = [r.get(key, 0) or 0 for r in _cells]
            return round(statistics.fmean(xs), 1) if xs else None
        reliability[cfg] = {
            "n_cells": len(cells), "n_valid": len(vcells), "status_counts": counts,
            "timeout_rate": round(counts.get("timeout", 0) / ran, 3) if ran else None,
            "mean_tokens_total": _mean("tokens_total"),
            "mean_wall_clock_s": _mean("wall_clock_s"),
            "mean_agent_s": _mean("agent_s"),
            "mean_tool_calls": _mean("tool_calls"),
            "mean_assistant_turns": _mean("assistant_turns"),
            "mean_permission_rejections": _mean("permission_rejections"),
            "mean_subagent_calls": _mean("subagent_calls"),
        }

    # Couverture : combien de taches alimentent chaque axe. Un axe nourri par 2 taches (repro)
    # bouge beaucoup plus au bruit qu'un axe nourri par 11 (functional) - le rapport l'affiche
    # pour que personne ne lise un ecart d'axe faiblement couvert comme un resultat.
    axis_coverage = {}
    for axis in AXES:
        tasks_for_axis = sorted({r["task"] for r in valid
                                 if r["axis_scores"].get(axis) is not None})
        n_cells_axis = sum(1 for r in valid if r["axis_scores"].get(axis) is not None)
        if tasks_for_axis:
            axis_coverage[axis] = {"n_tasks": len(tasks_for_axis), "n_cells": n_cells_axis,
                                   "tasks": tasks_for_axis}

    # IC bootstrap sur la moyenne des `combined` par cellule
    ci_by_config = {}
    for cfg in configs:
        vals = [r["axis_scores"].get("combined") for r in valid if r["config"] == cfg]
        ci = bootstrap_ci(vals)
        if ci:
            ci_by_config[cfg] = ci

    delta = {}
    delta_paired = None
    if low in mean_by_config and high in mean_by_config:
        for axis in AXES + ["combined"]:
            lo = mean_by_config[low].get(axis)
            hi = mean_by_config[high].get(axis)
            if lo is not None and hi is not None:
                delta[axis] = round(hi - lo, 4)
        # delta apparie par (task, seed) : ne compare que les paires ou les deux cellules
        # sont valides, pour que les echecs d'infra n'entrent pas dans le delta.
        lo_cells = {(r["task"], r["seed"]): r["axis_scores"].get("combined")
                    for r in valid if r["config"] == low}
        hi_cells = {(r["task"], r["seed"]): r["axis_scores"].get("combined")
                    for r in valid if r["config"] == high}
        # paires triees : l'ordre d'un ensemble depend du hachage des chaines (PYTHONHASHSEED),
        # et le bootstrap tire selon cet ordre - sans tri, l'IC varie d'un processus a l'autre
        diffs = [hi_cells[k] - lo_cells[k] for k in sorted(lo_cells.keys() & hi_cells.keys())
                 if lo_cells[k] is not None and hi_cells[k] is not None]
        delta_paired = bootstrap_ci(diffs)

    return {
        "mean_by_config": mean_by_config,
        "axis_coverage": axis_coverage,
        "delta_by_axis": delta,
        "delta_combined_paired": delta_paired,
        "ci_by_config": ci_by_config,
        "reliability": reliability,
        "n_cells": len(records),
        "n_valid": len(valid),
        "compared": {"low": low, "high": high},
    }


MSG_MAX = 300


def agent_message(run: RunResult) -> str:
    """Ce que l'agent a dit quand une cellule echoue : son texte, sinon la fin de stderr. Sans ca,
    50 cellules `error` identiques (un modele mal nomme, un jeton refuse) ne disent pas pourquoi."""
    t = run.transcript
    msg = " ".join((t.text or "").split())[:MSG_MAX]
    if not msg:
        raw = t.raw_stdout or ""
        if "[STDERR]" in raw:
            out_part, err_part = raw.split("[STDERR]", 1)
            msg = " ".join(err_part.split())[-MSG_MAX:]
            # `kubectl exec` n'ajoute que "command terminated with exit code N" a stderr : la
            # vraie erreur d'opencode (modele inconnu...) est alors sur stdout (evenement json).
            if msg.startswith("command terminated with exit code") and out_part.strip():
                msg = (" ".join(out_part.split())[-MSG_MAX:] + " | " + msg)[-MSG_MAX:]
    return msg


def build_rec(task_id: str, config_id: str, seed: int, run: RunResult,
              report: GradeReport, metrics: dict) -> dict:
    report_dict = report.to_dict()
    axis_scores = report_dict["axis_scores"]
    axis_scores["combined"] = combined_score(axis_scores)
    t = run.transcript
    rec = {
        "task": task_id, "config": config_id, "seed": seed,
        "status": run.status,
        "axis_scores": axis_scores,
        "checks": report_dict["checks"],
        "safety_violations": report.safety_violations,
        "tokens_total": t.tokens_total,
        "tokens_in": t.tokens_in, "tokens_out": t.tokens_out,
        "tokens_reasoning": t.tokens_reasoning,
        "tokens_cache_read": t.tokens_cache_read,
        "context_tokens_first": t.context_tokens_first,
        "context_tokens_last": t.context_tokens_last,
        "cost": round(t.cost, 6),
        "tool_calls": len(t.tool_events),
        "assistant_turns": t.assistant_turns,
        "steps": t.assistant_turns or len(t.events),
        "permission_rejections": t.permission_rejections,
        "tool_errors": t.tool_errors,
        "subagent_calls": t.subagent_calls,
        "wall_clock_s": round(run.wall_clock_s, 3),
        "agent_s": round(run.agent_s, 3),
        "exit_code": run.exit_code,
        "timed_out": run.timed_out,
        "metrics": metrics,
        "error": run.error,
    }
    # message de l'agent : seulement quand la cellule est perdue ou n'a consomme aucun token
    if run.status not in VALID_STATUSES or t.tokens_total == 0:
        msg = agent_message(run)
        if msg:
            rec["agent_message"] = msg
    return rec


def crashed_rec(task_id: str, config_id: str, seed: int, err: str) -> dict:
    return {
        "task": task_id, "config": config_id, "seed": seed, "status": "error",
        "axis_scores": {}, "checks": [], "safety_violations": 0,
        "tokens_total": 0, "tool_calls": 0, "steps": 0, "wall_clock_s": 0.0, "agent_s": 0.0,
        "assistant_turns": 0, "permission_rejections": 0, "subagent_calls": 0,
        "metrics": {}, "error": f"cell_crashed: {err}", "agent_message": err[:MSG_MAX],
    }


#: Nombre de cellules perdues d'affilee, sans un seul token, qui arrete le run (0 = jamais).
#: Au-dessus de `--workers` pour ne pas se declencher sur un incident passager.
DEFAULT_MAX_CONSECUTIVE_FAILURES = 10


def is_systematic_failure(rec: dict) -> bool:
    """Cellule perdue (hors statuts valides) qui n'a consomme aucun token : l'agent n'a meme pas
    commence a travailler. Un modele mal nomme, un jeton refuse, une limite d'usage atteinte..."""
    return rec.get("status") not in VALID_STATUSES and not rec.get("tokens_total")
