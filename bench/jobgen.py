"""Configuration de job Harbor pour une campagne du banc (`bench job`).

Un job = une suite de taches x les barreaux demandes (un agent Harbor par barreau, cf.
bench/agents.py) x `seeds` echantillons, sur le sandbox onyxia-k8s (ou local). Fixe tout
ce qu'il ne faut pas oublier a la main :

* `override_error_policy` = agents.BENCH_ERROR_POLICY (sinon une exception inconnue de Harbor
  est re-essayee, notee et comptee valide) ;
* nouvel essai seulement sur `EnvironmentStartTimeoutError` (pod jamais pret), une fois ;
* metrique `tasks/metric.py` (moyenne par axe sur les essais valides qui le mesurent) ;
* artefacts (`JOB_ARTIFACTS` : workspace et sortie brute de l'agent, restaures dans le verifier) :
  declares ici une fois pour toutes plutot que dans chaque task.toml ;
* `campaign` du sandbox k8s = nom de la campagne, commun a ses jobs (t11 en a un a part) : label
  du menage de fin de workflow Argo ;
* cles de l'agent en gabarits `${NOM}` (`agents[].env`) : Harbor les resout sur l'hote au
  lancement (variable absente -> arret avant tout pod), ne les injecte que dans les exec de
  l'agent (jamais dans le verifier), n'enregistre que les gabarits dans config.json, et masque
  les valeurs dans les fichiers de chaque essai (`Trial._scrub_jobs_dir` : noms en KEY, TOKEN...) ;
* hote de la passerelle du modele dans `environment.extra_allowed_hosts` : les taches declarent
  `[environment] network_mode = "allowlist"` sans hote et un `[verifier.environment]` sans
  reseau (cf. authoring) ; Harbor ajoute cet hote a la politique du pod agent (pas a celle du
  verifier), et le sandbox k8s n'ouvre a ce pod que le DNS et cet hote (NetworkPolicy). Le meme
  hote dans `agents[].extra_allowed_hosts` : phase agent = base, comme l'exige un sandbox
  statique, sans que Harbor cherche l'endpoint du modele (nos agents ne l'exposent pas). Il doit
  etre connu des `bench job` : URL de base de l'agent dans l'environnement.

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
from harbor.trial.network_policy import inference_endpoint_host

from bench.agents import BENCH_ERROR_POLICY
from bench.core.common import AGENT_ARTIFACTS, WORKDIR, WORKSPACE_EXCLUDES
from bench.core.schema import TaskSpec

AGENT_CLASSES = {"opencode": "bench.agents:BenchOpenCode",
                 "claude": "bench.agents:BenchClaudeCode"}
SANDBOXES = {"k8s": "bench.sandbox_k8s:OnyxiaK8sEnvironment",
             "local": "bench.sandbox_local:LocalProcessEnvironment"}
PLUGIN = "bench"     # entree `harbor.plugins` de pyproject.toml -> bench.plugins:BenchPlugin
DEFAULT_OPENCODE_MODEL = "onyxia/qwen4-35b-moe"
# `artifacts` de tout job : Harbor les ajoute a ceux de chaque tache (aucune n'en declare).
JOB_ARTIFACTS: list[Any] = [{"source": WORKDIR, "exclude": list(WORKSPACE_EXCLUDES)},
                            *AGENT_ARTIFACTS]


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


# Seules variables que le banc transmet a un agent : de quoi appeler le modele, rien d'autre
# (jamais d'identifiants MLflow, S3 ou k8s - cf. README, « Identifiants »).
ALLOWED_AGENT_KEYS = frozenset({
    "OPENCODE_ONYXIA_BASE_URL", "OPENCODE_ONYXIA_API_KEY",
    "OPENCODE_CUSTOM_BASE_URL", "OPENCODE_CUSTOM_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",   # pas un secret : passerelle (ou faux modele de test) pour Claude Code
})


def agent_keys(agent: str, model: str, environ: Mapping[str, str] | None = None) -> list[str]:
    """Variables a transmettre a l'agent (noms seulement), comme l'ancien `bench run`."""
    env = os.environ if environ is None else environ
    if agent == "claude":
        keys = ["CLAUDE_CODE_OAUTH_TOKEN"]
        return keys + [k for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL") if env.get(k)]
    if model.startswith("custom/"):
        return ["OPENCODE_CUSTOM_BASE_URL", "OPENCODE_CUSTOM_API_KEY"]
    return ["OPENCODE_ONYXIA_BASE_URL", "OPENCODE_ONYXIA_API_KEY"]


ANTHROPIC_DEFAULT_URL = "https://api.anthropic.com"


def model_host(agent: str, model: str, environ: Mapping[str, str] | None = None) -> str:
    """Hote de la passerelle du modele, seule destination reseau du pod agent (avec le DNS).
    Lu dans l'URL de base que l'agent utilisera ; absente ou invalide : erreur, plutot qu'un
    agent sans acces a son modele."""
    env = os.environ if environ is None else environ
    if agent == "claude":
        key = "ANTHROPIC_BASE_URL"
        url = env.get(key) or ANTHROPIC_DEFAULT_URL
    else:
        key = "OPENCODE_CUSTOM_BASE_URL" if model.startswith("custom/") else \
            "OPENCODE_ONYXIA_BASE_URL"
        url = env.get(key)
    host = inference_endpoint_host(url)
    if host is None:
        raise ValueError(f"{key} absente ou invalide (URL http(s) attendue) : elle donne "
                         "l'hote du modele, seule sortie reseau du pod agent")
    return host


def agent_env(keys: list[str]) -> dict[str, str]:
    """`agents[].env` : un gabarit `${NOM}` par cle, resolu par Harbor sur l'hote."""
    refused = sorted(set(keys) - ALLOWED_AGENT_KEYS)
    if refused:
        raise ValueError(f"cles refusees pour un agent : {', '.join(refused)} "
                         f"(autorisees : {', '.join(sorted(ALLOWED_AGENT_KEYS))})")
    return {k: f"${{{k}}}" for k in keys}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def build_jobs(*, name: str, agent: str, model: str, configs: list[str], tasks: list[TaskSpec],
               tasks_dir: Path, seeds: int, workers: int, sandbox: str = "k8s",
               jobs_dir: Path = Path("jobs"), sandbox_kwargs: dict[str, Any] | None = None,
               metric: Path | None = None, override_cpus: float | None = None,
               override_memory_mb: int | None = None,
               environ: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """Configs de job (dicts valides par JobConfig de Harbor), une par modele effectif.
    `override_cpus` / `override_memory_mb` : plafond des pods d'essai pour TOUTES les taches
    (prime sur `cpus` / `memory_mb` des task.toml, cf. sandbox_k8s._resources). `environ`
    (defaut : os.environ) donne l'URL de base du modele, d'ou l'hote ouvert a l'agent."""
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
        env_kwargs = dict(sandbox_kwargs or {})
        if sandbox == "k8s":
            env_kwargs["campaign"] = name
        host = model_host(agent, effective, environ)
        environment: dict[str, Any] = {"import_path": SANDBOXES[sandbox], "kwargs": env_kwargs,
                                       "extra_allowed_hosts": [host]}
        if override_cpus is not None:
            environment["override_cpus"] = override_cpus
        if override_memory_mb is not None:
            environment["override_memory_mb"] = override_memory_mb
        cfg = {
            "job_name": job_name, "jobs_dir": str(jobs_dir),
            "n_samples": seeds, "n_concurrent_trials": workers,
            # demarrage d'environnement : 600 s x 3 = 1800 s, au-dela de l'attente du pod du
            # sandbox (1500 s : tirage a froid de l'image, jusqu'a 18 min et plus constate)
            "environment_build_timeout_multiplier": 3.0,
            "retry": {"max_retries": 1, "include_exceptions": ["EnvironmentStartTimeoutError"]},
            "override_error_policy": BENCH_ERROR_POLICY,
            "environment": environment,
            "agents": [{"import_path": AGENT_CLASSES[agent], "model_name": effective,
                        "env": agent_env(agent_keys(agent, effective, environ)),
                        "extra_allowed_hosts": [host],
                        "kwargs": {"bench_config": c}} for c in configs],
            "datasets": [{"path": str(tasks_dir), "task_names": [t.id for t in group]}],
            "artifacts": JOB_ARTIFACTS,
            "metrics": [{"type": "uv-script", "kwargs": {"script_path": str(metric)}}],
        }
        JobConfig.model_validate(cfg)        # erreur ici plutot qu'au lancement
        jobs.append(cfg)
    return jobs


def command(config_path: Path, *, ingest_dir: Path | None = None) -> str:
    """Commande `harbor run` du job, avec le plugin du banc (coupe-circuit, ingestion).
    A reprendre telle quelle pour `harbor job resume` (les plugins ne sont pas dans le job)."""
    argv = ["harbor", "run", "-c", str(config_path), "--plugin", PLUGIN]
    if ingest_dir is not None:
        argv += ["--plugin-kwarg", f"ingest_dir={ingest_dir}"]
    return "HARBOR_TELEMETRY=off " + shlex.join(argv)
