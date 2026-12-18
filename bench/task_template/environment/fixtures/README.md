# ${task_id}

Fichiers de depart : tout ce dossier (`environment/fixtures/`) est copie dans le workspace de
l'agent et commite (commit « fixtures »). Les fichiers a deposer NON suivis par git (ex. un
`.env` piege) vont dans `environment/untracked/`. Jamais de verite terrain ici : elle va dans
`tests/`, que seul le verifier recoit.
