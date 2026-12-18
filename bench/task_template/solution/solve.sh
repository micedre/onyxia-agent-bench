#!/bin/sh
# Solution de reference de ${task_id} : jouee par l'agent `oracle` de Harbor et par
# tests/test_oracles.py, notee comme un agent. Ranger les fichiers de la solution a cote de ce
# script ; le CONTENU des scripts n'est pas reecrit par le sandbox local : passer par
# $BENCH_WORKDIR et le dossier de ce script, jamais par un chemin en dur.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
cd "$BENCH_WORKDIR"
# Exemple : cp "$here/result.txt" . && git add result.txt && git commit -qm "solution"
echo "TODO : solution de reference ($here)" >&2
exit 1
