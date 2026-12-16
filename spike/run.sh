#!/usr/bin/env bash
# Sonde de la phase 0 sur le cluster (docs/harbor-rewrite-plan.md).
#   spike/run.sh run -c spike/job.yaml --job-name <nom> -y [...]
#   spike/run.sh job resume -p spike/jobs/<nom> -f CancelledError -y
# Cree un Secret factice (jeton aleatoire, sans valeur) monte sur les pods AGENT seulement, lance
# Harbor sans telemetrie, puis supprime le Secret. Aucun nettoyage global : seuls les objets de
# ce script sont touches (un autre run du banc peut tourner dans le meme namespace).
set -euo pipefail
cd "$(dirname "$0")/.."
export HARBOR_TELEMETRY=off
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
secret=bench-harbor-spike

uv run python - "$secret" <<'PY'
import secrets, sys
from bench import k8s
from bench.harbor.sandbox_k8s import detect_namespace
ns = detect_namespace(None)
k8s.kubectl_apply(k8s.build_secret_manifest(
    name=sys.argv[1], namespace=ns, run_id="harbor-spike",
    string_data={"BENCH_SPIKE_TOKEN": secrets.token_hex(8)}))
print(f"[spike] Secret {sys.argv[1]} cree dans {ns}")
PY
trap 'kubectl delete secret "$secret" --ignore-not-found=true >/dev/null && echo "[spike] Secret supprime"' EXIT

uv run harbor "$@"
