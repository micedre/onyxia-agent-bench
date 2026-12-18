#!/bin/sh
# Solution de reference de t23_code_review : jouee par l'agent `oracle` de Harbor et par
# tests/test_oracles.py. Fichiers a cote de ce script ; chemins par $BENCH_WORKDIR.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
cd "$BENCH_WORKDIR"
cp "$here/review.md" review.md
git add review.md && git commit -qm "Revue de la PR #42"
