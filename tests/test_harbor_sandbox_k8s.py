"""Sandbox Harbor onyxia-k8s (bench/harbor/sandbox_k8s.py), hors cluster : manifeste, script
d'exec, absence de secret en ligne de commande, wrapper distant et arret par groupe de processus.
Le comportement sur le vrai cluster a ete verifie en phase 0 (docs/harbor-rewrite-plan.md)."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from harbor.models.task.config import EnvironmentConfig
from harbor.models.trial.paths import TrialPaths

from bench.harbor import sandbox_k8s as sk
from bench.harbor.sandbox_k8s import OnyxiaK8sEnvironment

IMAGE = "example.org/image:tag"


def _env(tmp_path: Path, *, role: str | None, session: str = "t__abc__env",
         secret: str | None = "run-secret") -> OnyxiaK8sEnvironment:
    trial = tmp_path / "trial"
    trial.mkdir(exist_ok=True)
    env_vars = {sk.ROLE_ENV: role} if role else {}
    return OnyxiaK8sEnvironment(
        environment_dir=tmp_path, environment_name="t", session_id=session,
        trial_paths=TrialPaths(trial),
        task_env_config=EnvironmentConfig(docker_image=IMAGE, workdir="/tmp/bench-cell",
                                          env=env_vars),
        namespace="ns", secret_name=secret, run_id="run 1")


def _container(env: OnyxiaK8sEnvironment) -> dict:
    return env._manifest()["spec"]["template"]["spec"]["containers"][0]


def test_job_name_is_dns1123_short_and_stable():
    long = "spike-hello__bZZeEkw__verifier__grade" * 5
    for s in ("t__abc__env", long, "A_B__C"):
        name = sk.k8s_job_name(s)
        assert re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", name) and len(name) <= 52
        assert sk.k8s_job_name(s) == name
    # meme prefixe apres troncature, sessions differentes : noms differents (hash)
    assert sk.k8s_job_name(long + "x") != sk.k8s_job_name(long + "y")


def test_agent_pod_gets_the_secret_and_verifier_pod_does_not(tmp_path):
    agent = _env(tmp_path, role="agent")
    assert agent.role == "agent"
    assert _container(agent)["envFrom"] == [{"secretRef": {"name": "run-secret"}}]
    verifier = _env(tmp_path, role="verifier", session="t__abc__verifier__trial")
    assert verifier.role == "verifier" and "envFrom" not in _container(verifier)


def test_role_falls_back_on_harbor_session_naming(tmp_path):
    assert _env(tmp_path, role=None, session="t__abc__verifier__trial").role == "verifier"
    assert _env(tmp_path, role=None, session="t__abc__env").role == "agent"


def test_manifest_mounts_writable_dirs_and_terminates_fast(tmp_path):
    m = _env(tmp_path, role="agent")._manifest()
    spec = m["spec"]["template"]["spec"]
    mounts = {v["mountPath"] for v in spec["containers"][0]["volumeMounts"]}
    assert mounts == set(sk.EMPTYDIR_MOUNTS)
    assert all("emptyDir" in v for v in spec["volumes"])
    # `sleep` ignore SIGTERM : sans delai court, le pod chevauche le suivant pendant 30 s
    assert spec["terminationGracePeriodSeconds"] <= 5
    labels = m["metadata"]["labels"]
    assert labels["app"] == "onyxia-agent-bench" and labels["bench/role"] == "agent"
    assert labels["bench/run-id"] == "run-1"


def test_exec_script_preserves_values_and_rejects_bad_names(tmp_path):
    script = sk.build_exec_script('printf "%s|%s" "$A" "$PWD"', env={"A": "it's $HOME `x`"},
                                  cwd=str(tmp_path))
    out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout
    assert out == f"it's $HOME `x`|{tmp_path}"
    with pytest.raises(ValueError):
        sk.build_exec_script("true", env={"A;rm": "x"}, cwd=None)


def test_no_secret_on_the_kubectl_command_line(tmp_path, monkeypatch):
    """Les valeurs d'env (dont les cles) passent par stdin, jamais par argv."""
    fake = tmp_path / "bin" / "kubectl"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$KUBECTL_ARGV"\ncat > "$KUBECTL_STDIN"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("KUBECTL_ARGV", str(tmp_path / "argv"))
    monkeypatch.setenv("KUBECTL_STDIN", str(tmp_path / "stdin"))
    env = _env(tmp_path, role="agent")
    env._pod_name = "pod-1"
    res = asyncio.run(env.exec("echo hi", env={"API_KEY": "s3cr3t-value"}))
    assert res.return_code == 0
    argv = (tmp_path / "argv").read_text()
    assert "s3cr3t-value" not in argv and "echo hi" not in argv
    assert "s3cr3t-value" in (tmp_path / "stdin").read_text()


@pytest.mark.skipif(shutil.which("setsid") is None, reason="setsid absent")
def test_remote_wrapper_and_group_kill_work_with_the_local_sh(tmp_path):
    """Le wrapper et l'arret tournent sous /bin/sh (dash dans l'image : `kill --` y est refuse)."""
    token = f"pytest{os.getpid()}"
    ok = subprocess.run(["sh", "-c", sk._REMOTE_WRAPPER, "bench-exec", token],
                        input="echo out; echo err >&2; exit 3", capture_output=True, text=True,
                        check=False)
    assert (ok.returncode, ok.stdout, ok.stderr) == (3, "out\n", "err\n")

    marker = f"sleep 47{os.getpid() % 1000:03d}"
    proc = subprocess.Popen(["sh", "-c", sk._REMOTE_WRAPPER, "bench-exec", token],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    proc.stdin.write(f"{marker}\n".encode())
    proc.stdin.close()
    time.sleep(1)
    subprocess.run(["sh", "-c", sk._REMOTE_KILL, "bench-kill", token], check=True, timeout=30)
    proc.wait(timeout=10)
    left = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True,
                          check=False).stdout
    assert left.strip() == ""
    assert not Path(f"/tmp/.bench-exec-{token}.pid").exists()
