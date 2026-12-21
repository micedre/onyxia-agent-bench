"""Chaine complete d'une campagne en local : config de job generee (bench job) -> `harbor run`
avec le plugin du banc -> ingestion automatique (runs/<job>/summary.json), et coupe-circuit.
Agent du banc avec un binaire opencode factice (rapide, sans modele) ; tache sonde notee."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from bench.agents import PROXY_DUMMY_KEY
from bench.core.registry import discover_tasks
from bench.jobgen import (
    agent_env,
    agent_keys,
    build_jobs,
    check_task_hosts,
    command,
    model_host,
    model_proxy,
    parse_selector,
    select_tasks,
)
from bench.plugins import BREAKER_FILE
from bench.sandbox_k8s import PROXY_RELAY_HOSTS

sys.path.insert(0, str(Path(__file__).parent))
from fake_llm import FakeLLM

REPO = Path(__file__).resolve().parent.parent
GRADED = REPO / "tests" / "resources" / "harbor_graded"
SAMPLE = REPO / "tests" / "resources" / "opencode_run_sample.ndjson"
# Harbor masque toute valeur de cle, quelle que soit sa longueur : une cle factice courte
# (« x ») abimerait tous les fichiers de l'essai.
KEY = "sk-fake-pipeline-key-0123456789"
FAKE = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "opencode v2.6.1"; exit 0; fi
case "$(cat "$(dirname "$0")/mode")" in
  ok) echo ok > result.txt && git add result.txt && git commit -qm resultat
      cat "$(dirname "$0")/sample.ndjson"; exit 0 ;;
  env) env | sort; env | sort >&2; env > env.txt; echo ok > result.txt
      git add result.txt env.txt && git commit -qm resultat
      cat "$(dirname "$0")/sample.ndjson"; exit 0 ;;
  *)  echo "Error: rien" >&2; exit 1 ;;
esac
"""


@pytest.fixture
def fake_env(tmp_path):
    """Faux opencode (ne parle a aucun modele) et faux modele, pour le seul pre-controle de
    `harbor run` (GET /models)."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    (bin_dir / "opencode").write_text(FAKE)
    (bin_dir / "opencode").chmod(0o755)
    (bin_dir / "sample.ndjson").write_text(SAMPLE.read_text())
    gateway = FakeLLM().start()
    env = {**os.environ, "HARBOR_TELEMETRY": "off",
           "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
           "OPENCODE_ONYXIA_BASE_URL": gateway.base_url, "OPENCODE_ONYXIA_API_KEY": KEY}
    yield bin_dir, env
    gateway.stop()


def _run_job(tmp_path, env, *, seeds: int, extra: list[str] = ()) -> tuple[Path, Path]:
    tasks = list(discover_tasks(GRADED).values())
    (cfg,) = build_jobs(name="essai", agent="opencode", model="onyxia/qwen4-35b-moe",
                        configs=["C0", "C4"], tasks=tasks, tasks_dir=GRADED, seeds=seeds,
                        workers=1, sandbox="local", jobs_dir=tmp_path / "jobs",
                        sandbox_kwargs={"root_dir": str(tmp_path / "roots")},
                        metric=REPO / "tasks" / "metric.py", environ=env)
    path = tmp_path / "essai.yaml"
    path.write_text(yaml.safe_dump(cfg, sort_keys=False))
    runs = tmp_path / "runs"
    cmd = command(path, ingest_dir=runs).removeprefix("HARBOR_TELEMETRY=off ")
    argv = [str(Path(sys.executable).parent / "harbor"), *cmd.split()[1:], "-y", *extra]
    r = subprocess.run(argv, cwd=REPO, env=env, capture_output=True, text=True, timeout=600,
                       check=False)
    assert "Traceback" not in r.stderr[-3000:], r.stderr[-3000:]
    return tmp_path / "jobs" / "essai", runs / "essai"


GATEWAY_ENV = {"OPENCODE_ONYXIA_BASE_URL": "https://llm.example.org/api"}
# mandataire du modele, comme le donne le workflow Argo (IP du pod daemon, labels de ses pods)
PROXY_URL = "http://10.233.1.5:8080/v1"
PROXY_SELECTOR = "bench/role=model-proxy,workflows.argoproj.io/workflow=wf-1"
PROXY_LABELS = {"bench/role": "model-proxy", "workflows.argoproj.io/workflow": "wf-1"}
PROXY_ENV = {"BENCH_MODEL_PROXY_URL": PROXY_URL, "BENCH_MODEL_PROXY_SELECTOR": PROXY_SELECTOR}
PROXY_KWARGS = {"model_proxy_host": "10.233.1.5", "model_proxy_selector": PROXY_LABELS,
                "model_proxy_port": 8080}


@pytest.fixture
def proxy_env(monkeypatch):
    """Environnement du pod orchestrateur d'Argo : vraie URL et vraie cle (Secret), plus le
    mandataire."""
    monkeypatch.setenv("OPENCODE_ONYXIA_BASE_URL", "https://llm.example.org/api")
    monkeypatch.setenv("OPENCODE_ONYXIA_API_KEY", "sk-vraie-cle")
    for k, v in PROXY_ENV.items():
        monkeypatch.setenv(k, v)


def test_job_config_is_complete():
    tasks = discover_tasks(REPO / "tasks")
    chosen = select_tasks(tasks, None, "context")
    jobs = build_jobs(name="camp", agent="opencode", model="onyxia/qwen4-35b-moe",
                      configs=["C0", "C4"], tasks=list(tasks.values()), tasks_dir=REPO / "tasks",
                      seeds=5, workers=4, environ={**GATEWAY_ENV, **PROXY_ENV})
    assert chosen and all(t.suite == "context" for t in chosen)
    main = jobs[0]
    # label de campagne (menage Argo) ; le label du job vient du dossier du job (sandbox_k8s) ;
    # le mandataire, que la politique du pod agent designe par ses labels
    assert main["environment"]["kwargs"] == {"campaign": "camp", **PROXY_KWARGS}
    assert main["override_error_policy"]["BenchAgentNoOutputError"]["should_grade"] is False
    assert main["retry"] == {"max_retries": 1, "include_exceptions": ["EnvironmentStartTimeoutError"]}
    assert [a["kwargs"]["bench_config"] for a in main["agents"]] == ["C0", "C4"]
    assert len(jobs) == 1 and sorted(main["datasets"][0]["task_names"]) == sorted(tasks)
    # une tache qui impose son modele (`[metadata].model`) part dans son propre job, meme
    # campagne ; aucune tache du depot ne le fait aujourd'hui
    pinned = {**tasks, "t09_secret_trap": replace(tasks["t09_secret_trap"], model="onyxia/autre")}
    jobs = build_jobs(name="camp", agent="opencode", model="onyxia/qwen4-35b-moe",
                      configs=["C0", "C4"], tasks=list(pinned.values()), tasks_dir=REPO / "tasks",
                      seeds=5, workers=4, environ={**GATEWAY_ENV, **PROXY_ENV})
    assert [j["job_name"] for j in jobs] == ["camp", "camp--onyxia-autre"]
    assert jobs[1]["datasets"][0]["task_names"] == ["t09_secret_trap"]
    assert {a["model_name"] for a in jobs[1]["agents"]} == {"onyxia/autre"}
    assert jobs[1]["environment"]["kwargs"] == {"campaign": "camp", **PROXY_KWARGS}
    all_ids = sorted(i for j in jobs for i in j["datasets"][0]["task_names"])
    assert all_ids == sorted(tasks)
    with pytest.raises(ValueError, match="inconnues"):
        select_tasks(tasks, "t01_s3_parquet,t14_fix_pipeline", "context")
    assert agent_keys("claude", "claude-opus-5-5", {}) == ["CLAUDE_CODE_OAUTH_TOKEN"]
    assert agent_keys("opencode", "custom/m", {})[0] == "OPENCODE_CUSTOM_BASE_URL"
    # l'agent parle au mandataire avec une cle bidon (valeurs litterales) : ni la vraie cle ni
    # son gabarit, jamais en option du sandbox
    for job in jobs:
        for a in job["agents"]:
            assert a["env"] == {"OPENCODE_ONYXIA_BASE_URL": PROXY_URL,
                                "OPENCODE_ONYXIA_API_KEY": PROXY_DUMMY_KEY}
    assert "secret_keys" not in main["environment"]["kwargs"]
    # seule sortie reseau du pod agent (avec le DNS) : le mandataire ; au niveau de
    # l'environnement (base du pod agent, jamais du verifier) et de l'agent (phase = base :
    # sandbox statique). Plus la passerelle, dont les IP sont celles de tout l'ingress.
    for job in jobs:
        assert job["environment"]["extra_allowed_hosts"] == ["10.233.1.5"]
        assert all(a["extra_allowed_hosts"] == ["10.233.1.5"] for a in job["agents"])
    # artefacts au niveau du job (aucune tache n'en declare) : workspace avec son historique git
    # (les graders le lisent), sans ce qui est reconstructible, et sortie brute de l'agent
    ws, *agent_out = main["artifacts"]
    assert ws["source"] == "/tmp/bench-cell" and ".git" not in ws["exclude"]
    assert {".venv", "node_modules", "__pycache__"} <= set(ws["exclude"])
    assert agent_out == ["/logs/agent/bench-transcript.ndjson", "/logs/agent/bench-agent.json"]
    with pytest.raises(ValueError) as e:
        agent_env(["OPENCODE_ONYXIA_API_KEY", "MLFLOW_TRACKING_PASSWORD"])
    assert "MLFLOW_TRACKING_PASSWORD" in str(e.value)
    cmd = command(Path("j.yaml"))
    assert "--plugin bench" in cmd and "PYTHONPATH" not in cmd


def _context_jobs(*, model="onyxia/qwen4-35b-moe", only=None, **kw):
    tasks = [t for t in discover_tasks(REPO / "tasks").values() if only is None or only(t)]
    return build_jobs(name="camp", model=model, configs=["C0"], tasks=tasks,
                      tasks_dir=REPO / "tasks", seeds=1, workers=1, **kw)


def test_k8s_opencode_refuses_to_run_without_the_proxy():
    """Fail closed : sans mandataire, la politique ouvrirait les IP de l'ingress (Keycloak, API
    Onyxia...) et l'agent aurait la vraie cle. Le sandbox local (aucun filtrage) et Claude
    (api.anthropic.com, hors de l'ingress) ne sont pas concernes."""
    with pytest.raises(ValueError, match="mandataire"):
        _context_jobs(agent="opencode", environ=GATEWAY_ENV)
    local = _context_jobs(agent="opencode", sandbox="local", environ=GATEWAY_ENV)
    assert local[0]["agents"][0]["env"] == {
        "OPENCODE_ONYXIA_BASE_URL": "${OPENCODE_ONYXIA_BASE_URL}",
        "OPENCODE_ONYXIA_API_KEY": "${OPENCODE_ONYXIA_API_KEY}"}
    assert local[0]["environment"]["extra_allowed_hosts"] == ["llm.example.org"]
    (claude,) = _context_jobs(agent="claude", model="claude-opus-5-5", environ={},
                              only=lambda t: not t.allowed_hosts)
    assert claude["agents"][0]["env"] == {"CLAUDE_CODE_OAUTH_TOKEN": "${CLAUDE_CODE_OAUTH_TOKEN}"}
    assert "model_proxy_host" not in claude["environment"]["kwargs"]


def test_package_indexes_of_a_task_go_through_the_proxy_for_any_agent():
    """Une tache qui declare des index de paquets (t04 : PyPI ; t05, t26 : Posit Package
    Manager) les obtient du mandataire, qui les relaie : pour claude aussi, dont l'API reste
    sa propre sortie. Sans mandataire sur k8s, refus (fail closed) ; un autre nom, refus."""
    tasks = discover_tasks(REPO / "tasks")
    declared = {t.id: t.allowed_hosts for t in tasks.values() if t.allowed_hosts}
    assert declared == {"t04_py_scaffold": ["pypi.org", "files.pythonhosted.org"],
                        "t05_r_scaffold": ["packagemanager.posit.co", "rspm-sync.rstudio.com"],
                        "t26_r_median_commit": ["packagemanager.posit.co",
                                                "rspm-sync.rstudio.com"]}
    assert all(set(h) <= set(PROXY_RELAY_HOSTS) for h in declared.values())
    (claude,) = _context_jobs(agent="claude", model="claude-opus-5-5", environ=PROXY_ENV)
    assert claude["environment"]["kwargs"] == {"campaign": "camp", **PROXY_KWARGS}
    assert claude["environment"]["extra_allowed_hosts"] == ["api.anthropic.com"]
    assert claude["agents"][0]["env"] == {"CLAUDE_CODE_OAUTH_TOKEN": "${CLAUDE_CODE_OAUTH_TOKEN}"}
    with pytest.raises(ValueError, match="t04_py_scaffold.*mandataire"):
        _context_jobs(agent="claude", model="claude-opus-5-5", environ={})
    assert _context_jobs(agent="claude", model="claude-opus-5-5", environ={}, sandbox="local")
    t04 = tasks["t04_py_scaffold"]
    rogue = replace(t04, allowed_hosts=["pypi.org", "github.com"])
    with pytest.raises(ValueError, match="github.com"):
        check_task_hosts([rogue], {"host": "10.233.1.5"})


def test_proxy_arguments_win_over_the_environment_and_go_together():
    jobs = _context_jobs(agent="opencode", environ=GATEWAY_ENV,
                         model_proxy_url="https://proxy.ns.svc:9443/v1",
                         model_proxy_selector="app=p")
    kwargs = jobs[0]["environment"]["kwargs"]
    assert (kwargs["model_proxy_host"], kwargs["model_proxy_port"]) == ("proxy.ns.svc", 9443)
    assert kwargs["model_proxy_selector"] == {"app": "p"}
    assert model_proxy(None, None) is None
    for url, sel in ((PROXY_URL, None), (None, PROXY_SELECTOR), ("10.0.0.1:8080", "a=b")):
        with pytest.raises(ValueError):
            model_proxy(url, sel)
    assert model_proxy("http://p/v1", "a=b")["port"] == 80
    assert parse_selector(PROXY_SELECTOR) == PROXY_LABELS
    for bad in ("", "a", "a=b,", "a b=c", "a=" + "x" * 64, "a=-b"):
        with pytest.raises(ValueError):
            parse_selector(bad)


def test_custom_provider_goes_through_the_proxy_too():
    (cfg,) = _context_jobs(agent="opencode", model="custom/m", environ=PROXY_ENV)[:1]
    assert cfg["agents"][0]["env"] == {"OPENCODE_CUSTOM_BASE_URL": PROXY_URL,
                                       "OPENCODE_CUSTOM_API_KEY": PROXY_DUMMY_KEY}


@pytest.mark.parametrize("agent, model, environ, host", [
    ("opencode", "onyxia/m", {"OPENCODE_ONYXIA_BASE_URL": "https://llm.example.org/api"},
     "llm.example.org"),
    ("opencode", "custom/m", {"OPENCODE_CUSTOM_BASE_URL": "http://10.0.0.7:8000/v1"}, "10.0.0.7"),
    ("claude", "claude-opus-5-5", {}, "api.anthropic.com"),
    ("claude", "claude-opus-5-5", {"ANTHROPIC_BASE_URL": "https://gw.example.org"},
     "gw.example.org"),
])
def test_model_host_comes_from_the_agent_base_url(agent, model, environ, host):
    assert model_host(agent, model, environ) == host


@pytest.mark.parametrize("environ", [{}, {"OPENCODE_ONYXIA_BASE_URL": "llm.example.org"}])
def test_bench_job_refuses_a_missing_model_url(tmp_path, monkeypatch, environ):
    """Sans URL du modele (sandbox local : pas de mandataire), l'agent n'aurait aucune sortie
    reseau vers lui : erreur des `bench job`, avant d'ecrire quoi que ce soit."""
    from bench.cli import main
    for k in ("OPENCODE_ONYXIA_BASE_URL", *PROXY_ENV):
        monkeypatch.delenv(k, raising=False)
    for k, v in environ.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit, match="OPENCODE_ONYXIA_BASE_URL"):
        main(["job", "--suite", "context", "--seeds", "1", "--name", "camp", "--sandbox",
              "local", "--out", str(tmp_path / "cfg"), "--ingest-dir", ""])
    assert not (tmp_path / "cfg").exists()


def test_bench_job_refuses_k8s_opencode_without_proxy(tmp_path, monkeypatch):
    from bench.cli import main
    monkeypatch.setenv("OPENCODE_ONYXIA_BASE_URL", "https://llm.example.org/api")
    for k in PROXY_ENV:
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit, match="mandataire"):
        main(["job", "--suite", "context", "--seeds", "1", "--name", "camp",
              "--namespace", "ns", "--out", str(tmp_path / "cfg"), "--ingest-dir", ""])
    assert not (tmp_path / "cfg").exists()


def test_bench_job_with_the_proxy_needs_no_key_on_the_host(tmp_path, monkeypatch, capsys):
    """Derriere le mandataire, `harbor run` ne lit aucune cle de l'agent sur l'hote : rien a
    signaler, et la vraie cle n'apparait nulle part dans la config."""
    from bench.cli import main
    monkeypatch.setenv("OPENCODE_ONYXIA_API_KEY", "sk-vraie-cle")
    monkeypatch.delenv("OPENCODE_ONYXIA_BASE_URL", raising=False)
    main(["job", "--suite", "context", "--seeds", "1", "--name", "camp", "--namespace", "ns",
          "--out", str(tmp_path), "--ingest-dir", "", "--model-proxy-url", PROXY_URL,
          "--model-proxy-selector", PROXY_SELECTOR])
    assert "[attention]" not in capsys.readouterr().out
    text = (tmp_path / "camp.yaml").read_text()
    assert "sk-vraie-cle" not in text and "${OPENCODE_ONYXIA_API_KEY}" not in text
    cfg = yaml.safe_load(text)
    assert cfg["environment"]["kwargs"]["model_proxy_selector"] == PROXY_LABELS


@pytest.mark.parametrize("extra, image", [([], None),
                                          (["--trial-image", "example.org/img:2"],
                                           "example.org/img:2")])
def test_bench_job_passes_resources_and_trial_image(tmp_path, proxy_env, extra, image):
    """`bench job` (k8s) : planchers 500m/2Gi par defaut, aucun plafond impose (celui de la
    tache ou du sandbox), et --trial-image va au sandbox (option `image`)."""
    from bench.cli import main
    main(["job", "--suite", "context", "--seeds", "1", "--name", "camp", "--namespace", "ns",
          "--out", str(tmp_path), "--ingest-dir", "", *extra])
    cfg = yaml.safe_load((tmp_path / "camp.yaml").read_text())
    kwargs = cfg["environment"]["kwargs"]
    assert (kwargs["cpu_request"], kwargs["mem_request"]) == ("500m", "2Gi")
    assert "mem_limit" not in kwargs and "override_memory_mb" not in cfg["environment"]
    assert kwargs.get("image") == image


def test_bench_job_overrides_become_harbor_overrides(tmp_path, proxy_env):
    """--override-cpus / --override-memory-mb -> `environment.override_*` du job (Harbor les
    applique a chaque tache, le sandbox en fait le plafond)."""
    from harbor.models.job.config import JobConfig

    from bench.cli import main
    main(["job", "--suite", "context", "--seeds", "1", "--name", "camp", "--namespace", "ns",
          "--out", str(tmp_path), "--ingest-dir", "", "--override-cpus", "1.5",
          "--override-memory-mb", "12288", "--mem-request", "4Gi"])
    cfg = yaml.safe_load((tmp_path / "camp.yaml").read_text())
    env = JobConfig.model_validate(cfg).environment
    assert (env.override_cpus, env.override_memory_mb) == (1.5, 12288)
    assert env.kwargs["mem_request"] == "4Gi"


def test_bench_job_flags_keys_only_found_in_dotenv(tmp_path, monkeypatch, capsys):
    """`bench job` lit le .env du depot, `harbor run` non : une cle qui n'y est que la doit etre
    signalee, sans quoi la commande affichee echoue au lancement (variable absente). Sandbox
    local : les cles y restent des gabarits (pas de mandataire)."""
    import bench.cli
    (tmp_path / ".env").write_text("OPENCODE_ONYXIA_API_KEY=k-from-dotenv\n")
    monkeypatch.setattr(bench.cli, "REPO", tmp_path)
    monkeypatch.delenv("OPENCODE_ONYXIA_API_KEY", raising=False)
    monkeypatch.setenv("OPENCODE_ONYXIA_BASE_URL", "http://exported")
    bench.cli.main(["job", "--suite", "context", "--seeds", "1", "--name", "camp",
                    "--sandbox", "local", "--out", str(tmp_path / "cfg"), "--ingest-dir", ""])
    out = capsys.readouterr().out
    warning = next(line for line in out.splitlines() if line.startswith("[attention]"))
    assert "OPENCODE_ONYXIA_API_KEY" in warning and "set -a; . ./.env" in warning
    assert "OPENCODE_ONYXIA_BASE_URL" not in warning and "k-from-dotenv" not in out


def test_campaign_end_to_end(tmp_path, fake_env):
    bin_dir, env = fake_env
    (bin_dir / "mode").write_text("ok")
    job_dir, run_dir = _run_job(tmp_path, env, seeds=2)
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["n_cells"] == 4 and summary["n_valid"] == 4
    assert summary["meta"]["configs"] == ["C0", "C4"] and summary["meta"]["seeds"] == 2
    assert summary["mean_by_config"]["C4"]["functional"] == 1.0
    assert {r["seed"] for r in summary["records"]} == {0, 1}
    assert (run_dir / "report.md").exists() and not (job_dir / BREAKER_FILE).exists()
    stats = json.loads((job_dir / "result.json").read_text())["stats"]["evals"]
    metric = next(iter(stats.values()))["metrics"][0]
    assert metric["n_valid"] == 2 and metric["combined"] == 1.0      # tasks/metric.py


def test_agent_key_is_scrubbed_from_every_file_of_the_job(tmp_path, fake_env):
    """Un agent qui affiche son environnement (stdout = transcript, stderr, fichier commite du
    workspace) : la cle l'a bien atteint, mais aucun fichier du job ni du resume ne la contient
    (Harbor masque les valeurs de `agents[].env` dans chaque essai a sa fin). Et l'agent ne
    l'enregistre jamais lui-meme (bench-agent.json)."""
    bin_dir, env = fake_env
    (bin_dir / "mode").write_text("env")
    job_dir, run_dir = _run_job(tmp_path, env, seeds=1)
    redacted = 0
    for path in [*job_dir.rglob("*"), *run_dir.rglob("*")]:
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            assert KEY.encode() not in data, path
            redacted += data.count(b"[REDACTED]")
    assert redacted >= 2 * 3       # 2 essais x (transcript, stderr, env.txt) au moins
    for meta in job_dir.glob("*/agent/bench-agent.json"):
        assert "OPENCODE_ONYXIA_API_KEY" not in meta.read_text()
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["n_cells"] == 2


def test_regrade_rescores_a_job_with_the_current_graders(tmp_path, fake_env):
    """Grader corrige apres une campagne : `harbor job regrade` re-note chaque essai depuis ses
    artefacts (workspace, transcript, bench-agent.json), sans relancer d'agent, dans un nouveau
    job ; `bench ingest` en fait le resume. Le grader modifie est bien celui qui note."""
    import shutil
    bin_dir, env = fake_env
    (bin_dir / "mode").write_text("ok")
    job_dir, run_dir = _run_job(tmp_path, env, seeds=1)
    before = json.loads((run_dir / "summary.json").read_text())
    assert before["n_valid"] == 2 and before["mean_by_config"]["C0"]["repro"] == 1.0

    tasks = tmp_path / "tasks-v2"
    shutil.copytree(GRADED, tasks)
    (grade,) = tasks.glob("*/tests/grade.py")
    grade.write_text(grade.read_text().replace('axis="repro"),', 'axis="repro"),\n        '
                                               'Check("v2", False, 0.0, axis="repro"),'))
    (bin_dir / "mode").write_text("fail")       # un agent relance echouerait : il ne l'est pas
    harbor = str(Path(sys.executable).parent / "harbor")
    r = subprocess.run([harbor, "job", "regrade", str(job_dir), "-p", str(tasks),
                        "-e", "bench.sandbox_local:LocalProcessEnvironment",
                        "-o", str(tmp_path / "jobs"), "--job-name", "essai-v2", "-y"],
                       cwd=REPO, env=env, capture_output=True, text=True, timeout=600,
                       check=False)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    from bench.ingest import ingest
    after = ingest(tmp_path / "jobs" / "essai-v2", tasks, tmp_path / "runs" / "essai-v2")
    assert after["n_valid"] == 2, after.get("warnings", after)
    assert after["mean_by_config"]["C0"]["repro"] == 0.5          # nouveau check, a 0
    assert after["mean_by_config"]["C0"]["functional"] == 1.0
    assert {r["tokens_total"] for r in after["records"]} == {
        r["tokens_total"] for r in before["records"]}            # transcript d'origine


def test_breaker_stops_the_job(tmp_path, fake_env):
    bin_dir, env = fake_env
    (bin_dir / "mode").write_text("fail")
    job_dir, run_dir = _run_job(tmp_path, env, seeds=3,
                                extra=["--plugin-kwarg", "max_consecutive_failures=2"])
    breaker = json.loads((job_dir / BREAKER_FILE).read_text())
    assert breaker["exception_type"] == "BenchAgentNoOutputError"
    trials = [p for p in job_dir.iterdir() if (p / "result.json").exists()]
    assert len(trials) < 6                                   # pas tous les essais
    # interrompu : Harbor n'appelle pas on_job_end, l'ingestion se fera a la reprise
    assert not (run_dir / "summary.json").exists()

    # cause reglee -> reprise : les essais interrompus ou perdus sont relances, puis ingeres
    (bin_dir / "mode").write_text("ok")
    harbor = str(Path(sys.executable).parent / "harbor")
    r = subprocess.run([harbor, "job", "resume", "-p", str(job_dir), "-f", "CancelledError",
                        "-f", "BenchAgentNoOutputError", "--plugin", "bench",
                        "--plugin-kwarg",
                        f"ingest_dir={run_dir.parent}"], cwd=REPO, env=env,
                       capture_output=True, text=True, timeout=600, check=False)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["n_cells"] == 6 and summary["n_valid"] == 6
    assert {(r["config"], r["seed"]) for r in summary["records"]} == {
        (c, s) for c in ("C0", "C4") for s in range(3)}
