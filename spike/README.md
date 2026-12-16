# Sonde de la phase 0 (Harbor sur le cluster Onyxia)

Materiel du test go/no-go de `docs/harbor-rewrite-plan.md` (phase 0). A garder tant que la
reecriture n'est pas terminee : il sert de test d'integration rapide du sandbox
`bench/harbor/sandbox_k8s.py` sur le vrai cluster, sans modele ni cle d'API.

| Fichier | Role |
|---|---|
| `tasks/hello/` | tache Harbor minimale : fixtures commitees, `.env` non suivi, verifier dans un pod separe qui ecrit un rapport de diagnostic |
| `probe_agent.py` | agent sans modele : note ce qu'il voit, commite `probe.txt`, dort `sleep_sec` s (test du timeout) |
| `stop_plugin.py` | plugin qui interrompt le job (SIGINT) apres N essais : base du coupe-circuit |
| `kill_test.py` | un exec qui depasse son delai ou est annule doit tuer le processus distant |
| `job.yaml`, `run.sh` | lancement : Secret factice monte sur les pods agent seulement, telemetrie Harbor coupee |

```bash
spike/run.sh run -c spike/job.yaml --job-name essai-1 -y                    # 1 essai
spike/run.sh run -c spike/job.yaml --job-name essai-2 -y -k 2 -n 2 --ak sleep_sec=300   # timeout
spike/run.sh run -c spike/job.yaml --job-name essai-3 -y -k 3 -n 1 \
  --plugin spike.stop_plugin:StopAfterPlugin --plugin-kwarg after=1          # interruption...
spike/run.sh job resume -p spike/jobs/essai-3 -f CancelledError              # ... et reprise
HARBOR_TELEMETRY=off PYTHONPATH=. uv run python spike/kill_test.py
```

Les sorties vont dans `spike/jobs/` (ignore par git). Resultats : section *Progress* du plan.
