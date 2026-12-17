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
         secret: str | None = "run-secret", **options) -> OnyxiaK8sEnvironment:
    trial = tmp_path / "trial"
    trial.mkdir(exist_ok=True)
    env_vars = {sk.ROLE_ENV: role} if role else {}
    return OnyxiaK8sEnvironment(
        environment_dir=tmp_path, environment_name="t", session_id=session,
        trial_paths=TrialPaths(trial),
        task_env_config=EnvironmentConfig(docker_image=IMAGE, workdir="/tmp/bench-cell",
                                          env=env_vars),
        namespace="ns", secret_name=secret, run_id="run 1", **options)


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


@pytest.mark.parametrize("role, session", [("agent", "t__abc__env"),
                                           ("verifier", "t__abc__verifier__trial")])
def test_trial_pods_get_no_api_token_nor_service_variables(tmp_path, role, session):
    """L'agent a un shell : ni jeton du ServiceAccount, ni MLFLOW_*_PORT des Services du namespace."""
    spec = _env(tmp_path, role=role, session=session)._manifest()["spec"]["template"]["spec"]
    assert spec["automountServiceAccountToken"] is False
    assert spec["enableServiceLinks"] is False


def test_default_resources_are_2gi_requested_8gi_limit(tmp_path):
    """8Gi : 16Gi n'evitait pas les OOM d'opencode 1.18.29 (phase 6) et surchargeait les noeuds."""
    res = _container(_env(tmp_path, role="agent"))["resources"]
    assert res == {"requests": {"cpu": "500m", "memory": "2Gi"},
                   "limits": {"cpu": "2", "memory": "8Gi"}}


@pytest.mark.parametrize("role, session", [("agent", "t__abc__env"),
                                           ("verifier", "t__abc__verifier__trial")])
def test_image_option_overrides_the_task_image_everywhere(tmp_path, role, session, monkeypatch):
    """`image` (bench job --trial-image) remplace l'image du task.toml pour les deux pods, et
    c'est elle que le verifier enregistre (BENCH_IMAGE)."""
    assert _container(_env(tmp_path, role=role, session=session))["image"] == IMAGE
    other = "example.org/autre:2"
    env = _env(tmp_path, role=role, session=session, image=other)
    assert _container(env)["image"] == other and env.image == other
    fake = tmp_path / "bin" / "kubectl"
    fake.parent.mkdir(exist_ok=True)
    fake.write_text('#!/bin/sh\ncat > "$KUBECTL_STDIN"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("KUBECTL_STDIN", str(tmp_path / "stdin"))
    env._pod_name = "pod-1"
    assert asyncio.run(env.exec("true")).return_code == 0
    script = (tmp_path / "stdin").read_text()
    assert other in script and IMAGE not in script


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


# ---------------------------------------------------------------- phase 2 : Secret, lib, preflight
@pytest.fixture
def fake_kubectl(tmp_path, monkeypatch):
    """kubectl factice : chaque appel laisse <n>.argv (et <n>.stdin pour apply/exec) dans un
    dossier ; `auth can-i` repond yes. Renvoie une fonction qui liste les appels."""
    log = tmp_path / "kubectl-log"
    log.mkdir()
    fake = tmp_path / "bin" / "kubectl"
    fake.parent.mkdir()
    fake.write_text(
        '#!/bin/sh\n'
        'n=$(ls "$KLOG" | grep -c argv)\n'
        'printf "%s\\n" "$@" > "$KLOG/$n.argv"\n'
        'case "$1" in\n'
        '  auth) echo yes ;;\n'
        '  apply|exec) cat > "$KLOG/$n.stdin" ;;\n'
        'esac\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("KLOG", str(log))
    monkeypatch.setattr(sk, "_SECRETS_READY", set())

    def calls() -> list[tuple[list[str], bytes | None]]:
        out = []
        for i in range(len(list(log.glob("*.argv")))):
            stdin = log / f"{i}.stdin"
            out.append(((log / f"{i}.argv").read_text().splitlines(),
                        stdin.read_bytes() if stdin.exists() else None))
        return out
    return calls


def _opts(**kw) -> sk.OnyxiaK8sOptions:
    return sk.OnyxiaK8sOptions(namespace="ns", run_id="run 1", **kw)


def test_secret_is_created_once_from_named_env_vars(fake_kubectl):
    environ = {"OPENCODE_ONYXIA_BASE_URL": "https://llm.example", "OPENCODE_ONYXIA_API_KEY": "k-123"}
    opts = _opts(secret_keys=list(environ))
    assert sk.ensure_secret("ns", opts, environ) == "bench-run-1-agent"
    assert sk.ensure_secret("ns", opts, environ) == "bench-run-1-agent"   # deja cree
    calls = fake_kubectl()
    assert len(calls) == 1
    argv, stdin = calls[0]
    assert argv == ["apply", "-f", "-"]
    manifest = __import__("json").loads(stdin)
    assert manifest["kind"] == "Secret" and manifest["stringData"] == environ
    assert manifest["metadata"]["labels"]["bench/run-id"] == "run-1"
    assert manifest["metadata"]["labels"]["bench/campaign"] == "run-1"     # defaut : run_id
    assert "k-123" not in " ".join(argv)


def test_secret_keys_are_allowlisted_and_never_echoed(fake_kubectl):
    with pytest.raises(ValueError) as e:
        sk.ensure_secret("ns", _opts(secret_keys=["MLFLOW_TRACKING_PASSWORD"]),
                         {"MLFLOW_TRACKING_PASSWORD": "pw-value"})
    assert "MLFLOW_TRACKING_PASSWORD" in str(e.value) and "pw-value" not in str(e.value)
    with pytest.raises(ValueError, match="absentes.*OPENCODE_ONYXIA_API_KEY"):
        sk.ensure_secret("ns", _opts(secret_keys=["OPENCODE_ONYXIA_API_KEY"]), {})
    assert fake_kubectl() == []


def test_agent_pod_mounts_the_derived_secret_name(tmp_path):
    trial = tmp_path / "trial"
    trial.mkdir()
    env = OnyxiaK8sEnvironment(
        environment_dir=tmp_path, environment_name="t", session_id="t__abc__env",
        trial_paths=TrialPaths(trial),
        task_env_config=EnvironmentConfig(docker_image=IMAGE, workdir="/tmp/bench-cell",
                                          env={sk.ROLE_ENV: "agent"}),
        namespace="ns", run_id="run 1", secret_keys=["OPENCODE_ONYXIA_API_KEY"])
    assert _container(env)["envFrom"] == [{"secretRef": {"name": "bench-run-1-agent"}}]


def test_delete_secret(fake_kubectl):
    sk._SECRETS_READY.add(("ns", "bench-run-1-agent"))
    sk.delete_secret("ns", "bench-run-1-agent")
    (argv, _), = fake_kubectl()
    assert argv[:5] == ["delete", "secret", "bench-run-1-agent", "-n", "ns"]
    assert ("ns", "bench-run-1-agent") not in sk._SECRETS_READY


def test_preflight_checks_rights_keys_and_sweeps_only_this_run(fake_kubectl, monkeypatch):
    monkeypatch.setenv("OPENCODE_ONYXIA_API_KEY", "k-123")
    OnyxiaK8sEnvironment.preflight({"namespace": "ns", "run_id": "run 1",
                                    "secret_keys": ["OPENCODE_ONYXIA_API_KEY"]})
    calls = [argv for argv, _ in fake_kubectl()]
    checked = {(a[2], a[3], *[x for x in a[4:] if x.startswith("--subresource")])
               for a in calls if a[:2] == ["auth", "can-i"]}
    # sous-ressource par --subresource : `pods/exec` voudrait dire « le pod nomme exec »
    assert checked == {("create", "jobs"), ("delete", "jobs"),
                       ("create", "pods", "--subresource=exec"),
                       ("create", "secrets"), ("delete", "secrets")}
    (sweep,) = [a for a in calls if a[:2] == ["delete", "jobs"]]
    selector = sweep[sweep.index("-l") + 1]
    # jamais un menage global : seulement les Jobs de CE sandbox (bench/role) pour CE run
    assert selector == "app=onyxia-agent-bench,bench/run-id=run-1,bench/role"
    assert "k-123" not in "".join(" ".join(a) for a in calls)
    monkeypatch.delenv("OPENCODE_ONYXIA_API_KEY")
    with pytest.raises(SystemExit, match="OPENCODE_ONYXIA_API_KEY"):
        OnyxiaK8sEnvironment.preflight({"namespace": "ns",
                                        "secret_keys": ["OPENCODE_ONYXIA_API_KEY"]})


def test_verifier_receives_exactly_the_bench_lib(tmp_path, fake_kubectl):
    import io
    import tarfile

    from bench.harbor.benchlib import BENCH_LIB_FILES
    env = _env(tmp_path, role="verifier", session="t__abc__verifier__trial")
    env._pod_name = "pod-1"
    asyncio.run(env._upload_bench_lib())
    (argv, stdin), = fake_kubectl()
    assert argv[-1] == "mkdir -p /opt/bench-lib && tar -C /opt/bench-lib -xzf -"
    with tarfile.open(fileobj=io.BytesIO(stdin), mode="r:gz") as tf:
        files = sorted(m.name for m in tf.getmembers() if m.isfile())
    assert files == sorted(BENCH_LIB_FILES)


def test_exec_exports_the_bench_paths(tmp_path, fake_kubectl):
    env = _env(tmp_path, role="agent")
    env._pod_name = "pod-1"
    asyncio.run(env.exec("true"))
    (_, stdin), = fake_kubectl()
    script = stdin.decode()
    for line in ("BENCH_WORKDIR=/tmp/bench-cell", "BENCH_LOGS_DIR=/logs",
                 "BENCH_LIB=/opt/bench-lib", "BENCH_SANDBOX_ROLE=agent"):
        assert line in script.splitlines()


def test_container_death_is_recorded_before_deletion(tmp_path):
    """Pod agent tue en cours d'essai : la raison donnee par Kubernetes (OOMKilled...) est
    gardee dans k8s_failure__agent.txt avant la suppression du Job. Rien pour un pod sain."""
    import json as _json
    env = _env(tmp_path, role="agent")
    env._pod_name = "pod-1"
    calls = []

    def pod(terminated):
        state = {"terminated": terminated} if terminated else {"running": {}}
        return _json.dumps({"spec": {"nodeName": "boss15"}, "status": {
            "phase": "Failed" if terminated else "Running", "qosClass": "Burstable",
            "containerStatuses": [{"name": "cell", "state": state}]}}).encode()

    async def fake_run(argv, **kw):
        calls.append(argv)
        return 0, current["pod"], b""
    env._run = fake_run
    current = {"pod": pod(None)}
    asyncio.run(env._record_container_death())
    assert not (tmp_path / "trial" / "k8s_failure__agent.txt").exists()
    current["pod"] = pod({"reason": "OOMKilled", "exitCode": 137,
                          "finishedAt": "2026-12-16T13:23:51Z"})
    asyncio.run(env._record_container_death())
    text = (tmp_path / "trial" / "k8s_failure__agent.txt").read_text()
    assert "reason=OOMKilled exitCode=137" in text and "node=boss15" in text
    assert "qos=Burstable" in text
    assert calls[0][:4] == ["kubectl", "get", "pod", "pod-1"]
