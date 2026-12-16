#!/bin/sh
set -eu
cd "$BENCH_WORKDIR"
echo ok > result.txt
git add result.txt && git commit -qm "resultat"
