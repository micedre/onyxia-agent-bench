"""Sandbox Harbor sur un Kubernetes « nu » (Onyxia) : un Job par sandbox, pilote par `kubectl`.

Harbor 0.28 n'a pas de sandbox Kubernetes generique (gke exige gcloud + Artifact Registry, ack
exige OpenKruise, openshift exige `oc`). Celui-ci reprend la mecanique eprouvee de bench/k8s.py :
Job dont le conteneur ne fait que `sleep`, commandes par `kubectl exec`, transferts par tar.

Deux roles, distingues par `BENCH_SANDBOX_ROLE` dans l'env de l'environnement de la tache
(`[verifier.environment].env` pour le verifier) :

* agent : le Secret du run (cles de l'agent) est monte via `envFrom`, et le workspace initial
  (fixtures commitees + fichiers non suivis, bench/workspace.py) est pousse dans `workdir` ;
* verifier : ni Secret ni workspace initial - Harbor y restaure les artefacts collectes.

Points d'attention (cf. docs/harbor-rewrite-plan.md) :

* Harbor lance certaines operations avec `user="root"` (rm des fichiers de recompense, chmod,
  tar des artefacts). Les pods Onyxia tournent en uid 1000 sans sudo : on execute tout sous
  l'utilisateur de l'image, et /logs, /tests, /solution, /opt/bench-lib sont des emptyDir
  (inscriptibles par tous) pour que ces operations reussissent quand meme.
* Aucun secret en ligne de commande : l'env de `exec()` et la commande passent par stdin.
* Annulation (timeout agent) : le processus distant est tue par groupe de processus.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import re
import secrets
import shlex
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

from harbor.environments.base import BaseEnvironment, ExecResult
from harbor.environments.capabilities import (
    EnvironmentCapabilities,
    EnvironmentResourceCapabilities,
)
from harbor.environments.options import EnvironmentOptions
from harbor.trial.errors import EnvironmentStartTimeoutError
from pydantic import Field

from bench import k8s
from bench.cellenv import GIT_IDENTITY_ENV
from bench.workspace import build_initial_workspace

ROLE_ENV = "BENCH_SANDBOX_ROLE"
ROLE_AGENT = "agent"
ROLE_VERIFIER = "verifier"
LABEL_ROLE = "bench/role"
LABEL_SESSION = "bench/session"

# Dossiers que Harbor (ou nos scripts) ecrit hors du workspace : emptyDir monte a cet endroit.
EMPTYDIR_MOUNTS = ("/logs", "/tests", "/solution", "/opt/bench-lib")

_SA_NAMESPACE_FILE = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")


class OnyxiaK8sOptions(EnvironmentOptions):
    """Options (`--ek cle=valeur` ou `environment.kwargs` du job)."""

    namespace: str | None = Field(
        default=None, description="Namespace k8s (defaut : celui du compte de service).")
    secret_name: str | None = Field(
        default=None,
        description="Secret monte via envFrom sur les pods AGENT uniquement (cles de l'agent).")
    run_id: str = Field(default="harbor", description="Valeur du label bench/run-id.")
    ready_timeout_sec: int = Field(default=180, description="Attente max du pod Ready.")
    max_lifetime_sec: int = Field(
        default=4 * 3600, description="Duree de vie max du pod (sleep + activeDeadlineSeconds).")
    cpu_request: str = "500m"
    mem_request: str = "1Gi"
    cpu_limit: str = "2"
    mem_limit: str = "4Gi"


def detect_namespace(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    try:
        return _SA_NAMESPACE_FILE.read_text().strip() or None
    except OSError:
        return None


def k8s_job_name(session_id: str) -> str:
    """Nom DNS-1123 (<= 52 car., le controleur Job suffixe le nom du pod) et stable pour une
    session donnee ; le hash evite les collisions apres troncature."""
    digest = hashlib.sha256(session_id.encode()).hexdigest()[:8]
    base = re.sub(r"[^a-z0-9-]+", "-", session_id.lower()).strip("-")
    return f"hb-{base[:39].rstrip('-')}-{digest}"


def build_exec_script(command: str, *, env: dict[str, str] | None, cwd: str | None) -> str:
    """Script shell envoye par stdin a `kubectl exec` (jamais en argument)."""
    lines = ["set -a"]
    for key, value in (env or {}).items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"nom de variable d'environnement invalide : {key!r}")
        lines.append(f"{key}={shlex.quote(value)}")
    lines.append("set +a")
    if cwd:
        lines.append(f"cd {shlex.quote(cwd)} || exit 1")
    lines.append(command)
    return "\n".join(lines) + "\n"


# Wrapper distant (texte fixe ; $1 = jeton aleatoire de l'exec, sans donnee) : recopie le script
# recu sur stdin dans un fichier prive, l'execute dans son propre groupe de processus (pour pouvoir
# le tuer en bloc), stdin ferme.
_REMOTE_WRAPPER = (
    'umask 077; f="/tmp/.bench-exec-$1"; cat > "$f"; '
    'setsid sh "$f" </dev/null & pid=$!; echo "$pid" > "$f.pid"; '
    'wait "$pid"; rc=$?; rm -f "$f" "$f.pid"; exit "$rc"'
)
# /bin/sh de l'image = dash : son `kill` refuse `--`, d'ou `kill -TERM -<pgid>` (constate en
# phase 0). Reessaie si le fichier pid n'est pas encore ecrit (annulation tres precoce).
_REMOTE_KILL = (
    'p="/tmp/.bench-exec-$1.pid"; i=0; '
    'while [ ! -s "$p" ] && [ -e "/tmp/.bench-exec-$1" ] && [ $i -lt 5 ]; do sleep 1; i=$((i+1)); done; '
    '[ -s "$p" ] || exit 0; g=$(cat "$p"); '
    'kill -TERM "-$g" 2>/dev/null; sleep 2; kill -KILL "-$g" 2>/dev/null; exit 0'
)


class OnyxiaK8sEnvironment(BaseEnvironment):
    options_model = OnyxiaK8sOptions

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        opts: OnyxiaK8sOptions = self.options  # type: ignore[assignment]
        self._opts = opts
        self._namespace = detect_namespace(opts.namespace)
        if not self._namespace:
            raise ValueError("namespace k8s introuvable : passer --ek namespace=<ns>")
        self._job_name = k8s_job_name(self.session_id)
        self._pod_name: str | None = None
        role = (self.task_env_config.env or {}).get(ROLE_ENV)
        if role not in (ROLE_AGENT, ROLE_VERIFIER):
            # Repli : Harbor nomme la session du verifier `{trial}__verifier__{cle}`.
            role = ROLE_VERIFIER if "__verifier__" in self.session_id else ROLE_AGENT
        self.role = role

    # ------------------------------------------------------------------ Harbor metadata
    @staticmethod
    def type() -> str:
        return "onyxia-k8s"

    @property
    def capabilities(self) -> EnvironmentCapabilities:
        return EnvironmentCapabilities()

    @classmethod
    def resource_capabilities(cls) -> EnvironmentResourceCapabilities:
        return EnvironmentResourceCapabilities()

    def _validate_definition(self):
        if not self.task_env_config.docker_image:
            raise ValueError("onyxia-k8s exige [environment].docker_image (pas de build d'image)")

    @classmethod
    def preflight(cls, kwargs: dict[str, Any] | None = None) -> None:
        super().preflight(kwargs)
        if not shutil.which("kubectl"):
            raise SystemExit("kubectl introuvable dans le PATH")
        opts = cls.parse_options(kwargs)
        ns = detect_namespace(getattr(opts, "namespace", None))
        if not ns:
            raise SystemExit("namespace k8s introuvable : passer --ek namespace=<ns>")
        for verb, res in (("create", "jobs"), ("delete", "jobs"), ("create", "pods/exec")):
            r = subprocess.run(["kubectl", "auth", "can-i", verb, res, "-n", ns],
                               capture_output=True, text=True, timeout=20, check=False)
            if r.stdout.strip() != "yes":
                raise SystemExit(f"droits k8s insuffisants : `kubectl auth can-i {verb} {res}` "
                                 f"-> {r.stdout.strip() or r.stderr.strip()}")

    # ------------------------------------------------------------------ cycle de vie
    def _manifest(self) -> dict:
        opts = self._opts
        labels = {
            k8s.LABEL_APP: k8s.APP_VALUE,
            k8s.LABEL_RUN_ID: k8s.sanitize_label(opts.run_id),
            LABEL_ROLE: self.role,
            LABEL_SESSION: k8s.sanitize_label(self.session_id),
            "bench/task": k8s.sanitize_label(self.environment_name),
        }
        container: dict[str, Any] = {
            "name": "cell",
            "image": self.task_env_config.docker_image,
            "command": ["sleep", str(opts.max_lifetime_sec)],
            "env": [{"name": k, "value": v} for k, v in GIT_IDENTITY_ENV.items()],
            "resources": {
                "requests": {"cpu": opts.cpu_request, "memory": opts.mem_request},
                "limits": {"cpu": opts.cpu_limit, "memory": opts.mem_limit},
            },
            "volumeMounts": [{"name": self._volume_name(p), "mountPath": p}
                             for p in EMPTYDIR_MOUNTS],
        }
        if self.role == ROLE_AGENT and opts.secret_name:
            container["envFrom"] = [{"secretRef": {"name": opts.secret_name}}]
        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": self._job_name, "namespace": self._namespace,
                         "labels": labels},
            "spec": {
                "backoffLimit": 0,
                "activeDeadlineSeconds": opts.max_lifetime_sec,
                "ttlSecondsAfterFinished": 120,
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "restartPolicy": "Never",
                        # PID 1 = `sleep`, qui ignore SIGTERM : sans cela le pod reste 30 s en
                        # Terminating et chevauche le pod suivant (constate en phase 0).
                        "terminationGracePeriodSeconds": 1,
                        "containers": [container],
                        "volumes": [{"name": self._volume_name(p), "emptyDir": {}}
                                    for p in EMPTYDIR_MOUNTS],
                    },
                },
            },
        }

    @staticmethod
    def _volume_name(path: str) -> str:
        return "bench" + re.sub(r"[^a-z0-9]+", "-", path.lower()).rstrip("-")

    def _failure_report_path(self) -> Path:
        return self.trial_paths.trial_dir / f"k8s_failure__{self.role}.txt"

    async def _delete_job(self, timeout_sec: int = 90) -> None:
        """Supprime le Job ET attend la disparition de ses pods (cascade foreground) : avec la
        cascade par defaut, `--wait` ne porte que sur l'objet Job et le pod lui survit."""
        argv = ["kubectl", "delete", "job", self._job_name, "-n", self._namespace,
                "--ignore-not-found=true", "--cascade=foreground", "--wait=true",
                f"--timeout={timeout_sec}s"]
        try:
            rc, _, err = await self._run(argv, timeout_sec=timeout_sec + 15)
            if rc != 0:
                self.logger.warning(f"suppression du Job {self._job_name} : "
                                    f"{err.decode(errors='replace').strip()}")
        except TimeoutError:
            self.logger.warning(f"suppression du Job {self._job_name} : delai depasse "
                                "(activeDeadlineSeconds/TTL prennent le relais)")

    async def start(self, force_build: bool) -> None:
        await self._delete_job(timeout_sec=60)
        try:
            await asyncio.to_thread(k8s.kubectl_apply, self._manifest())
        except RuntimeError as e:
            raise EnvironmentStartTimeoutError(f"creation du Job k8s echouee : {e}") from e
        try:
            self._pod_name = await asyncio.to_thread(
                k8s.wait_pod_ready, self._job_name, self._namespace,
                self._opts.ready_timeout_sec)
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            # Diagnostic AVANT suppression (describe/events disparaissent avec le Job).
            try:
                diag = await asyncio.to_thread(k8s.diagnose_job, self._job_name, self._namespace)
                self._failure_report_path().write_text(
                    f"job={self._job_name} : pod jamais pret : {e}\n\n{diag}\n", encoding="utf-8")
            except Exception as de:  # noqa: BLE001 - diagnostic best-effort
                self.logger.warning(f"diagnostic k8s impossible : {de!r}")
            await self.stop(delete=True)
            raise EnvironmentStartTimeoutError(f"pod jamais pret : {e}") from e
        workdir = self.task_env_config.workdir
        if not workdir:
            raise ValueError("onyxia-k8s exige [environment].workdir (workspace de la cellule)")
        # Comme le WORKDIR d'une image Docker : le dossier existe des le depart, dans les deux
        # roles (exec() s'y place par defaut). Idem pour les dossiers de logs conventionnels de
        # Harbor (sinon l'artefact conventionnel /logs/artifacts est note « failed »).
        dirs = [workdir, "/logs/agent", "/logs/verifier", "/logs/artifacts"]
        res = await self.exec("mkdir -p " + " ".join(shlex.quote(d) for d in dirs), cwd="/")
        if res.return_code != 0:
            raise RuntimeError(f"creation de {workdir} impossible : {res.stderr}")
        if self.role == ROLE_AGENT:
            await self._seed_workspace(workdir)

    async def _seed_workspace(self, workdir: str) -> None:
        with tempfile.TemporaryDirectory(prefix="bench-seed-") as tmp:
            ws = await asyncio.to_thread(build_initial_workspace, self.environment_dir,
                                         Path(tmp) / "ws")
            await self.upload_dir(ws, workdir)

    async def stop(self, delete: bool):
        if not delete:
            return
        await self._delete_job()

    # ------------------------------------------------------------------ exec
    def _exec_argv(self, *remote: str, stdin: bool = True) -> list[str]:
        if not self._pod_name:
            raise RuntimeError("sandbox non demarre (pas de pod)")
        argv = ["kubectl", "exec"]
        if stdin:
            argv.append("-i")
        return [*argv, self._pod_name, "-n", self._namespace, "-c", "cell", "--", *remote]

    async def _run(self, argv: list[str], *, stdin: bytes | None = None,
                   timeout_sec: float | None = None) -> tuple[int, bytes, bytes]:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(stdin), timeout=timeout_sec)
        except BaseException:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            raise
        return proc.returncode if proc.returncode is not None else -1, out, err

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        user: str | int | None = None,
    ) -> ExecResult:
        # `user` ignore : pod mono-utilisateur (uid de l'image), cf. docstring du module.
        merged_env = self._merge_env(env)
        script = build_exec_script(command, env=merged_env,
                                   cwd=cwd or self.task_env_config.workdir)
        token = secrets.token_hex(8)
        argv = self._exec_argv("sh", "-c", _REMOTE_WRAPPER, "bench-exec", token)
        try:
            rc, out, err = await self._run(argv, stdin=script.encode(), timeout_sec=timeout_sec)
        except (TimeoutError, asyncio.CancelledError):
            await self._kill_remote_exec(token)
            raise
        return ExecResult(stdout=out.decode(errors="replace"),
                          stderr=err.decode(errors="replace"), return_code=rc)

    async def _kill_remote_exec(self, token: str) -> None:
        """Tue le groupe de processus d'un exec() (arreter `kubectl exec` cote client ne tue
        pas le processus distant). Protege de l'annulation en cours."""
        if not self._pod_name:
            return
        argv = self._exec_argv("sh", "-c", _REMOTE_KILL, "bench-kill", token, stdin=False)
        try:
            await asyncio.shield(self._run(argv, timeout_sec=30))
        except Exception as e:  # noqa: BLE001 - best-effort : le pod sera supprime de toute facon
            self.logger.warning(f"arret du processus distant impossible : {e!r}")

    # ------------------------------------------------------------------ transferts
    async def upload_file(self, source_path: Path | str, target_path: str):
        data = Path(source_path).read_bytes()
        target = shlex.quote(target_path)
        parent = shlex.quote(str(PurePosixPath(target_path).parent))
        rc, _, err = await self._run(
            self._exec_argv("sh", "-c", f"mkdir -p {parent} && cat > {target}"),
            stdin=data, timeout_sec=300)
        if rc != 0:
            raise RuntimeError(f"upload_file {target_path} : {err.decode(errors='replace')}")

    async def upload_dir(self, source_dir: Path | str, target_dir: str):
        buf = io.BytesIO()
        src = Path(source_dir)

        def _pack() -> bytes:
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                for child in sorted(src.iterdir()):
                    tf.add(child, arcname=child.name)
            return buf.getvalue()

        payload = await asyncio.to_thread(_pack)
        target = shlex.quote(target_dir)
        rc, _, err = await self._run(
            self._exec_argv("sh", "-c", f"mkdir -p {target} && tar -C {target} -xzf -"),
            stdin=payload, timeout_sec=600)
        if rc != 0:
            raise RuntimeError(f"upload_dir {target_dir} : {err.decode(errors='replace')}")

    async def download_file(self, source_path: str, target_path: Path | str):
        rc, out, err = await self._run(
            self._exec_argv("cat", "--", source_path, stdin=False), timeout_sec=600)
        if rc != 0:
            raise RuntimeError(f"download_file {source_path} : {err.decode(errors='replace')}")
        target = Path(target_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(out)

    async def download_dir(self, source_dir: str, target_dir: Path | str):
        rc, out, err = await self._run(
            self._exec_argv("tar", "-C", source_dir, "-czf", "-", ".", stdin=False),
            timeout_sec=600)
        if rc != 0:
            raise RuntimeError(f"download_dir {source_dir} : {err.decode(errors='replace')}")
        target = Path(target_dir)
        target.mkdir(parents=True, exist_ok=True)

        def _extract():
            with tarfile.open(fileobj=io.BytesIO(out), mode="r:gz") as tf:
                tf.extractall(target, filter="data")

        await asyncio.to_thread(_extract)

