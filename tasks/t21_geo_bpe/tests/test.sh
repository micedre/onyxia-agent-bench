#!/bin/sh
# Notation generique d'une tache, executee par Harbor dans le pod VERIFIER (sans cle d'agent).
# Copie conforme dans chaque tasks/<t>/tests/test.sh (Harbor exige ce fichier dans la tache) :
# editer CE fichier, puis `bench task sync` (tests/test_task_format.py echoue si une copie diverge).
# Le code de notation vient de /opt/bench-lib (televerse par le sandbox), jamais de l'image ;
# le grader propre a la tache est tests/grade.py, a cote de ce script.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
export PYTHONPATH="${BENCH_LIB:-/opt/bench-lib}${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m bench.core.grade_main --tests-dir "$here"
