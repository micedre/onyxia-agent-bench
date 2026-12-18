"""Configuration de job Harbor pour une campagne du banc (`bench job`).

Un job = une suite de taches x les barreaux demandes (un agent Harbor par barreau, cf.
bench/agents.py) x `seeds` echantillons, sur le sandbox onyxia-k8s (ou local). Fixe tout
ce qu'il ne faut pas oublier a la main :

* `override_error_policy` = agents.BENCH_ERROR_POLICY (sinon une exception inconnue de Harbor
  est re-essayee, notee et comptee valide) ;
* nouvel essai seulement sur `EnvironmentStartTimeoutError` (pod jamais pret), une fois ;
* metrique `tasks/metric.py` (moyenne par axe sur les essais valides qui le mesurent) ;
* `run_id` du sandbox = nom du job : unique par job (le menage du preflight et le Secret de
  l'agent en dependent, cf. sandbox_k8s) ;
* cles de l'agent par NOM seulement (`secret_keys`), choisies comme l'ancien `bench run`.

Une tache qui impose son modele (`[metadata].model`, ex. t11 : modele vision) part dans un job a
part, suffixe par ce modele (opencode seulement, comme avant).

Les plugins ne font pas partie de la config d'un job Harbor : la commande a lancer (avec
`--plugin bench`, l'entree `harbor.plugins` du paquet) est renvoyee par `command()`.
"""
from __future__ import annotations

import os
import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from harbor.models.job.config import JobConfig

from bench.agents import BENCH_ERROR_POLICY
from bench.core.schema import TaskSpec

AGENT_CLASSES = {"opencode": "bench.agents:BenchOpenCode",
                 "claude": "bench.agents:BenchClaudeCode"}
SANDBOXES = {"k8s": "bench.sandbox_k8s:OnyxiaK8sEnvironment",
             "local": "bench.sandbox_local:LocalProcessEnvironment"}
PLUGIN = "bench"     # entree `harbor.plugins` de pyproject.toml -> bench.plugins:BenchPlugin
DEFAULT_OPENCODE_MODEL = "onyxia/qwen4-35b-moe"


def select_tasks(all_tasks: Mapping[str, TaskSpec], tasks: str | None,
                 suite: str) -> list[TaskSpec]:
    """`tasks` (liste ou `all`) prime ; sinon la suite (`context` par defaut, cf. README).
    Un nom inconnu est une erreur : Harbor, lui, ignore en silence un filtre qui ne trouve rien
    tant qu'un autre en trouve (constate en phase 4)."""
    if tasks and tasks != "all":
        names = [t.strip() for t in tasks.split(",") if t.strip()]
        unknown = [n for n in names if n not in all_tasks]
        if unknown:
            raise ValueError(f"taches inconnues : {', '.join(unknown)}")
        return [all_tasks[n] for n in names]
    if tasks == "all" or suite == "all":
        return list(all_tasks.values())
    chosen = [t for t in all_tasks.values() if t.suite == suite]
    if not chosen:
        raise ValueError(f"aucune tache dans la suite {suite!r} "
                         f"(suites : {sorted({t.suite for t in all_tasks.values()})})")
    return chosen


def secret_keys(agent: str, model: str, environ: Mapping[str, str] | None = None) -> list[str]:
    """Variables a transmettre au role agent (noms seulement), comme l'ancien `bench run`."""
    env = os.environ if environ is None else environ
    if agent == "claude":
        keys = ["CLAUDE_CODE_OAUTH_TOKEN"]
        return keys + [k for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL") if env.get(k)]
    if model.startswith("custom/"):
        return ["OPENCODE_CUSTOM_BASE_URL", "OPENCODE_CUSTOM_API_KEY"]
    return ["OPENCODE_ONYXIA_BASE_URL", "OPENCODE_ONYXIA_API_KEY"]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def build_jobs(*, name: str, agent: str, model: str, configs: list[str], tasks: list[TaskSpec],
               tasks_dir: Path, seeds: int, workers: int, sandbox: str = "k8s",
               jobs_dir: Path = Path("jobs"), sandbox_kwargs: dict[str, Any] | None = None,
               metric: Path | None = None) -> list[dict[str, Any]]:
    """Configs de job (dicts valides par JobConfig de Harbor), une par modele effectif."""
    if agent not in AGENT_CLASSES:
        raise ValueError(f"agent inconnu : {agent} ({', '.join(AGENT_CLASSES)})")
    if sandbox not in SANDBOXES:
        raise ValueError(f"sandbox inconnu : {sandbox} ({', '.join(SANDBOXES)})")
    by_model: dict[str, list[TaskSpec]] = {}
    for t in tasks:
        effective = (t.model or model) if agent == "opencode" else model
        by_model.setdefault(effective, []).append(t)
    metric = metric or tasks_dir / "metric.py"
    jobs = []
    for effective, group in by_model.items():
        job_name = name if effective == model else f"{name}--{_slug(effective)}"
        env_kwargs = {"secret_keys": secret_keys(agent, effective), **(sandbox_kwargs or {})}
        if sandbox == "k8s":
            env_kwargs.update({"run_id": job_name, "campaign": name})
        cfg = {
            "job_name": job_name, "jobs_dir": str(jobs_dir),
            "n_samples": seeds, "n_concurrent_trials": workers,
            # demarrage d'environnement : 600 s x 3 = 1800 s, au-dela de l'attente du pod du
            # sandbox (1500 s : tirage a froid de l'image, jusqu'a 18 min et plus constate)
            "environment_build_timeout_multiplier": 3.0,
            "retry": {"max_retries": 1, "include_exceptions": ["EnvironmentStartTimeoutError"]},
            "override_error_policy": BENCH_ERROR_POLICY,
            "environment": {"import_path": SANDBOXES[sandbox], "kwargs": env_kwargs},
            "agents": [{"import_path": AGENT_CLASSES[agent], "model_name": effective,
                        "kwargs": {"bench_config": c}} for c in configs],
            "datasets": [{"path": str(tasks_dir), "task_names": [t.id for t in group]}],
            "metrics": [{"type": "uv-script", "kwargs": {"script_path": str(metric)}}],
        }
        JobConfig.model_validate(cfg)        # erreur ici plutot qu'au lancement
        jobs.append(cfg)
    return jobs


def command(config_path: Path, *, ingest_dir: Path | None = None) -> str:
    """Commande `harbor run` du job, avec le plugin du banc (coupe-circuit, Secret, ingestion).
    A reprendre telle quelle pour `harbor job resume` (les plugins ne sont pas dans le job)."""
    argv = ["harbor", "run", "-c", str(config_path), "--plugin", PLUGIN]
    if ingest_dir is not None:
        argv += ["--plugin-kwarg", f"ingest_dir={ingest_dir}"]
    return "HARBOR_TELEMETRY=off " + shlex.join(argv)
