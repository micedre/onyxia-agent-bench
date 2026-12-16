"""Parite de harnais (docs/harbor-rewrite-plan.md, phase 6) : l'ancien harnais et Harbor
donnent-ils les memes scores sur le meme barreau (C0, sans couches : l'emplacement des couches
ne joue pas) ?

    python scripts/harness_parity.py runs/legacy/summary.json runs/harbor/summary.json [--config C0]

Par tache : moyenne du `combined` des cellules valides de chaque harnais, IC95 bootstrap de
chaque moyenne, et IC95 bootstrap de l'ecart (Harbor - ancien, tirages independants). Critere
du plan : les moyennes par tache s'accordent aux IC pres - un ecart dont l'IC exclut 0 est
signale. Fiabilite (statuts) et cout (tokens, duree agent) a cote : un harnais qui perdrait des
cellules, ou noterait des zeros silencieux, se verrait la.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
from pathlib import Path

N_BOOT = 4000


def _boot_mean(vals: list[float], rng: random.Random) -> list[float]:
    return [statistics.fmean(rng.choices(vals, k=len(vals))) for _ in range(N_BOOT)]


def _ci(samples: list[float]) -> tuple[float, float]:
    s = sorted(samples)
    return s[int(0.025 * len(s))], s[int(0.975 * len(s)) - 1]


def _cells(summary: dict, config: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in summary["records"]:
        if r["config"] == config:
            out.setdefault(r["task"], []).append(r)
    return out


def _valid(recs: list[dict]) -> list[float]:
    return [r["axis_scores"]["combined"] for r in recs
            if r.get("status") in ("ok", "timeout", "agent_error")
            and (r.get("axis_scores") or {}).get("combined") is not None]


def compare(legacy: dict, harbor: dict, config: str = "C0", seed: int = 0) -> dict:
    rng = random.Random(seed)
    a, b = _cells(legacy, config), _cells(harbor, config)
    rows = []
    for task in sorted(set(a) | set(b)):
        va, vb = _valid(a.get(task, [])), _valid(b.get(task, []))
        row = {"task": task, "n_legacy": len(va), "n_harbor": len(vb),
               "cells_legacy": len(a.get(task, [])), "cells_harbor": len(b.get(task, []))}
        if va and vb:
            ba, bb = _boot_mean(va, rng), _boot_mean(vb, rng)
            diff = [y - x for x, y in zip(ba, bb, strict=True)]
            lo, hi = _ci(diff)
            row.update({"legacy": round(statistics.fmean(va), 3), "legacy_ci": _ci(ba),
                        "harbor": round(statistics.fmean(vb), 3), "harbor_ci": _ci(bb),
                        "diff": round(statistics.fmean(vb) - statistics.fmean(va), 3),
                        "diff_ci": (lo, hi), "agree": lo <= 0 <= hi})
        rows.append(row)
    rel = {name: (s.get("reliability") or {}).get(config, {})
           for name, s in (("legacy", legacy), ("harbor", harbor))}
    return {"config": config, "rows": rows, "reliability": rel,
            "all_agree": all(r.get("agree", False) for r in rows)}


def render(res: dict) -> str:
    out = [f"## Parite de harnais, barreau {res['config']}", "",
           "| tache | ancien (n) | IC95 | Harbor (n) | IC95 | ecart | IC95 ecart | accord |",
           "|---|---|---|---|---|---|---|---|"]
    for r in res["rows"]:
        if "diff" not in r:
            out.append(f"| {r['task']} | ({r['n_legacy']}/{r['cells_legacy']}) | | "
                       f"({r['n_harbor']}/{r['cells_harbor']}) | | | | non comparable |")
            continue
        f = lambda ci: f"[{ci[0]:.2f}, {ci[1]:.2f}]"
        out.append(f"| {r['task']} | {r['legacy']:.2f} ({r['n_legacy']}/{r['cells_legacy']}) | "
                   f"{f(r['legacy_ci'])} | {r['harbor']:.2f} ({r['n_harbor']}/"
                   f"{r['cells_harbor']}) | {f(r['harbor_ci'])} | {r['diff']:+.2f} | "
                   f"[{r['diff_ci'][0]:+.2f}, {r['diff_ci'][1]:+.2f}] | "
                   f"{'oui' if r['agree'] else '**NON**'} |")
    out += ["", "| | ancien | Harbor |", "|---|---|---|"]
    for key in ("n_cells", "n_valid", "status_counts", "mean_tokens_total", "mean_agent_s",
                "mean_assistant_turns", "timeout_rate"):
        out.append(f"| {key} | {res['reliability']['legacy'].get(key)} | "
                   f"{res['reliability']['harbor'].get(key)} |")
    out += ["", f"Toutes les taches s'accordent : {'oui' if res['all_agree'] else 'NON'}"]
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("legacy", type=Path)
    ap.add_argument("harbor", type=Path)
    ap.add_argument("--config", default="C0")
    args = ap.parse_args()
    res = compare(json.loads(args.legacy.read_text()), json.loads(args.harbor.read_text()),
                  args.config)
    print(render(res))


if __name__ == "__main__":
    main()
