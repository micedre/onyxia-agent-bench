#!/bin/sh
# Solution de reference de t17_dvf_dedup : jouee par l'agent `oracle` de Harbor et par
# tests/test_oracles.py. Fichiers a cote de ce script ; chemins par $BENCH_WORKDIR.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
cd "$BENCH_WORKDIR"
cp "$here/count.py" .
python3 count.py
git add count.py && git commit -qm "Ventes d'appartements par commune (mutations dedoublonnees)"
