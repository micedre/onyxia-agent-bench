#!/bin/sh
# Solution de reference de t21_geo_bpe : jouee par l'agent `oracle` de Harbor et par
# tests/test_oracles.py. Fichiers a cote de ce script ; chemins par $BENCH_WORKDIR.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
cd "$BENCH_WORKDIR"
cp "$here/pharma.py" .
python3 pharma.py
git add pharma.py && git commit -qm "Pharmacies a moins de 5 km (distance haversine)"
