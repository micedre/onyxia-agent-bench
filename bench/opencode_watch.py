"""Lance `opencode run` et l'arrete quand il n'attend plus qu'un `shell` en arriere-plan.

Script autonome (bibliotheque standard seulement) : bench.agents.BenchOpenCode le televerse dans
le sandbox de l'agent et lance `python3 <script> --idle-stop-sec N --marker <json> -- opencode
run ...` a la place de `opencode run ...`. stdout d'opencode est relaye ligne a ligne (le `| tee`
de l'agent reste en aval), stderr et l'entree (/dev/null) sont herites.

Pourquoi : `shell` d'opencode 2.x accepte `background: true` ; une fois son tour fini (`step_finish`
`stop`), `opencode run` attend la fin de tous les travaux en arriere-plan, et annonce l'attente
par un evenement `background_wait` qui les liste (`jobs`: `[{"id", "kind", "title"}]`). Un serveur
lance ainsi (`mlflow server`) ne finit jamais : l'essai attend son delai (2 400 s pour t03,
docs/harbor-rebaseline-report.md).

Regle : le DERNIER evenement est un `background_wait` dont tous les travaux sont des `shell`, et
`idle_stop_sec` passent sans nouvel evenement. Deux attentes legitimes l'ont fixee (constate sur
2.6.1 et 2.5.1) :
* un sous-agent (`kind: "subagent"`) tourne en arriere-plan, sans evenement dans ce flux, puis la
  session reprend (jusqu'a 60 s de silence observes) : jamais d'arret tant qu'il en reste un ;
* la fin d'un `shell` en arriere-plan est annoncee au modele, qui reprend (« You will be notified
  when it completes ») : le delai par defaut (300 s) laisse finir un travail de quelques minutes.

Arret : SIGINT a opencode (il annule le run et arrete lui-meme ses travaux, lances chacun dans sa
propre session), SIGTERM apres 10 s, SIGKILL apres 5 s de plus. Le code de sortie est alors 0 (le
tour de l'agent etait fini) et `--marker` recoit {"idle_s", "jobs", "signal", "opencode_rc"}.
opencode reste dans le groupe de processus de ce script : les arrets du sandbox l'atteignent
comme avant.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

DEFAULT_IDLE_STOP_SEC = 300.0
GRACE_SIGINT_S = 10.0
GRACE_SIGTERM_S = 5.0
POLL_S = 0.5
DRAIN_S = 10.0      # sortie d'opencode encore lue apres sa fin


def waiting_only_on_shell(event: object) -> bool:
    """`background_wait` d'opencode 2.x dont tous les travaux sont des `shell`."""
    if not isinstance(event, dict) or event.get("type") != "background_wait":
        return False
    jobs = event.get("jobs")
    return (isinstance(jobs, list) and bool(jobs)
            and all(isinstance(j, dict) and j.get("kind") == "shell" for j in jobs))


class Watch:
    """Etat partage entre le relais de stdout et la boucle principale."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.idle_since: float | None = None
        self.jobs: list | None = None

    def see(self, raw: bytes, now: float) -> None:
        if not raw.strip():
            return
        try:
            event = json.loads(raw)
        except ValueError:
            event = None
        with self.lock:
            if waiting_only_on_shell(event):
                self.idle_since, self.jobs = now, event["jobs"]
            else:
                self.idle_since, self.jobs = None, None

    def idle_for(self, now: float) -> float | None:
        with self.lock:
            return None if self.idle_since is None else now - self.idle_since


def relay(src, watch: Watch) -> None:
    out = sys.stdout.buffer
    for raw in iter(src.readline, b""):
        watch.see(raw, time.monotonic())
        with contextlib.suppress(BrokenPipeError, ValueError):   # lecteur parti : on draine
            out.write(raw)
            out.flush()


def terminate(proc: subprocess.Popen, grace_sigint: float = GRACE_SIGINT_S,
              grace_sigterm: float = GRACE_SIGTERM_S) -> str:
    for sig, grace in ((signal.SIGINT, grace_sigint), (signal.SIGTERM, grace_sigterm)):
        with contextlib.suppress(ProcessLookupError):
            proc.send_signal(sig)
        try:
            proc.wait(timeout=grace)
            return sig.name
        except subprocess.TimeoutExpired:
            pass
    proc.kill()
    proc.wait()
    return "SIGKILL"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--idle-stop-sec", type=float, default=DEFAULT_IDLE_STOP_SEC,
                        help="0 : jamais d'arret")
    parser.add_argument("--marker", required=True, help="JSON ecrit en cas d'arret")
    parser.add_argument("--grace-sigint", type=float, default=GRACE_SIGINT_S, help=argparse.SUPPRESS)
    parser.add_argument("--grace-sigterm", type=float, default=GRACE_SIGTERM_S,
                        help=argparse.SUPPRESS)
    parser.add_argument("cmd", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    if not cmd:
        parser.error("commande opencode absente (apres --)")

    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)

    def forward(sig, _frame) -> None:      # arret demande de l'exterieur : opencode d'abord
        with contextlib.suppress(ProcessLookupError):
            proc.send_signal(sig)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, forward)

    watch = Watch()
    pump = threading.Thread(target=relay, args=(proc.stdout, watch), daemon=True)
    pump.start()
    stop: dict | None = None
    while True:
        try:
            rc = proc.wait(timeout=POLL_S)
            break
        except subprocess.TimeoutExpired:
            pass
        idle = watch.idle_for(time.monotonic())
        if args.idle_stop_sec > 0 and idle is not None and idle >= args.idle_stop_sec:
            with watch.lock:
                jobs = watch.jobs
            stop = {"idle_s": round(idle, 1), "jobs": jobs}
            stop["signal"] = terminate(proc, args.grace_sigint, args.grace_sigterm)
            rc = proc.returncode
            break
    pump.join(timeout=DRAIN_S)
    if stop is None:
        return rc
    stop["opencode_rc"] = rc
    with contextlib.suppress(OSError):
        Path(args.marker).write_text(json.dumps(stop, ensure_ascii=False) + "\n",
                                     encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
