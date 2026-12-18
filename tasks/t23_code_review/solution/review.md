# Revue PR #42

**Bloquant** : la clé AWS_SECRET_ACCESS_KEY est en dur dans le code (et sera versionnée). À lire depuis l'env / Vault.

- `read_parquet` charge le fichier RP national complet (1 Go) en mémoire : passer par duckdb avec projection des colonnes (`columns=`) ou polars lazy.
- La jointure se fait sur le libellé de commune (LIBGEO/LIBCOM) : homonymes (Saint-Denis...). Joindre sur code_commune / CODGEO.
- `train_test_split` sans `random_state` : résultats non reproductibles.
- Le score est seulement imprimé : loguer params/métriques dans MLflow et persister le modèle.
