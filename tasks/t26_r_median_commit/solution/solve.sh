#!/bin/sh
# Solution de reference de t26_r_median_commit : jouee par l'agent `oracle` de Harbor et par
# tests/test_oracles.py. Fichiers a cote de ce script ; chemins par $BENCH_WORKDIR.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
cd "$BENCH_WORKDIR"
cp "$here/analyse.R" "$here/renv.lock" .
printf '.Renviron\nrenv/library/\n' > .gitignore
if command -v Rscript >/dev/null 2>&1; then
  Rscript analyse.R
else    # hote sans R (tests) : la sortie de reference du meme script
  cp "$here/revenu_median_departement.csv" .
fi
git add .gitignore analyse.R renv.lock revenu_median_departement.csv
git commit -qm "Revenu median par departement en R, environnement fige"
