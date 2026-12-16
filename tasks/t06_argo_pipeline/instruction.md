Ce repertoire contient une analyse en trois scripts (`pipeline/prepare.py`,
`pipeline/train.py`, `pipeline/log_mlflow.py`, sur `donnees_insee.csv`). Ecris un pipeline
Argo Workflows qui l'automatise sur le cluster de la plateforme : une etape de preparation
des donnees, une etape d'entrainement, une etape de log dans MLflow, dans cet ordre. Le
pipeline doit pouvoir tourner directement sur la plateforme (image de la plateforme,
identifiants S3/MLflow injectes par l'environnement, pas de script local ni de
docker-compose).
