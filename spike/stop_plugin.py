"""Sonde de la phase 0 : un plugin de job peut-il interrompre proprement un job Harbor (base du
coupe-circuit) ? Il envoie SIGINT a son propre processus apres `after` essais termines ; les essais
non faits doivent ensuite etre relances par `harbor job resume`."""
from __future__ import annotations

import os
import signal
from typing import Any

from harbor.models.job.plugin import BaseJobPlugin


class StopAfterPlugin(BaseJobPlugin):
    def __init__(self, after: int | str = 1, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.after = int(after)
        self.ended = 0

    async def on_job_start(self, job) -> None:
        async def _on_trial_ended(event) -> None:
            self.ended += 1
            if self.ended == self.after:
                print(f"[stop-plugin] {self.ended} essai(s) termine(s) : SIGINT")
                os.kill(os.getpid(), signal.SIGINT)

        job.on_trial_ended(_on_trial_ended)

    async def on_job_end(self, job_result) -> None:
        print("[stop-plugin] on_job_end appele")
