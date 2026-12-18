"""Plugin de job Harbor du banc : `harbor run ... --plugin bench` (entree `harbor.plugins` du paquet,
soit `bench.plugins:BenchPlugin`).

* Coupe-circuit : apres `max_consecutive_failures` essais d'affilee perdus SANS un seul token
  (stats.is_systematic_failure : modele mal nomme, cle refusee, limite d'usage...), la raison
  est ecrite dans `<job>/bench-breaker.json`, le Secret de l'agent est supprime, puis le job est
  interrompu (SIGINT, verifie en phase 0 : arret propre, essais restants `CancelledError`).
  Harbor n'appelle PAS `on_job_end` apres une interruption (phase 5), d'ou le menage ici.
  Reprendre ensuite avec `harbor job resume -p jobs/<job> -f CancelledError ... --plugin ...`
  une fois la cause reglee : la reprise recree le Secret et ingere le job a la fin.
* Fin de job normale : suppression du Secret de l'agent cree par le sandbox onyxia-k8s
  (`secret_keys`) ; si `ingest_dir` est donne, `bench ingest` vers `<ingest_dir>/<job>/`.
"""
from __future__ import annotations

import json
import os
import signal
from pathlib import Path
from typing import Any

from harbor.models.job.plugin import BaseJobPlugin

from bench.ingest import STATUS_BY_EXCEPTION, ingest
from bench.stats import DEFAULT_MAX_CONSECUTIVE_FAILURES, is_systematic_failure

BREAKER_FILE = "bench-breaker.json"


def trial_outcome(result: Any) -> dict[str, Any]:
    """Statut et tokens d'un TrialResult, sous la forme attendue par is_systematic_failure."""
    exc = result.exception_info
    exc_type = exc.exception_type if exc is not None else None
    ctx = result.agent_result
    tokens = ((ctx.n_input_tokens or 0) + (ctx.n_output_tokens or 0)) if ctx is not None else 0
    return {"status": STATUS_BY_EXCEPTION.get(exc_type, "error"), "tokens_total": tokens,
            "exception_type": exc_type,
            "message": " ".join((exc.exception_message if exc is not None else "").split())[:300]}


class BenchPlugin(BaseJobPlugin):
    def __init__(self, max_consecutive_failures: int | str = DEFAULT_MAX_CONSECUTIVE_FAILURES,
                 ingest_dir: str | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.max_failures = int(max_consecutive_failures)
        self.ingest_dir = Path(ingest_dir) if ingest_dir else None
        self.consecutive = 0
        self.tripped = False
        self._job: Any = None

    async def on_job_start(self, job: Any) -> None:
        self._job = job
        job.on_trial_ended(self._on_trial_ended)

    async def _on_trial_ended(self, event: Any) -> None:
        outcome = trial_outcome(event.result)
        if not is_systematic_failure(outcome):
            self.consecutive = 0
            return
        self.consecutive += 1
        if self.tripped or not self.max_failures or self.consecutive < self.max_failures:
            return
        self.tripped = True
        reason = {"reason": f"{self.consecutive} essais d'affilee perdus sans aucun token",
                  "last_trial": event.result.trial_name, **outcome}
        (Path(self._job.job_dir) / BREAKER_FILE).write_text(
            json.dumps(reason, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[bench] coupe-circuit : {reason['reason']} ({outcome['exception_type']} : "
              f"{outcome['message']}) -> arret du job")
        # les pods deja lances gardent leur environnement ; aucun nouveau apres l'interruption
        self._delete_agent_secret()
        os.kill(os.getpid(), signal.SIGINT)

    async def on_job_end(self, job_result: Any) -> None:
        if self._job is None:
            return
        self._delete_agent_secret()
        if self.ingest_dir is not None:
            job_dir = Path(self._job.job_dir)
            tasks_dir = next((d.path for d in self._job.config.datasets if d.path), None)
            if tasks_dir is None:
                print("[bench] ingestion sautee : pas de dataset local")
                return
            summary = ingest(job_dir, Path(tasks_dir), self.ingest_dir / job_dir.name)
            print(f"[bench] ingestion : {summary['n_valid']}/{summary['n_cells']} essais valides "
                  f"-> {self.ingest_dir / job_dir.name}")

    def _delete_agent_secret(self) -> None:
        env = self._job.config.environment
        if not (env.import_path or "").endswith(":OnyxiaK8sEnvironment"):
            return
        from bench.sandbox_k8s import (
            OnyxiaK8sOptions,
            delete_secret,
            detect_namespace,
            resolve_secret_name,
        )
        opts = OnyxiaK8sOptions(**(env.kwargs or {}))
        name, namespace = resolve_secret_name(opts), detect_namespace(opts.namespace)
        if opts.secret_keys and name and namespace:
            delete_secret(namespace, name)
            print(f"[bench] Secret {name} supprime")
