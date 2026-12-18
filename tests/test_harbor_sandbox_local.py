"""Sandbox Harbor local (bench/sandbox_local.py) : traduction des chemins sur les commandes
que Harbor 0.28 emet vraiment, garde-fous de l'arborescence, environnement reduit, arret par
groupe de processus, et un vrai job Harbor de bout en bout (agent `oracle`, verifier separe)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

import pytest
from harbor.environments.base import BaseEnvironment
from harbor.models.task.config import EnvironmentConfig, TaskOS
from harbor.models.trial.paths import EnvironmentPaths, TrialPaths
from harbor.utils.scripts import build_execution_command, quote_shell_arg

from bench.core import benchlib
from bench.jobgen import JOB_ARTIFACTS
from bench.sandbox_local import LocalProcessEnvironment, PathMap

REPO = Path(__file__).resolve().parent.parent
PROBE = REPO / "tests" / "resources" / "harbor_probe"
ROOT = Path("/tmp/bench-local/sess-1")


SESSIONS = {"agent": "probe__abc__env", "verifier": "probe__abc__verifier__x"}   # noms de Harbor


def _env(tmp_path: Path, *, role: str, env_dir: Path | None = None) -> LocalProcessEnvironment:
    trial = tmp_path / "trial"
    trial.mkdir(exist_ok=True)
    env = LocalProcessEnvironment(
        environment_dir=env_dir or tmp_path, environment_name="probe",
        session_id=SESSIONS[role], trial_paths=TrialPaths(trial),
        task_env_config=EnvironmentConfig(docker_image="ignored", workdir="/tmp/bench-cell"),
        root_dir=str(tmp_path / "roots"))
    assert env.role == role
    return env


# ---------------------------------------------------------------- traduction des chemins
def test_rewrite_harbor_commands():
    """Les commandes construites par Harbor lui-meme (memes fonctions que le verifier, les
    artefacts et le transfert filtre), donc ce test suit la version installee."""
    m = PathMap(ROOT)
    paths = EnvironmentPaths()
    q = lambda p: quote_shell_arg(p, TaskOS.LINUX)
    reward_rm = "rm -f -- " + " ".join(q(p) for p in (paths.reward_text_path,
                                                      paths.reward_json_path))
    assert m.rewrite(reward_rm) == (f"rm -f -- {ROOT}/logs/verifier/reward.txt "
                                    f"{ROOT}/logs/verifier/reward.json")
    test_sh = paths.tests_dir / "test.sh"
    assert m.rewrite(f"chmod +x {q(test_sh)}") == f"chmod +x {ROOT}/tests/test.sh"
    run = build_execution_command(test_sh, stdout_path=paths.verifier_dir / "test-stdout.txt",
                                  task_os=TaskOS.LINUX)
    assert "/tests/test.sh" in run and str(ROOT) not in run
    assert m.rewrite(run) == run.replace("/tests/", f"{ROOT}/tests/").replace(
        "/logs/", f"{ROOT}/logs/")
    empty = BaseEnvironment._empty_dirs_command(
        _FakeOs(), [PurePosixPath("/tmp/bench-cell")], chmod=True)
    assert "/tmp/bench-cell" in empty
    assert m.rewrite(empty) == empty.replace("/tmp/bench-cell", f"{ROOT}/tmp/bench-cell")


class _FakeOs:
    os = TaskOS.LINUX


@pytest.mark.parametrize("text, expected", [
    ("tar czf /tmp/.hb-x.tar.gz --exclude=.venv -C /tmp/bench-cell .",
     f"tar czf {ROOT}/tmp/.hb-x.tar.gz --exclude=.venv -C {ROOT}/tmp/bench-cell ."),
    ("X=/opt/bench-lib:/tmp/a", f"X={ROOT}/opt/bench-lib:{ROOT}/tmp/a"),
    ('"/logs/agent" (cd /tmp && ls)', f'"{ROOT}/logs/agent" (cd {ROOT}/tmp && ls)'),
    # pas en debut de jeton, ou prefixe d'un autre nom : intacts
    ("ls /var/tmp /x/logs /tmpfoo /tests.py ~/tmp", "ls /var/tmp /x/logs /tmpfoo /tests.py ~/tmp"),
    # deja traduit (la racine est elle-meme sous /tmp) : pas de double traduction
    (f"cat {ROOT}/tmp/a /tmp/b", f"cat {ROOT}/tmp/a {ROOT}/tmp/b"),
])
def test_rewrite_token_boundaries(text, expected):
    assert PathMap(ROOT).rewrite(text) == expected


def test_destructive_ops_refuse_paths_outside_the_session(tmp_path):
    env = _env(tmp_path, role="agent")
    asyncio.run(env.start(force_build=False))
    try:
        outside = Path.home() / ".bench-local-guard-test"     # chemin NON mappe : celui de l'hote
        ops = (lambda: env.empty_dirs([str(outside)]),
               lambda: env.reset_dirs(remove_dirs=["/usr"], create_dirs=[]),
               lambda: env.ensure_dirs(["/etc/bench"]))
        for op in ops:
            with pytest.raises(ValueError, match="arborescence de la session"):
                asyncio.run(op())
        assert not outside.exists()
        # un chemin /tmp de l'hote est un chemin du « pod » : il est traduit dans la session,
        # le vrai /tmp n'est jamais touche
        real = tmp_path / "real"
        real.mkdir()
        (real / "keep").write_text("x")
        asyncio.run(env.empty_dirs([str(real)]))
        assert (real / "keep").exists()
        assert (env.path_map.root / str(real).lstrip("/")).is_dir()
    finally:
        asyncio.run(env.stop(delete=True))
    assert not env.path_map.root.exists()


# ---------------------------------------------------------------- exec
def test_exec_env_is_reduced_and_keys_come_only_from_harbor(tmp_path, monkeypatch):
    """Rien de l'hote hors liste blanche (ni la cle, ni MLflow) ; la cle n'arrive que par l'env
    scope de Harbor (`agents[].env`, pose autour de l'agent seul) ; l'image, au verifier seul."""
    monkeypatch.setenv("OPENCODE_ONYXIA_API_KEY", "host-key-value")
    monkeypatch.setenv("MLFLOW_TRACKING_PASSWORD", "never-in-a-cell")
    probe = 'printf "%s|%s|%s|%s|%s|%s" "${OPENCODE_ONYXIA_API_KEY:-}" ' \
            '"${MLFLOW_TRACKING_PASSWORD:-}" "$HOME" "$BENCH_WORKDIR" "$PWD" "${BENCH_IMAGE:-}"'
    for role, image in (("agent", ""), ("verifier", "local")):
        (tmp_path / role).mkdir()
        env = _env(tmp_path / role, role=role)
        asyncio.run(env.start(force_build=False))
        try:
            got_key, mlflow, home, workdir, pwd, got_image = asyncio.run(
                env.exec(probe)).stdout.split("|")
            root = env.path_map.root
            assert (got_key, mlflow, got_image) == ("", "", image)
            assert home == f"{root}/home" and workdir == pwd == f"{root}/tmp/bench-cell"
            with env.scoped_exec_env({"OPENCODE_ONYXIA_API_KEY": "agent-key-value"}):
                scoped = asyncio.run(env.exec(probe)).stdout.split("|")
            assert scoped[0] == "agent-key-value"
        finally:
            asyncio.run(env.stop(delete=True))


@pytest.mark.skipif(shutil.which("pgrep") is None, reason="pgrep absent")
def test_timeout_kills_the_whole_process_group(tmp_path):
    env = _env(tmp_path, role="agent")
    asyncio.run(env.start(force_build=False))
    marker = f"sleep 59{os.getpid() % 1000:03d}"
    try:
        with pytest.raises(TimeoutError):
            asyncio.run(env.exec(f"{marker} & {marker}; wait", timeout_sec=1))
        # kill() rend la main avant la mort effective : laisser quelques secondes au noyau
        for _ in range(50):
            left = subprocess.run(["pgrep", "-af", marker], capture_output=True, text=True,
                                  check=False).stdout.strip()
            if not left:
                break
            time.sleep(0.1)
        assert left == "", left
    finally:
        asyncio.run(env.stop(delete=True))


def test_verifier_gets_the_bench_lib(tmp_path):
    env = _env(tmp_path, role="verifier")
    asyncio.run(env.start(force_build=False))
    try:
        lib = env.path_map.root / "opt" / "bench-lib"
        assert sorted(p.relative_to(lib).as_posix() for p in lib.rglob("*.py")) == sorted(
            rel for _, rel in benchlib.lib_files())
        # pas de workspace initial cote verifier : Harbor y restaure les artefacts
        assert list((env.path_map.root / "tmp" / "bench-cell").iterdir()) == []
    finally:
        asyncio.run(env.stop(delete=True))


# ---------------------------------------------------------------- job Harbor complet
def test_harbor_job_end_to_end(tmp_path):
    """`harbor run` reel : workspace initial (fixtures commitees + .env non suivi), agent oracle
    qui recoit la cle (`agents[].env`), artefacts (.venv exclu) restaures dans un verifier separe
    qui a le code de notation et pas la cle."""
    job = tmp_path / "job.yaml"
    job.write_text(json.dumps({
        "jobs_dir": str(tmp_path / "jobs"), "n_samples": 1, "n_concurrent_trials": 1,
        "environment": {"import_path": "bench.sandbox_local:LocalProcessEnvironment",
                        "kwargs": {"root_dir": str(tmp_path / "roots")}},
        "agents": [{"name": "oracle",
                    "env": {"OPENCODE_ONYXIA_API_KEY": "${OPENCODE_ONYXIA_API_KEY}"}}],
        "datasets": [{"path": str(PROBE)}], "artifacts": JOB_ARTIFACTS,
    }))
    env = {**os.environ, "HARBOR_TELEMETRY": "off",
           "OPENCODE_ONYXIA_API_KEY": "dummy-local-value"}
    harbor = Path(sys.executable).parent / "harbor"            # console script du venv
    r = subprocess.run([str(harbor), "run", "-c", str(job),
                        "--job-name", "e2e", "-y"],
                       cwd=REPO, env=env, capture_output=True, text=True, timeout=300,
                       check=False)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    (trial,) = (tmp_path / "jobs" / "e2e").glob("probe__*")
    result = json.loads((trial / "result.json").read_text())
    assert result.get("exception_info") is None
    report = json.loads((trial / "verifier" / "grade_report.json").read_text())
    assert report == {"commits": 2, "untracked": "?? .env;", "venv": "absent", "lib": "yes",
                      "transcript": "yes", "key": "", "role": "verifier"}
    assert json.loads((trial / "verifier" / "reward.json").read_text()) == {"functional": 1.0}
    transcript = (trial / "artifacts" / "logs" / "agent" / "bench-transcript.ndjson").read_text()
    assert '"key":"set"' in transcript
    assert list((tmp_path / "roots").iterdir()) == []        # racines de session supprimees


def test_restricted_tasks_run_unfiltered_with_one_warning(tmp_path, monkeypatch, caplog):
    """Les taches demandent `no-network` / `allowlist` : Harbor les accepte dans ce sandbox (memes
    capacites qu'onyxia-k8s), qui ne filtre rien et le dit une fois par processus."""
    import logging

    from harbor.models.task.config import NetworkMode, NetworkPolicy
    monkeypatch.setattr(LocalProcessEnvironment, "_network_warned", False)
    trial = tmp_path / "trial"
    trial.mkdir()
    envs = [LocalProcessEnvironment(
        environment_dir=PROBE / "environment", environment_name="probe",
        session_id=SESSIONS["verifier"], trial_paths=TrialPaths(trial),
        task_env_config=EnvironmentConfig(docker_image="ignored", workdir="/tmp/bench-cell"),
        root_dir=str(tmp_path / "roots"),
        network_policy=NetworkPolicy(network_mode=NetworkMode.NO_NETWORK)) for _ in range(2)]
    with caplog.at_level(logging.WARNING):
        for env in envs:
            asyncio.run(env.start(force_build=False))
            asyncio.run(env.stop(delete=True))
    warnings = [r.getMessage() for r in caplog.records if "NON filtre" in r.getMessage()]
    assert len(warnings) == 1 and "no-network" in warnings[0]
