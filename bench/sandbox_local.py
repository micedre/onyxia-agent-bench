"""Sandbox Harbor LOCAL, pour le developpement : processus de l'hote, arborescence par session.

PAS une frontiere d'isolation : l'agent tourne avec les droits de l'utilisateur et peut sortir de
son arborescence par chemin absolu (comme l'ancien `--isolation process`). Pour mettre au point
une tache, un grader, un agent ou une config de job sans cluster ; les vrais runs passent par
onyxia-k8s (bench/sandbox_k8s.py).

Chaque session a sa racine temporaire, qui joue le role du systeme de fichiers du pod pour les
prefixes que Harbor et le banc utilisent :

    /tmp  /logs  /tests  /solution  /runtime  /opt/bench-lib  /installed-agent
                                              ->   <racine>/tmp, <racine>/logs...

* les operations de fichiers de Harbor (upload, download, dossiers a vider, tests de chemin) sont
  faites directement sur cette arborescence ; vider/supprimer un chemin hors racine est refuse ;
* `exec()` reecrit ces prefixes dans la commande, le cwd et les valeurs d'env (frontiere de
  jeton : `/var/tmp` ou `/x/logs` ne sont pas touches). Le CONTENU des scripts n'est pas reecrit :
  agents et test.sh utilisent `$BENCH_WORKDIR`, `$BENCH_LOGS_DIR`, `$BENCH_LIB` ;
* l'environnement de l'hote est reduit a une liste blanche (HOME pointe dans la racine : ni la
  config opencode/Claude de l'utilisateur ni ses identifiants ne fuient dans la cellule) ; les
  cles de l'agent arrivent par Harbor (`agents[].env` du job), dans les seuls exec de l'agent ;
* chaque `exec()` tourne dans son groupe de processus, tue en bloc a l'expiration, a
  l'annulation et a l'arret du sandbox ;
* reseau : les taches demandent `no-network` / `allowlist` (cf. sandbox_k8s). Ce sandbox declare
  ces capacites pour que Harbor les accepte, mais NE FILTRE RIEN : un avertissement par processus.
  Ecart assume au contrat de Harbor (« appliquer ou refuser ») : un sandbox de mise au point, pas
  de mesure ; les vrais runs passent par onyxia-k8s.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import signal
import subprocess
import tarfile
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, ClassVar

from harbor.environments.base import BaseEnvironment, ExecResult, transfer_tar_filter
from harbor.environments.capabilities import EnvironmentCapabilities
from harbor.environments.options import EnvironmentOptions
from harbor.models.task.config import NetworkMode
from pydantic import Field

from bench.core.benchlib import write_lib
from bench.core.common import (
    GIT_IDENTITY_ENV,
    LIB_DIR,
    LOG_SUBDIRS,
    LOGS_DIR,
    ROLE_AGENT,
    bench_env,
    detect_role,
)
from bench.workspace import build_initial_workspace

# Plus long d'abord : /opt/bench-lib avant tout prefixe plus court.
# /installed-agent : cree par BaseInstalledAgent.setup() (en root dans un conteneur), jamais
# a la racine de l'hote.
MAPPED_PREFIXES = (LIB_DIR, "/installed-agent", "/solution", "/runtime", "/tests", "/logs",
                   "/tmp")
# Variables de l'hote transmises aux commandes (outils, locale) ; rien d'autre.
BASE_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ", "USER", "LOGNAME", "SHELL",
            "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR")
_KILL_GRACE_SEC = 2.0


class LocalProcessOptions(EnvironmentOptions):
    """Options (`--ek cle=valeur` ou `environment.kwargs` du job)."""

    root_dir: str | None = Field(
        default=None, description="Dossier parent des racines de session (defaut : tmp/bench-local).")
    keep: bool = Field(default=False, description="Garder la racine de session apres l'arret.")


class PathMap:
    """Chemins du « pod » (prefixes MAPPED_PREFIXES) <-> arborescence de la session."""

    def __init__(self, root: Path):
        self.root = root
        alternatives = "|".join(re.escape(p) for p in MAPPED_PREFIXES)
        self._re = re.compile(rf"(?<![\w.~/-])({alternatives})(?=/|$|[^\w.-])")

    def is_mapped(self, path: str) -> bool:
        return any(path == p or path.startswith(p + "/") for p in MAPPED_PREFIXES)

    def to_host(self, path: str) -> str:
        """Chemin mappe -> chemin de la session ; tout autre chemin est rendu tel quel."""
        if self.is_mapped(path):
            return str(self.root) + path
        return path

    def rewrite(self, text: str) -> str:
        """Reecrit les prefixes mappes dans une commande (ou une valeur d'env). Les chemins deja
        traduits (la racine peut elle-meme etre sous /tmp) sont proteges."""
        # Le marqueur finit par un caractere de mot : `/tmp` qui le suit n'est pas en debut de jeton.
        marker = "\0BENCHROOTX"
        protected = text.replace(str(self.root), marker)
        return self._re.sub(lambda m: str(self.root) + m.group(1), protected).replace(
            marker, str(self.root))


class LocalProcessEnvironment(BaseEnvironment):
    options_model = LocalProcessOptions
    _network_warned: ClassVar[bool] = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._opts: LocalProcessOptions = self.options  # type: ignore[assignment]
        self.role = detect_role(self.session_id)
        self._root: Path | None = None
        self._map: PathMap | None = None
        self._pgids: set[int] = set()

    # ------------------------------------------------------------------ Harbor metadata
    @staticmethod
    def type() -> str:
        return "bench-local"

    @property
    def capabilities(self) -> EnvironmentCapabilities:
        # Memes capacites reseau qu'onyxia-k8s, SANS les appliquer (cf. docstring du module).
        return EnvironmentCapabilities(
            disable_internet=True, network_allowlist=True, network_allowlist_hostnames=True,
            network_allowlist_ipv4_addresses=True, network_allowlist_ipv4_cidrs=True)

    def _warn_unfiltered_network(self) -> None:
        cls = type(self)
        if cls._network_warned or self.network_policy.network_mode == NetworkMode.PUBLIC:
            return
        cls._network_warned = True
        self.logger.warning(
            f"bench-local : reseau NON filtre (la tache demande "
            f"{self.network_policy.network_mode.value!r}) - mise au point seulement, les "
            "vrais runs passent par onyxia-k8s")

    def _validate_definition(self):
        # docker_image est ignore : les outils (opencode, claude, uv, R...) sont ceux de l'hote.
        if not self.task_env_config.workdir:
            raise ValueError("bench-local exige [environment].workdir")

    # ------------------------------------------------------------------ chemins
    @property
    def path_map(self) -> PathMap:
        if self._map is None:
            raise RuntimeError("sandbox non demarre")
        return self._map

    def _host(self, path: str | os.PathLike) -> Path:
        return Path(self.path_map.to_host(str(path)))

    def _host_in_root(self, path: str | os.PathLike) -> Path:
        """Pour les operations destructives : refuse tout chemin hors de la racine."""
        host = Path(os.path.normpath(self._host(path)))
        if not host.is_relative_to(self.path_map.root):
            raise ValueError(f"bench-local : {path} n'est pas dans l'arborescence de la session")
        return host

    # ------------------------------------------------------------------ cycle de vie
    async def start(self, force_build: bool) -> None:
        self._warn_unfiltered_network()
        base = Path(self._opts.root_dir or Path(tempfile.gettempdir()) / "bench-local")
        base.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", self.session_id)[:60]
        self._root = Path(tempfile.mkdtemp(prefix=f"{slug}-", dir=base)).resolve()
        self._map = PathMap(self._root)
        for d in (*MAPPED_PREFIXES, *LOG_SUBDIRS):
            self._host(d).mkdir(parents=True, exist_ok=True)
        (self._root / "home").mkdir()
        workdir = self._host_in_root(self.task_env_config.workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        if self.role == ROLE_AGENT:
            await asyncio.to_thread(build_initial_workspace, self.environment_dir, workdir)
        else:
            await asyncio.to_thread(write_lib, self._host(LIB_DIR))

    async def stop(self, delete: bool):
        for pgid in list(self._pgids):
            _killpg(pgid, signal.SIGKILL)
        self._pgids.clear()
        if delete and not self._opts.keep and self._root is not None:
            await asyncio.to_thread(shutil.rmtree, self._root, True)

    # ------------------------------------------------------------------ exec
    def _process_env(self, env: dict[str, str] | None) -> dict[str, str]:
        out = {k: os.environ[k] for k in BASE_ENV if os.environ.get(k)}
        home = Path.home()
        # HOME redirige : garder les caches uv de l'utilisateur (sinon tout se retelecharge).
        out.setdefault("UV_CACHE_DIR", str(home / ".cache" / "uv"))
        if (home / ".local" / "share" / "uv" / "python").is_dir():
            out.setdefault("UV_PYTHON_INSTALL_DIR", str(home / ".local" / "share" / "uv" / "python"))
        out["HOME"] = str(self.path_map.root / "home")
        out["TMPDIR"] = self.path_map.to_host("/tmp")
        out.update(GIT_IDENTITY_ENV)
        out.update(bench_env(role=self.role,
                             workdir=self.path_map.to_host(self.task_env_config.workdir or "/tmp"),
                             logs_dir=self.path_map.to_host(LOGS_DIR),
                             lib_dir=self.path_map.to_host(LIB_DIR),
                             # outils de l'hote, pas l'image declaree ; verifier seulement
                             image=None if self.role == ROLE_AGENT else "local"))
        for k, v in (self._merge_env(env) or {}).items():
            out[k] = self.path_map.rewrite(v)
        return out

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        user: str | int | None = None,
    ) -> ExecResult:
        # `user` ignore : tout tourne sous l'utilisateur courant.
        host_cwd = self._host(cwd or self.task_env_config.workdir or "/tmp")
        proc = await asyncio.create_subprocess_exec(
            "sh", "-c", self.path_map.rewrite(command), cwd=host_cwd,
            env=self._process_env(env), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True)
        self._pgids.add(proc.pid)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        except BaseException:
            await _terminate_group(proc)
            raise
        return ExecResult(stdout=out.decode(errors="replace"),
                          stderr=err.decode(errors="replace"), return_code=proc.returncode)

    # ------------------------------------------------------------------ fichiers
    async def upload_file(self, source_path: Path | str, target_path: str):
        target = self._host(target_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(shutil.copy2, source_path, target)

    async def upload_dir(self, source_dir: Path | str, target_dir: str):
        await asyncio.to_thread(shutil.copytree, source_dir, self._host(target_dir),
                                symlinks=True, dirs_exist_ok=True)

    async def download_file(self, source_path: str, target_path: Path | str):
        target = Path(target_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(shutil.copy2, self._host(source_path), target)

    async def download_dir(self, source_dir: str, target_dir: Path | str):
        await asyncio.to_thread(shutil.copytree, self._host(source_dir), target_dir,
                                symlinks=True, dirs_exist_ok=True)

    async def _download_dir_with_exclusions_impl(
        self, *, source_dir: str, target_dir: Path | str, exclude: list[str],
        service: str | None,
    ) -> None:
        """Meme semantique d'exclusion que dans un pod : le `tar --exclude` de l'hote."""
        target = Path(target_dir)
        target.mkdir(parents=True, exist_ok=True)

        def _copy() -> None:
            with tempfile.TemporaryDirectory(prefix="bench-local-xfer-") as tmp:
                archive = Path(tmp) / "x.tar.gz"
                subprocess.run(["tar", "czf", str(archive), *[f"--exclude={e}" for e in exclude],
                                "-C", str(self._host(source_dir)), "."],
                               check=True, capture_output=True)
                with tarfile.open(archive, "r:gz") as tf:
                    tf.extractall(path=target, filter=transfer_tar_filter)

        await asyncio.to_thread(_copy)

    async def reset_dirs(self, *, remove_dirs: Sequence[Any], create_dirs: Sequence[Any],
                         chmod_dirs: Sequence[Any] | None = None) -> ExecResult:
        for d in remove_dirs:
            shutil.rmtree(self._host_in_root(d), ignore_errors=True)
        for d in create_dirs:
            self._host_in_root(d).mkdir(parents=True, exist_ok=True)
        for d in chmod_dirs or ():
            self._host_in_root(d).chmod(0o777)
        return ExecResult(stdout="", stderr="", return_code=0)

    async def ensure_dirs(self, dirs: Sequence[Any], *, chmod: bool = True) -> ExecResult | None:
        if not dirs:
            return None
        for d in dirs:
            host = self._host_in_root(d)
            host.mkdir(parents=True, exist_ok=True)
            if chmod:
                host.chmod(0o777)
        return ExecResult(stdout="", stderr="", return_code=0)

    async def empty_dirs(self, dirs: Sequence[Any], *, chmod: bool = True) -> ExecResult | None:
        if not dirs:
            return None
        for d in dirs:
            host = self._host_in_root(d)
            if host.is_symlink() or (host.exists() and not host.is_dir()):
                host.unlink()
            host.mkdir(parents=True, exist_ok=True)
            for child in host.iterdir():
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            if chmod:
                host.chmod(0o777)
        return ExecResult(stdout="", stderr="", return_code=0)

    async def is_dir(self, path: str, user: str | int | None = None) -> bool:
        return self._host(path).is_dir()

    async def is_file(self, path: str, user: str | int | None = None) -> bool:
        return self._host(path).is_file()


def _killpg(pgid: int, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, sig)


async def _terminate_group(proc: asyncio.subprocess.Process) -> None:
    """TERM au groupe, puis KILL apres un court delai (meme logique que le pod)."""
    _killpg(proc.pid, signal.SIGTERM)
    # delai depasse ou nouvelle annulation : KILL quand meme
    with contextlib.suppress(BaseException):
        await asyncio.wait_for(asyncio.shield(proc.wait()), timeout=_KILL_GRACE_SEC)
    _killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(BaseException):
        await asyncio.shield(proc.wait())
