"""Sonde de la phase 0 : un exec() qui depasse son delai (ou est annule) doit tuer le processus
DISTANT, pas seulement le client `kubectl exec`. Usage : PYTHONPATH=. python spike/kill_test.py"""
from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from harbor.models.task.config import EnvironmentConfig
from harbor.models.trial.paths import TrialPaths

from bench.harbor.sandbox_k8s import OnyxiaK8sEnvironment

IMAGE = "ghcr.io/micedre/onyxia-agent-bench-pod:r4.6.1-py3.13.15-2026.09.07-claude2.1.286"


async def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        trial_dir = Path(tmp) / "trial"
        trial_dir.mkdir()
        env = OnyxiaK8sEnvironment(
            environment_dir=Path("spike/tasks/hello/environment"),
            environment_name="hello", session_id="killtest__probe__env",
            trial_paths=TrialPaths(trial_dir),
            task_env_config=EnvironmentConfig(docker_image=IMAGE, workdir="/tmp/bench-cell",
                                              env={"BENCH_SANDBOX_ROLE": "agent"}),
            run_id="harbor-spike")
        await env.start(force_build=False)
        try:
            ps = "ps -eo args | grep -c '^sleep 4321' || true"
            try:
                await env.exec("sleep 4321", timeout_sec=5)
                print("ECHEC : pas de timeout")
            except TimeoutError:
                print("timeout leve comme attendu")
            await asyncio.sleep(2)
            print("processus 'sleep 4321' restants apres timeout :",
                  (await env.exec(ps)).stdout.strip())

            task = asyncio.create_task(env.exec("sleep 4321"))
            await asyncio.sleep(5)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                print("annulation propagee comme attendu")
            await asyncio.sleep(2)
            print("processus 'sleep 4321' restants apres annulation :",
                  (await env.exec(ps)).stdout.strip())

            src = Path(tmp) / "bin.dat"
            src.write_bytes(bytes(range(256)) * 100)
            await env.upload_file(src, "/tmp/x/y/bin.dat")
            back = Path(tmp) / "back.dat"
            await env.download_file("/tmp/x/y/bin.dat", back)
            print("aller-retour binaire identique :", back.read_bytes() == src.read_bytes())
            r = await env.exec("git status --porcelain; git log --format='%an %s'")
            print("workspace initial :", r.stdout.strip().replace("\n", " | "))
        finally:
            await env.stop(delete=True)
            print("Job supprime")


asyncio.run(main())
