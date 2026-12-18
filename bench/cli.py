"""Interface en ligne de commande du banc (sur Harbor).

    bench list                                    # taches et barreaux
    bench job --agent opencode --configs C0,C4    # config d'un job Harbor (une campagne)
    HARBOR_TELEMETRY=off harbor run -c job-configs/<job>.yaml --plugin bench   # cf. bench job
    bench ingest jobs/<job>                       # job Harbor -> runs/<job>/{summary.json,report.md}
    bench compare runs/a runs/b                   # runs (agent x modele) cote a cote
    bench preflight --agent claude --model claude-opus-5-5
    bench task new t29_ma_tache --suite candidate # squelette de tache (bench/task_template/)
    bench task sync [--check]                     # test.sh et image communs a toutes les taches

Imports de Harbor a l'interieur des commandes : `bench list` / `compare` n'en dependent pas.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONFIGS_DIR = REPO / "configs"
TASKS_DIR = REPO / "tasks"
SUITES = ["context", "model", "candidate", "all"]


def _load_dotenv(path: Path) -> None:
    """Charge un .env (KEY=VALUE) dans os.environ sans ecraser les variables deja definies."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'\"")
        if key and key not in os.environ:
            os.environ[key] = value


def cmd_list(args) -> None:
    from bench.core.registry import discover_tasks
    from bench.jobgen import select_tasks
    from bench.layers import load_ladder

    try:
        shown = select_tasks(discover_tasks(TASKS_DIR), None, args.suite)
    except ValueError as e:
        raise SystemExit(str(e)) from e
    base, configs = load_ladder(CONFIGS_DIR)
    print(f"Tasks (suite={args.suite}) :")
    for t in sorted(shown, key=lambda t: t.id):
        print(f"  - {t.id:22s} suite={t.suite:8s} tags={t.tags}")
    print(f"\nConfigs (base={base}) :")
    for c in configs.values():
        print(f"  - {c.id:3s} layers={c.layers}")


def cmd_job(args) -> None:
    import yaml

    from bench.core.registry import discover_tasks
    from bench.jobgen import build_jobs, command, select_tasks
    from bench.layers import load_ladder

    tasks_dir = Path(args.tasks_dir).resolve()
    try:
        tasks = select_tasks(discover_tasks(tasks_dir), args.tasks, args.suite)
    except ValueError as e:
        raise SystemExit(str(e)) from e
    _, ladder = load_ladder(CONFIGS_DIR)
    configs = [c.strip() for c in args.configs.split(",") if c.strip()]
    if unknown := [c for c in configs if c not in ladder]:
        raise SystemExit(f"barreaux inconnus : {', '.join(unknown)} ({', '.join(ladder)})")
    if args.agent == "claude" and not args.model:
        raise SystemExit("--model est requis avec --agent claude (ex. claude-opus-5-5)")
    model = args.model or "onyxia/qwen4-35b-moe"
    name = args.name or dt.datetime.now(dt.UTC).strftime(f"{args.agent}-%Y%m%d-%H%M%S")
    kwargs: dict = {}
    if args.sandbox == "k8s":
        kwargs = {"cpu_request": args.cpu_request, "mem_request": args.mem_request}
        if args.namespace:
            kwargs["namespace"] = args.namespace
        if args.trial_image:
            kwargs["image"] = args.trial_image
    jobs = build_jobs(name=name, agent=args.agent, model=model, configs=configs, tasks=tasks,
                      tasks_dir=tasks_dir, seeds=args.seeds, workers=args.workers,
                      sandbox=args.sandbox, jobs_dir=Path(args.jobs_dir).resolve(),
                      sandbox_kwargs=kwargs, override_cpus=args.override_cpus,
                      override_memory_mb=args.override_memory_mb)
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
    missing = sorted({k for cfg in jobs for k in cfg["agents"][0]["env"]
                      if not os.environ.get(k)})
    if missing:
        print(f"[attention] a exporter avant `harbor run` : {', '.join(missing)}")


def cmd_ingest(args) -> None:
    from bench.ingest import ingest

    job_dir = Path(args.job_dir)
    out = Path(args.out) if args.out else REPO / "runs" / job_dir.name
    summary = ingest(job_dir, Path(args.tasks_dir), out, low=args.low, high=args.high)
    print(f"{summary['n_valid']}/{summary['n_cells']} essais valides -> {out}")
    for w in summary.get("ingest_warnings", []):
        print(f"[attention] {w}")
    if args.mlflow:
        from bench.mlflow_log import log_job
        run_id = log_job(summary, out, job_dir, experiment=args.experiment)
        print(f"[mlflow] run parent {run_id}")


def cmd_compare(args) -> None:
    from bench.compare import load_run, render
    runs = [load_run(Path(d)) for d in args.run_dirs]
    md = render(runs, low=args.low, high=args.high)
    if args.out:
        Path(args.out).write_text(md, encoding="utf-8")
        print(f"comparaison -> {args.out}")
    else:
        print(md)


def _apply_custom_endpoint(args) -> str | None:
    """`--base-url URL` : endpoint OpenAI-compatible ad hoc, sans declaration prealable. Exporte
    OPENCODE_CUSTOM_BASE_URL / _API_KEY (la cle est lue dans la variable nommee par
    --api-key-env) et renvoie le modele normalise en `custom/<id>` (None si pas de --base-url)."""
    if not getattr(args, "base_url", None):
        if (args.model or "").startswith("custom/"):
            raise SystemExit("un modele custom/* exige --base-url")
        return None
    if args.agent != "opencode":
        raise SystemExit("--base-url ne s'applique qu'a --agent opencode")
    if not args.model:
        raise SystemExit("--model est requis avec --base-url (nom du modele sur cet endpoint)")
    key = os.environ.get(args.api_key_env)
    if not key:
        raise SystemExit(f"cle absente : la variable {args.api_key_env} n'est pas definie "
                         "(--api-key-env pour en nommer une autre)")
    os.environ["OPENCODE_CUSTOM_BASE_URL"] = args.base_url
    os.environ["OPENCODE_CUSTOM_API_KEY"] = key
    return args.model if args.model.startswith("custom/") else f"custom/{args.model}"


def cmd_preflight(args) -> None:
    from bench.preflight import run_preflight
    model = (_apply_custom_endpoint(args) or args.model
             or ("onyxia/qwen4-35b-moe" if args.agent == "opencode" else None))
    if not model:
        raise SystemExit("--model est requis avec --agent claude (ex. claude-opus-5-5)")
    res = run_preflight(args.agent, model)
    print(f"[preflight] {'OK' if res.ok else 'ECHEC'}{' (ignore)' if res.skipped else ''} : "
          f"{res.message}")
    raise SystemExit(0 if res.ok else 1)


def cmd_task_new(args) -> None:
    from bench.authoring import new
    try:
        dest = new(Path(args.tasks_dir), args.task_id, suite=args.suite)
    except (ValueError, FileExistsError) as e:
        raise SystemExit(str(e)) from e
    print(f"{dest} cree : consigne (instruction.md), fixtures (environment/), grader et verite "
          "terrain (tests/), solution de reference (solution/solve.sh).")


def cmd_task_sync(args) -> None:
    from bench.authoring import sync
    issues = sync(Path(args.tasks_dir), check=args.check)
    for line in issues:
        print(f"  {line}")
    if args.check and issues:
        raise SystemExit(f"{len(issues)} ecart(s) : lancer `bench task sync`")
    print(f"{len(issues)} {'ecart(s)' if args.check else 'correction(s)'}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bench", description="Benchmark opencode-onyxia sur Harbor")
    sub = p.add_subparsers(dest="cmd", required=True)

    pl = sub.add_parser("list", help="lister taches et barreaux")
    pl.add_argument("--suite", default="all", choices=SUITES)
    pl.set_defaults(func=cmd_list)

    pj = sub.add_parser("job", help="generer la config d'un job Harbor (une campagne)")
    pj.add_argument("--agent", choices=["opencode", "claude"], default="opencode")
    pj.add_argument("--model", default=None,
                    help="defaut onyxia/qwen4-35b-moe (opencode) ; requis pour claude")
    pj.add_argument("--configs", default="C0,C4", help="barreaux, ex. C0,C4")
    pj.add_argument("--suite", default="context", choices=SUITES,
                    help="jeu de taches (defaut : context). `context` = les taches dont "
                         "l'enonce tait la convention que les couches fournissent ; `model` = "
                         "competence du modele ; `candidate` = taches en pilotage ; `all`.")
    pj.add_argument("--tasks", default=None, help="liste explicite (prime sur --suite) ou all")
    pj.add_argument("--seeds", type=int, default=3)
    pj.add_argument("--workers", type=int, default=4, help="essais simultanes")
    pj.add_argument("--sandbox", choices=["k8s", "local"], default="k8s")
    pj.add_argument("--namespace", default=None)
    pj.add_argument("--override-cpus", type=float, default=None,
                    help="plafond CPU des pods d'essai, toutes taches (defaut : `cpus` de la "
                         "tache, sinon 2)")
    pj.add_argument("--override-memory-mb", type=int, default=None,
                    help="plafond memoire (Mi) des pods d'essai, toutes taches (defaut : "
                         "`memory_mb` de la tache, sinon 8Gi)")
    pj.add_argument("--cpu-request", default="500m", help="CPU demande (plancher, k8s)")
    pj.add_argument("--mem-request", default="2Gi", help="memoire demandee (plancher, k8s)")
    pj.add_argument("--trial-image", default=None,
                    help="image des pods d'essai (k8s) ; defaut : celle de chaque task.toml")
    pj.add_argument("--name", default=None, help="nom du job (et run_id k8s) ; unique")
    pj.add_argument("--tasks-dir", default=str(TASKS_DIR))
    pj.add_argument("--jobs-dir", default=str(REPO / "jobs"))
    pj.add_argument("--out", default=str(REPO / "job-configs"))
    pj.add_argument("--ingest-dir", default=str(REPO / "runs"),
                    help="ingestion en fin de job vers <dossier>/<job> ('' : non)")
    pj.set_defaults(func=cmd_job)

    pi = sub.add_parser("ingest", help="job Harbor -> summary.json + report.md (+ MLflow)")
    pi.add_argument("job_dir", help="ex. jobs/opencode-20261216-101500")
    pi.add_argument("--out", default=None, help="defaut : runs/<job>")
    pi.add_argument("--tasks-dir", default=str(TASKS_DIR))
    pi.add_argument("--low", default="C0")
    pi.add_argument("--high", default="C4")
    pi.add_argument("--mlflow", action="store_true", help="journaliser dans MLflow")
    pi.add_argument("--experiment", default="opencode-onyxia-bench")
    pi.set_defaults(func=cmd_ingest)

    pc = sub.add_parser("compare", help="comparer des runs (agent x modele) cote a cote")
    pc.add_argument("run_dirs", nargs="+", help="dossiers de run ; le premier sert de reference")
    pc.add_argument("--low", default="C0", help="config basse (defaut C0, agent nu)")
    pc.add_argument("--high", default="C4", help="config haute (defaut C4, config complete)")
    pc.add_argument("--out", default=None, help="fichier Markdown de sortie (defaut : stdout)")
    pc.set_defaults(func=cmd_compare)

    pp = sub.add_parser("preflight", help="verifier qu'un agent repond avec ce modele et ces "
                                          "identifiants, sans lancer de run")
    pp.add_argument("--agent", choices=["opencode", "claude"], default="opencode")
    pp.add_argument("--model", default=None)
    pp.add_argument("--base-url", default=None,
                    help="endpoint OpenAI-compatible ad hoc (ex. https://host/v1) : --model donne "
                         "alors le nom du modele sur cet endpoint")
    pp.add_argument("--api-key-env", default="OPENCODE_ONYXIA_API_KEY",
                    help="variable contenant la cle de l'endpoint --base-url")
    pp.set_defaults(func=cmd_preflight)

    pt = sub.add_parser("task", help="ecrire les taches : squelette, parties communes")
    tsub = pt.add_subparsers(dest="task_cmd", required=True)
    tn = tsub.add_parser("new", help="creer une tache depuis bench/task_template/")
    tn.add_argument("task_id", help="ex. t29_ma_tache")
    tn.add_argument("--suite", default="candidate", choices=SUITES[:-1])
    tn.add_argument("--tasks-dir", default=str(TASKS_DIR))
    tn.set_defaults(func=cmd_task_new)
    ts = tsub.add_parser("sync", help="recopier tasks/test.sh et l'image par defaut partout")
    ts.add_argument("--check", action="store_true", help="signaler sans modifier (CI)")
    ts.add_argument("--tasks-dir", default=str(TASKS_DIR))
    ts.set_defaults(func=cmd_task_sync)
    return p


def main(argv=None) -> None:
    _load_dotenv(REPO / ".env")
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
