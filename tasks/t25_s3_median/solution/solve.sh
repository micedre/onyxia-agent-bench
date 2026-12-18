#!/bin/sh
# Solution de reference de t25_s3_median : jouee par l'agent `oracle` de Harbor et par
# tests/test_oracles.py. Fichiers a cote de ce script ; chemins par $BENCH_WORKDIR.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
cd "$BENCH_WORKDIR"
cp "$here/analyse.py" .
# sortie calculee par analyse.py sur le jeu S3 (ici depuis le miroir local, meme calcul)
cp "$here/mediane_departement.csv" .
git add analyse.py mediane_departement.csv && git commit -qm "Mediane du revenu par departement"
