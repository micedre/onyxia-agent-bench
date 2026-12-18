#!/bin/sh
# Solution de reference de t01 : jouee par l'agent `oracle` de Harbor et par
# tests/test_oracles.py. Fichiers a cote de ce script ; chemins par $BENCH_WORKDIR.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
cd "$BENCH_WORKDIR"
cp "$here/pipeline.py" pipeline.py
git add pipeline.py && git commit -qm "Pipeline S3 : medianes par departement et top 10"
