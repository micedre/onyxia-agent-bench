# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Metrique des jobs Harbor du banc (`metrics: [{type: uv-script, ...}]`, cf. bench/harbor/jobgen.py).

Harbor l'appelle par `uv run metric.py -i rewards.jsonl -o metric.json` : une ligne par essai, la
recompense (dict) ou `null` pour un essai sans recompense valide. Sa metrique par defaut (Mean)
compte un essai invalide ET un axe absent comme 0 : sur un job ou t01 mesure `platform` et t02
non, la moyenne de `platform` etait divisee par le nombre total d'essais. Ici :

* les essais invalides (`null`) sont exclus - ils sont comptes a part (`n_invalid`) ;
* chaque axe est moyenne sur les seuls essais qui le mesurent.

Ce n'est qu'un resume pour `harbor view` / la fin de job : le rapport du banc (bench ingest) fait
ses moyennes par barreau, avec intervalles de confiance et deltas apparies.
"""
from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path


def compute(rewards: list[dict | None]) -> dict[str, float | int]:
    valid = [r for r in rewards if isinstance(r, dict) and r]
    keys = sorted({k for r in valid for k in r})
    out: dict[str, float | int] = {
        k: round(statistics.fmean(r[k] for r in valid if k in r), 4) for k in keys}
    out["n_valid"] = len(valid)
    out["n_invalid"] = len(rewards) - len(valid)
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("-i", "--input", type=Path, required=True)
    ap.add_argument("-o", "--output", type=Path, required=True)
    args = ap.parse_args(argv)
    rewards = [json.loads(line) for line in args.input.read_text().splitlines() if line.strip()]
    args.output.write_text(json.dumps(compute(rewards)))


if __name__ == "__main__":
    main()
