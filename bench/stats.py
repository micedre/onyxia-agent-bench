"""Statistiques du banc : axe efficiency, agregation (moyennes par axe sur les essais valides,
IC bootstrap, delta apparie, bloc de fiabilite, couverture des axes) et detection des pannes
systematiques (coupe-circuit). Ni Harbor, ni k8s, ni MLflow ici.
"""
from __future__ import annotations

import random
import statistics

from bench.core.schema import AXES, VALID_STATUSES, Check, TaskSpec, Transcript, combined_score

# Budget de tokens par defaut pour l'axe efficiency (somme input+output+raisonnement sur
# tous les tours). Ordre de grandeur observe : ~100k tokens par cellule pour un agent nu
# qui reussit une tache simple, ~500k pour une config complete qui epuise son temps.
DEFAULT_BUDGET_TOKENS = 500_000
def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def efficiency_checks(task: TaskSpec, t: Transcript, agent_s: float, status: str) -> list[Check]:
    """Axe efficiency, uniforme pour toutes les taches : cout en tokens et en temps (`agent_s`,
    duree de l'agent) par rapport au budget de la tache ([metadata] budget_tokens / budget_s du
    task.toml, sinon defauts). Score lineaire : 1.0 a cout nul, 0.0 au budget (donc un timeout
    vaut 0 en temps)."""
    if status not in VALID_STATUSES or (t.tokens_total == 0 and not t.events):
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
    s = _clamp(1.0 - agent_s / budget_s)
    checks.append(Check("time_budget", s >= 0.5, s, axis="efficiency",
                        detail=f"{agent_s:.0f}s / budget {budget_s}s"))
    return checks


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


#: Nombre de cellules perdues d'affilee, sans un seul token, qui arrete le run (0 = jamais).
#: Au-dessus de `--workers` pour ne pas se declencher sur un incident passager.
DEFAULT_MAX_CONSECUTIVE_FAILURES = 10


def is_systematic_failure(rec: dict) -> bool:
    """Cellule perdue (hors statuts valides) qui n'a consomme aucun token : l'agent n'a meme pas
    commence a travailler. Un modele mal nomme, un jeton refuse, une limite d'usage atteinte..."""
    return rec.get("status") not in VALID_STATUSES and not rec.get("tokens_total")
