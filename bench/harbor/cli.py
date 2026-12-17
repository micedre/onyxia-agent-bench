"""Sous-commandes du banc sur Harbor : `bench job` (genere la config du job) et `bench ingest`
(job Harbor -> summary.json + report.md, et MLflow en option). Enregistrees par bench/cli.py ;
imports de Harbor a l'interieur des commandes (le reste du CLI n'en depend pas)."""
from __future__ import annotations

import argparse
import datetime as dt
import os
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent


def cmd_job(args) -> None:
    import yaml

    from bench.harbor.jobgen import build_jobs, command, secret_keys, select_tasks
    from bench.layers import load_ladder
    from bench.registry import discover_tasks

    tasks_dir = Path(args.tasks_dir).resolve()
    all_tasks = discover_tasks(tasks_dir)
    try:
        tasks = select_tasks(all_tasks, args.tasks, args.suite)
    except ValueError as e:
        raise SystemExit(str(e)) from e
    _, ladder = load_ladder(REPO / "configs")
    configs = [c.strip() for c in args.configs.split(",") if c.strip()]
    if unknown := [c for c in configs if c not in ladder]:
        raise SystemExit(f"barreaux inconnus : {', '.join(unknown)} ({', '.join(ladder)})")
    if args.agent == "claude" and not args.model:
        raise SystemExit("--model est requis avec --agent claude (ex. claude-opus-5-5)")
    model = args.model or "onyxia/qwen4-35b-moe"
    name = args.name or dt.datetime.now(dt.UTC).strftime(f"{args.agent}-%Y%m%d-%H%M%S")
    kwargs: dict = {}
    if args.sandbox == "k8s":
        kwargs = {"cpu_request": args.cpu_request, "mem_request": args.mem_request,
                  "cpu_limit": args.cpu_limit, "mem_limit": args.mem_limit}
        if args.namespace:
            kwargs["namespace"] = args.namespace
        if args.trial_image:
            kwargs["image"] = args.trial_image
    jobs = build_jobs(name=name, agent=args.agent, model=model, configs=configs, tasks=tasks,
                      tasks_dir=tasks_dir, seeds=args.seeds, workers=args.workers,
                      sandbox=args.sandbox, jobs_dir=Path(args.jobs_dir).resolve(),
                      sandbox_kwargs=kwargs)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for cfg in jobs:
        path = out_dir / f"{cfg['job_name']}.yaml"
        path.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True),
                        encoding="utf-8")
        ids = cfg["datasets"][0]["task_names"]
        print(f"{path} : {len(ids)} tache(s) x {len(configs)} barreau(x) x {args.seeds} "
              f"seed(s), modele {cfg['agents'][0]['model_name']}")
        print(f"  {command(path, ingest_dir=Path(args.ingest_dir) if args.ingest_dir else None)}")
    missing = sorted({k for cfg in jobs
                      for k in secret_keys(args.agent, cfg["agents"][0]["model_name"])
                      if not os.environ.get(k)})
    if missing:
        print(f"[attention] a exporter avant `harbor run` : {', '.join(missing)}")


def cmd_ingest(args) -> None:
    from bench.harbor.ingest import ingest

    job_dir = Path(args.job_dir)
    out = Path(args.out) if args.out else REPO / "runs" / job_dir.name
    summary = ingest(job_dir, Path(args.tasks_dir), out, low=args.low, high=args.high)
    print(f"{summary['n_valid']}/{summary['n_cells']} essais valides -> {out}")
    for w in summary.get("ingest_warnings", []):
        print(f"[attention] {w}")
    if args.mlflow:
        from bench.harbor.mlflow_log import log_job
        run_id = log_job(summary, out, job_dir, experiment=args.experiment)
        print(f"[mlflow] run parent {run_id}")


def add_parsers(sub: argparse._SubParsersAction) -> None:
    pj = sub.add_parser("job", help="generer la config d'un job Harbor (une campagne)")
    pj.add_argument("--agent", choices=["opencode", "claude"], default="opencode")
    pj.add_argument("--model", default=None,
                    help="defaut onyxia/qwen4-35b-moe (opencode) ; requis pour claude")
    pj.add_argument("--configs", default="C0,C4", help="barreaux, ex. C0,C4")
    pj.add_argument("--suite", default="context",
                    choices=["context", "model", "candidate", "all"])
    pj.add_argument("--tasks", default=None, help="liste explicite (prime sur --suite) ou all")
    pj.add_argument("--seeds", type=int, default=3)
    pj.add_argument("--workers", type=int, default=4, help="essais simultanes")
    pj.add_argument("--sandbox", choices=["k8s", "local"], default="k8s")
    pj.add_argument("--namespace", default=None)
    pj.add_argument("--cpu-request", default="500m")
    pj.add_argument("--mem-request", default="2Gi")
    pj.add_argument("--cpu-limit", default="2")
    pj.add_argument("--mem-limit", default="8Gi")
    pj.add_argument("--trial-image", default=None,
                    help="image des pods d'essai (k8s) ; defaut : celle de chaque task.toml")
    pj.add_argument("--name", default=None, help="nom du job (et run_id k8s) ; unique")
    pj.add_argument("--tasks-dir", default=str(REPO / "tasks"))
    pj.add_argument("--jobs-dir", default=str(REPO / "jobs"))
    pj.add_argument("--out", default=str(REPO / "job-configs"))
    pj.add_argument("--ingest-dir", default=str(REPO / "runs"),
                    help="ingestion en fin de job vers <dossier>/<job> ('' : non)")
    pj.set_defaults(func=cmd_job)

    pi = sub.add_parser("ingest", help="job Harbor -> summary.json + report.md (+ MLflow)")
    pi.add_argument("job_dir", help="ex. jobs/opencode-20261216-101500")
    pi.add_argument("--out", default=None, help="defaut : runs/<job>")
    pi.add_argument("--tasks-dir", default=str(REPO / "tasks"))
    pi.add_argument("--low", default="C0")
    pi.add_argument("--high", default="C4")
    pi.add_argument("--mlflow", action="store_true", help="journaliser dans MLflow")
    pi.add_argument("--experiment", default="opencode-onyxia-bench")
    pi.set_defaults(func=cmd_ingest)
