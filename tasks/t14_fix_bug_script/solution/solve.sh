#!/bin/sh
# Solution de reference de t14_fix_bug_script : jouee par l'agent `oracle` de Harbor et par
# tests/test_oracles.py. Fichiers a cote de ce script ; chemins par $BENCH_WORKDIR.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
cd "$BENCH_WORKDIR"
# correctif cible : codes departement lus en texte (2A/2B, zeros), mediane au lieu de moyenne
cp "$here/agregat.py" agregat.py
python3 agregat.py
git add agregat.py && git commit -qm "Corrige les codes departement et calcule la mediane"
