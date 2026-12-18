"""Sandbox Harbor onyxia-k8s (bench/sandbox_k8s.py), hors cluster : manifeste, script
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

from bench import sandbox_k8s as sk
from bench.sandbox_k8s import OnyxiaK8sEnvironment

IMAGE = "example.org/image:tag"


SESSIONS = {"agent": "t__abc__env", "verifier": "t__abc__verifier__trial"}   # noms de Harbor


def _env(tmp_path: Path, *, role: str, session: str | None = None,
         **options) -> OnyxiaK8sEnvironment:
    """Sandbox d'un role : le role vient du nom de session (aucun marqueur dans la tache) ; essai
    dans le dossier du job « run 1 », comme `<jobs>/<job>/<essai>`."""
    trial = tmp_path / "run 1" / "t__abc"
    trial.mkdir(parents=True, exist_ok=True)
    env = OnyxiaK8sEnvironment(
        environment_dir=tmp_path, environment_name="t", session_id=session or SESSIONS[role],
        trial_paths=TrialPaths(trial),
        task_env_config=EnvironmentConfig(docker_image=IMAGE, workdir="/tmp/bench-cell"),
        namespace="ns", **options)
    assert env.role == role
    return env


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


def test_no_pod_mounts_a_secret(tmp_path):
    """Les cles de l'agent passent par l'env des exec (Harbor), jamais par le pod."""
    agent = _env(tmp_path, role="agent")
    verifier = _env(tmp_path, role="verifier", session="t__abc__verifier__trial")
    assert (agent.role, verifier.role) == ("agent", "verifier")
    for env in (agent, verifier):
        c = _container(env)
        assert "envFrom" not in c
        assert {e["name"] for e in c["env"]} == set(sk.GIT_IDENTITY_ENV)


def test_role_comes_from_harbor_session_naming():
    """Agent : `{trial}__env` ; verifier : `{trial}__verifier__{cle}`, tronque a 63 caracteres
    plus une empreinte au besoin (Trial._separate_verifier_session_id)."""
    assert sk.detect_role("t13_join_cog_epci__aB3dE9x__env") == "agent"
    assert sk.detect_role("t13_join_cog_epci__aB3dE9x__verifier__default") == "verifier"
    truncated = ("t28_eda_model_report_tres_long_nom_de_tache__aB3dE9x__verifier__f"[:53]
                 + "__1a2b3c4d")
    assert sk.detect_role(truncated) == "verifier"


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
    # run-id = dossier du job ; campagne = la sienne si donnee, sinon le job
    assert labels["bench/run-id"] == labels["bench/campaign"] == "run-1"
    labels = _env(tmp_path, role="agent", campaign="camp 2")._manifest()["metadata"]["labels"]
    assert (labels["bench/run-id"], labels["bench/campaign"]) == ("run-1", "camp-2")


@pytest.mark.parametrize("role, session", [("agent", "t__abc__env"),
                                           ("verifier", "t__abc__verifier__trial")])
def test_trial_pods_get_no_api_token_nor_service_variables(tmp_path, role, session):
    """L'agent a un shell : ni jeton du ServiceAccount, ni MLFLOW_*_PORT des Services du namespace."""
    spec = _env(tmp_path, role=role, session=session)._manifest()["spec"]["template"]["spec"]
    assert spec["automountServiceAccountToken"] is False
    assert spec["enableServiceLinks"] is False


def _resources_via_harbor(tmp_path: Path, *, task: dict | None = None, **job_env) -> dict:
    """Ressources du pod pour une tache (`cpus`, `memory_mb`) et l'`environment` d'un job
    (`override_*`, `*_enforcement_policy`), en passant par la fabrique de Harbor - comme un
    essai."""
    from harbor.environments.factory import EnvironmentFactory
    from harbor.models.trial.config import EnvironmentConfig as TrialEnvironmentConfig
    trial = tmp_path / "trial"
    trial.mkdir(exist_ok=True)
    env = EnvironmentFactory.create_environment_from_config(
        TrialEnvironmentConfig(import_path="bench.sandbox_k8s:OnyxiaK8sEnvironment",
                               kwargs={"namespace": "ns"}, **job_env),
        environment_dir=tmp_path, environment_name="t", session_id="t__abc__env",
        trial_paths=TrialPaths(trial),
        task_env_config=EnvironmentConfig(docker_image=IMAGE, workdir="/tmp/bench-cell",
                                          **(task or {})))
    return _container(env)["resources"]


def _res(cpu_req, mem_req, cpu_lim, mem_lim) -> dict:
    return {"requests": {"cpu": cpu_req, "memory": mem_req},
            "limits": {"cpu": cpu_lim, "memory": mem_lim}}


@pytest.mark.parametrize("task, job_env, expected", [
    # sans valeur : 2Gi demandes, 8Gi de plafond (16Gi n'evitait pas les OOM d'opencode 1.18.29,
    # phase 6, et surchargeait les noeuds)
    (None, {}, _res("500m", "2Gi", "2", "8Gi")),
    # valeur de la tache = plafond ; la requete reste le plancher (Burstable)
    ({"cpus": 4, "memory_mb": 16384}, {}, _res("500m", "2Gi", "4", "16384Mi")),
    # petit plafond de tache : le plancher y est ramene
    ({"cpus": 0.25, "memory_mb": 1024}, {}, _res("250m", "1024Mi", "250m", "1024Mi")),
    # override du job (--override-cpus / --override-memory-mb) : prime sur la tache
    ({"cpus": 4, "memory_mb": 16384}, {"override_cpus": 1.5, "override_memory_mb": 12288},
     _res("500m", "2Gi", "1500m", "12288Mi")),
    # `harbor run --memory request` : la valeur est la requete, le plafond monte jusqu'a elle
    ({"memory_mb": 12288}, {"memory_enforcement_policy": "request"},
     _res("500m", "12288Mi", "2", "12288Mi")),
    # `--cpus guarantee --memory guarantee` : requete = plafond = valeur (Guaranteed)
    ({"cpus": 2, "memory_mb": 4096},
     {"cpu_enforcement_policy": "guarantee", "memory_enforcement_policy": "guarantee"},
     _res("2", "4096Mi", "2", "4096Mi")),
    # `ignore` : valeurs de la tache ignorees
    ({"cpus": 4, "memory_mb": 16384},
     {"cpu_enforcement_policy": "ignore", "memory_enforcement_policy": "ignore"},
     _res("500m", "2Gi", "2", "8Gi")),
], ids=["default", "task", "small-task", "override", "request", "guarantee", "ignore"])
def test_resources_follow_harbor_policy_with_a_request_floor(tmp_path, task, job_env, expected):
    assert _resources_via_harbor(tmp_path, task=task, **job_env) == expected


def test_quantity_helpers():
    assert [sk.cpu_millis(q) for q in ("500m", "2", "1.5")] == [500, 2000, 1500]
    assert sk.mem_bytes("2Gi") == sk.mem_bytes("2048Mi") == 2 * 2**30
    assert [sk.cpu_quantity(c) for c in (0.5, 2, 1.25)] == ["500m", "2", "1250m"]
    with pytest.raises(ValueError):
        sk.mem_bytes("8G;")


@pytest.mark.parametrize("role, session", [("agent", "t__abc__env"),
                                           ("verifier", "t__abc__verifier__trial")])
def test_image_option_overrides_the_task_image_everywhere(tmp_path, role, session, monkeypatch):
    """`image` (bench job --trial-image) remplace l'image du task.toml pour les deux pods, et
    c'est elle que le verifier enregistre (BENCH_IMAGE). L'agent ne voit pas le nom de l'image :
    il menait au depot public, et a ses graders."""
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
    assert (other in script) is (role == "verifier") and IMAGE not in script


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

    def calls() -> list[tuple[list[str], bytes | None]]:
        out = []
        for i in range(len(list(log.glob("*.argv")))):
            stdin = log / f"{i}.stdin"
            out.append(((log / f"{i}.argv").read_text().splitlines(),
                        stdin.read_bytes() if stdin.exists() else None))
        return out
    return calls


def test_agent_keys_reach_only_the_agent_exec_by_stdin(tmp_path, fake_kubectl):
    """Harbor injecte `agents[].env` par `scoped_exec_env` autour de l'agent (setup + run) : la
    cle part dans le script sur stdin, jamais en argv ni dans le manifeste du pod ; hors de ce
    bloc (verifier, artefacts), aucun exec ne la porte."""
    key = "sk-fake-k8s-key-0123456789"
    env = _env(tmp_path, role="agent")
    env._pod_name = "pod-1"
    with env.scoped_exec_env({"OPENCODE_ONYXIA_API_KEY": key}):
        asyncio.run(env.exec("opencode run x"))
    asyncio.run(env.exec("tar -czf - /logs"))
    (argv1, stdin1), (argv2, stdin2) = fake_kubectl()
    assert f"OPENCODE_ONYXIA_API_KEY={key}" in stdin1.decode().splitlines()
    assert key not in " ".join(argv1 + argv2) and key.encode() not in stdin2
    assert key not in __import__("json").dumps(env._manifest())


def test_preflight_checks_rights_and_deletes_nothing(fake_kubectl):
    OnyxiaK8sEnvironment.preflight({"namespace": "ns"})
    calls = [argv for argv, _ in fake_kubectl()]
    checked = {(a[2], a[3], *[x for x in a[4:] if x.startswith("--subresource")])
               for a in calls if a[:2] == ["auth", "can-i"]}
    # sous-ressource par --subresource : `pods/exec` voudrait dire « le pod nomme exec »
    assert checked == {("create", "jobs"), ("delete", "jobs"),
                       ("create", "pods", "--subresource=exec")}
    assert all(a[:2] == ["auth", "can-i"] for a in calls)     # aucun menage, aucun autre appel


def test_verifier_receives_exactly_the_bench_lib(tmp_path, fake_kubectl):
    import io
    import tarfile

    from bench.core.benchlib import lib_files
    env = _env(tmp_path, role="verifier", session="t__abc__verifier__trial")
    env._pod_name = "pod-1"
    asyncio.run(env._upload_bench_lib())
    (argv, stdin), = fake_kubectl()
    assert argv[-1] == "mkdir -p /opt/bench-lib && tar -C /opt/bench-lib -xzf -"
    with tarfile.open(fileobj=io.BytesIO(stdin), mode="r:gz") as tf:
        files = sorted(m.name for m in tf.getmembers() if m.isfile())
    assert files == sorted(rel for _, rel in lib_files())


@pytest.mark.parametrize("role, session", [("agent", "t__abc__env"),
                                           ("verifier", "t__abc__verifier__trial")])
def test_exec_exports_the_bench_paths(tmp_path, fake_kubectl, role, session):
    env = _env(tmp_path, role=role, session=session)
    env._pod_name = "pod-1"
    asyncio.run(env.exec("true"))
    (_, stdin), = fake_kubectl()
    lines = stdin.decode().splitlines()
    for line in ("BENCH_WORKDIR=/tmp/bench-cell", "BENCH_LOGS_DIR=/logs",
                 "BENCH_LIB=/opt/bench-lib", f"BENCH_SANDBOX_ROLE={role}"):
        assert line in lines
    assert (f"BENCH_IMAGE={IMAGE}" in lines) is (role == "verifier")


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
    report = env.trial_paths.trial_dir / "k8s_failure__agent.txt"
    assert not report.exists()
    current["pod"] = pod({"reason": "OOMKilled", "exitCode": 137,
                          "finishedAt": "2026-12-16T13:23:51Z"})
    asyncio.run(env._record_container_death())
    text = report.read_text()
    assert "reason=OOMKilled exitCode=137" in text and "node=boss15" in text
    assert "qos=Burstable" in text
    assert calls[0][:4] == ["kubectl", "get", "pod", "pod-1"]
