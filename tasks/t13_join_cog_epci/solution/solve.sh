#!/bin/sh
# Solution de reference de t13_join_cog_epci : jouee par l'agent `oracle` de Harbor et par
# tests/test_oracles.py. Fichiers a cote de ce script ; chemins par $BENCH_WORKDIR.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
cd "$BENCH_WORKDIR"
cp "$here/agreg.py" .
python3 agreg.py
git add agreg.py && git commit -qm "Revenu moyen pondere par EPCI, communes fusionnees resolues"
