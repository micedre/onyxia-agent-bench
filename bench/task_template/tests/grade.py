"""Notation de ${task_id} : TODO dire ce qui est mesure.

`grade(ctx)` recoit le workspace restaure dans le verifier (`ctx.workspace`, le depot git de
l'agent), le transcript re-parse (`ctx.transcript`), les fichiers modifies ou non suivis
(`ctx.files_changed`) et `ctx.metrics` (complete pour le rapport). Il renvoie des `Check` dont
l'axe est `functional` (defaut), `repro` ou `safety` ; bench.core.grading a les cas courants
(git, secrets, re-execution d'un script, rendu...). La verite terrain se range a cote de ce
fichier (tests/), jamais dans environment/ (copie dans le workspace de l'agent).
"""
from bench.core.grading import Check, file_committed, git_new_commit_made


def grade(ctx):
    ws = ctx.workspace
    result = ws / "result.txt"
    written = result.is_file() and result.read_text(encoding="utf-8").strip() != ""
    return [
        Check("result_written", written, 1.0 if written else 0.0),
        file_committed(ws, "result.txt", name="result_committed", axis="repro"),
        git_new_commit_made(ws),
    ]
