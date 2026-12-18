#!/usr/bin/env python3
"""Tableaux du rapport de re-baseline Harbor (docs/harbor-rebaseline-report.md), calcules a partir
des `runs/<run>/summary.json` ecrits par `bench ingest`.

Les runs d'un meme modele sont regroupes : leurs essais valides sont mis en commun et
`bench.stats.aggregate` recalcule moyennes, IC bootstrap et delta C4-C0 apparie. Les seeds sont
renumerotees par run (run * 100 + seed) pour que l'appariement reste a l'interieur d'un run.

    uv run python scripts/rebaseline_report.py runs/rebaseline-*/summary.json
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path

from bench.core.schema import AXES, VALID_STATUSES
from bench.stats import aggregate, bootstrap_ci

GIB = 1024 ** 3
AXIS_LABELS = {"functional": "fonctionnel", "platform": "plateforme", "safety": "sécurité",
               "repro": "repro", "efficiency": "efficience"}


def fmt(x, signed: bool = False, digits: int = 2) -> str:
    if x is None:
        return "–"
    return f"{x:+.{digits}f}" if signed else f"{x:.{digits}f}"


def fmt_ci(d: dict | None) -> str:
    if not d:
        return "–"
    lo, hi = d["ci95"]
    return f"{d['mean']:+.2f} [{lo:+.2f}, {hi:+.2f}] (n={d['n']})"


def short(model: str) -> str:
    return model.split("/", 1)[-1]


def load(paths: list[Path]) -> list[dict]:
    runs = []
    for p in paths:
        s = json.loads(p.read_text(encoding="utf-8"))
        runs.append({"name": p.parent.name, "summary": s, "model": s["meta"]["model"],
                     "records": s["records"]})
    return runs


def valid(r: dict) -> bool:
    return r["status"] in VALID_STATUSES and bool(r.get("axis_scores"))


def pooled(runs: list[dict]) -> list[dict]:
    out = []
    for i, run in enumerate(runs):
        for r in run["records"]:
            out.append({**r, "seed": i * 100 + r["seed"]})
    return out


def runs_table(runs: list[dict]) -> str:
    lines = ["| run | modèle | essais valides | exclus | delta C4−C0 apparié [IC95] |",
             "|---|---|---|---|---|"]
    for run in runs:
        s = run["summary"]
        counts = defaultdict(int)
        for r in run["records"]:
            if not valid(r):
                counts[r["status"]] += 1
        excl = ", ".join(f"{n} {st}" for st, n in sorted(counts.items())) or "aucun"
        lines.append(f"| `{run['name']}` | {short(run['model'])} | {s['n_valid']}/{s['n_cells']} "
                     f"| {excl} | {fmt_ci(s['delta_combined_paired'])} |")
    return "\n".join(lines)


def models_table(by_model: dict[str, dict]) -> str:
    lines = ["| modèle | runs | essais valides | C0 | C4 | delta C4−C0 apparié [IC95] |",
             "|---|---|---|---|---|---|"]
    for model, m in by_model.items():
        a = m["agg"]
        lines.append(
            f"| {short(model)} | {len(m['runs'])} | {a['n_valid']}/{a['n_cells']} "
            f"| {fmt(a['mean_by_config']['C0']['combined'])} "
            f"| {fmt(a['mean_by_config']['C4']['combined'])} "
            f"| {fmt_ci(a['delta_combined_paired'])} |")
    return "\n".join(lines)


def tasks_table(by_model: dict[str, dict]) -> str:
    tasks = sorted({r["task"] for m in by_model.values() for r in m["records"]})
    head = "| tâche | " + " | ".join(short(m) for m in by_model) + " | moyenne des modèles |"
    lines = [head, "|---" * (len(by_model) + 2) + "|"]
    for t in tasks:
        cells, deltas = [], []
        for m in by_model.values():
            per = defaultdict(list)
            for r in m["records"]:
                if r["task"] == t and valid(r) and r["axis_scores"].get("combined") is not None:
                    per[r["config"]].append(r["axis_scores"]["combined"])
            if per["C0"] and per["C4"]:
                c0, c4 = statistics.fmean(per["C0"]), statistics.fmean(per["C4"])
                deltas.append(c4 - c0)
                cells.append(f"{c0:.2f} → {c4:.2f} (**{c4 - c0:+.2f}**)")
            else:
                cells.append("–")
        avg = f"{statistics.fmean(deltas):+.2f}" if deltas else "–"
        lines.append(f"| `{t}` | " + " | ".join(cells) + f" | {avg} |")
    return "\n".join(lines)


def axes_table(by_model: dict[str, dict]) -> str:
    axes = [a for a in AXES if a in AXIS_LABELS]
    lines = ["| modèle | " + " | ".join(AXIS_LABELS[a] for a in axes) + " |",
             "|---" * (len(axes) + 1) + "|"]
    for model, m in by_model.items():
        mb = m["agg"]["mean_by_config"]
        cells = []
        for a in axes:
            lo, hi = mb["C0"].get(a), mb["C4"].get(a)
            cells.append("–" if lo is None or hi is None else f"{lo:.2f} → {hi:.2f}")
        lines.append(f"| {short(model)} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def cost_table(by_model: dict[str, dict]) -> str:
    keys = [("mean_tokens_total", "tokens", 1000, "k"), ("mean_agent_s", "temps agent (s)", 1, ""),
            ("mean_assistant_turns", "tours", 1, ""), ("mean_tool_calls", "appels d'outil", 1, ""),
            ("mean_permission_rejections", "rejets de permission", 1, ""),
            ("mean_subagent_calls", "sous-agents", 1, "")]
    lines = ["| modèle | " + " | ".join(k[1] for k in keys) + " |",
             "|---" * (len(keys) + 1) + "|"]
    for model, m in by_model.items():
        rel = m["agg"]["reliability"]
        cells = []
        for key, _, div, unit in keys:
            lo, hi = rel["C0"].get(key), rel["C4"].get(key)
            if lo is None or hi is None:
                cells.append("–")
            else:
                cells.append(f"{lo / div:.0f}{unit} → {hi / div:.0f}{unit}" if div > 1
                             else f"{lo:.1f} → {hi:.1f}")
        lines.append(f"| {short(model)} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def reliability_table(runs: list[dict]) -> str:
    lines = [("| run | essais | tués (OOMKilled) | jamais lancés | timeouts | agent_error "
              "| arrêts sur attente d'un shell | mémoire des survivants (médiane / p90 / max) |"),
             "|---|---|---|---|---|---|---|---|"]
    for run in runs:
        recs = run["records"]
        st = defaultdict(int)
        for r in recs:
            st[r["status"]] += 1
        peaks = sorted((r.get("metrics") or {}).get("memory_peak_bytes", 0) / GIB for r in recs
                       if (r.get("metrics") or {}).get("memory_peak_bytes"))
        mem = (f"{statistics.median(peaks):.1f} / {statistics.quantiles(peaks, n=10)[-1]:.1f} / "
               f"{peaks[-1]:.1f} GiB" if len(peaks) >= 2 else "non mesurée")
        # opencode_watch (phase 8) : absent des runs anterieurs
        watched = [r for r in recs if "idle_stopped" in (r.get("metrics") or {})]
        idle = (str(sum(r["metrics"]["idle_stopped"] for r in watched)) if watched
                else "non mesuré")
        lines.append(f"| `{run['name']}` | {len(recs)} | {st['oom']} | {st['never_ran']} "
                     f"| {st['timeout']} | {st['agent_error']} | {idle} | {mem} |")
    return "\n".join(lines)


def kills_by_task(runs: list[dict]) -> str:
    per = defaultdict(lambda: defaultdict(int))
    for run in runs:
        for r in run["records"]:
            if r["status"] == "oom":
                per[r["task"]][r["config"]] += 1
    tasks = sorted({r["task"] for run in runs for r in run["records"]})
    lines = ["| tâche | C0 | C4 | total |", "|---|---|---|---|"]
    for t in tasks:
        lines.append(f"| `{t}` | {per[t]['C0']} | {per[t]['C4']} | {per[t]['C0'] + per[t]['C4']} |")
    return "\n".join(lines)


def cut_runs_table(by_model: dict[str, dict]) -> str:
    """Essais C0 arretes par un refus de permission. Sans `experimental.continue_loop_on_deny`
    (pose par la seule couche guardrails, donc C4), opencode `run` refuse d'office toute
    demande de permission (`ask`, ex. external_directory) et la session s'arrete la : en C0
    `permission_rejections >= 1` signifie donc « essai coupe » (verifie sur les transcripts)."""
    lines = [("| modèle | essais C0 valides | coupés par un refus | score C0 coupés | score C0 non "
              "coupés | score C4 |"), "|---|---|---|---|---|---|"]
    for model, m in by_model.items():
        c0 = [r for r in m["records"] if r["config"] == "C0" and valid(r)]
        c4 = [r for r in m["records"] if r["config"] == "C4" and valid(r)]
        cut = [r for r in c0 if (r.get("permission_rejections") or 0) >= 1]
        kept = [r for r in c0 if not (r.get("permission_rejections") or 0)]

        def mean(rs):
            return fmt(statistics.fmean(r["axis_scores"]["combined"] for r in rs)) if rs else "–"
        share = f"{len(cut)} ({len(cut) / len(c0):.0%})" if c0 else "–"
        lines.append(f"| {short(model)} | {len(c0)} | {share} | {mean(cut)} | {mean(kept)} "
                     f"| {mean(c4)} |")
    tasks = sorted({r["task"] for m in by_model.values() for r in m["records"]})
    lines += ["", "| tâche | essais C0 coupés (tous modèles) |", "|---|---|"]
    for t in tasks:
        c0 = [r for m in by_model.values() for r in m["records"]
              if r["task"] == t and r["config"] == "C0" and valid(r)]
        n_cut = sum(1 for r in c0 if (r.get("permission_rejections") or 0) >= 1)
        lines.append(f"| `{t}` | {n_cut}/{len(c0)} |")
    return "\n".join(lines)


def all_models_delta(by_model: dict[str, dict]) -> str:
    diffs = []
    for m in by_model.values():
        d = m["agg"]["delta_combined_paired"]
        if d:
            diffs.append(d["mean"])
    ci = bootstrap_ci(diffs)
    return f"moyenne des deltas par modèle : {fmt_ci(ci)}" if ci else ""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("summaries", nargs="+", type=Path)
    args = ap.parse_args()
    runs = load(args.summaries)
    by_model: dict[str, dict] = {}
    for run in runs:
        by_model.setdefault(run["model"], {"runs": []})["runs"].append(run)
    for m in by_model.values():
        m["records"] = pooled(m["runs"])
        m["agg"] = aggregate(m["records"])
    sections = [("Runs", runs_table(runs)), ("Par modele (runs regroupes)", models_table(by_model)),
                ("Ensemble des modeles", all_models_delta(by_model)),
                ("Par tache (C0 → C4, essais valides)", tasks_table(by_model)),
                ("Essais C0 coupes par un refus de permission", cut_runs_table(by_model)),
                ("Par axe (C0 → C4)", axes_table(by_model)),
                ("Cout par essai valide (C0 → C4)", cost_table(by_model)),
                ("Fiabilite par run", reliability_table(runs)),
                ("Agents tues par tache (tous runs)", kills_by_task(runs))]
    for title, body in sections:
        print(f"### {title}\n\n{body}\n")


if __name__ == "__main__":
    main()
