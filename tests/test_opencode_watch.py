"""bench/opencode_watch.py : arret d'opencode quand il n'attend plus qu'un `shell` en
arriere-plan (opencode 2.x, evenement `background_wait`), et rien d'autre."""
from __future__ import annotations

import json
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from bench.opencode_watch import waiting_only_on_shell

REPO = Path(__file__).resolve().parent.parent
WATCH = REPO / "bench" / "opencode_watch.py"


def _ev(kind: str, **extra) -> dict:
    return {"type": kind, "timestamp": 0, "sessionID": "ses_x", **extra}


def _wait(*kinds: str) -> dict:
    return _ev("background_wait", jobs=[{"id": f"j{i}", "kind": k, "title": k}
                                        for i, k in enumerate(kinds)])


STOP = _ev("step_finish", part={"type": "step-finish", "reason": "stop"})
START = _ev("step_start", part={"type": "step-start"})


@pytest.mark.parametrize("event, expected", [
    (_wait("shell"), True),
    (_wait("shell", "shell"), True),
    (_wait("subagent"), False),                 # un sous-agent travaille : la session reprendra
    (_wait("shell", "subagent"), False),
    (_wait(), False),
    (_wait("autre"), False),                    # genre inconnu : on ne touche a rien
    (STOP, False),
    ("background_wait", False),
    (None, False),
])
def test_waiting_only_on_shell(event, expected):
    assert waiting_only_on_shell(event) is expected


def _fake(tmp_path: Path, script: str) -> Path:
    """Faux `opencode run` : un script Python (evenements sur stdout, SIGINT -> code 130)."""
    exe = tmp_path / "fake_opencode.py"
    exe.write_text("import json, signal, subprocess, sys, time\n"
                   "def emit(e):\n    print(json.dumps(e), flush=True)\n"
                   + textwrap.dedent(script))
    return exe


def _run(tmp_path: Path, exe: Path, idle: float, *extra: str,
         timeout: float = 60) -> tuple[subprocess.CompletedProcess, float, dict | None]:
    marker = tmp_path / "idle.json"
    t0 = time.monotonic()
    r = subprocess.run([sys.executable, str(WATCH), "--idle-stop-sec", str(idle), "--marker",
                        str(marker), *extra, "--", sys.executable, str(exe)],
                       capture_output=True, text=True, timeout=timeout, check=False)
    return (r, time.monotonic() - t0,
            json.loads(marker.read_text()) if marker.exists() else None)


def test_stops_an_agent_left_waiting_on_a_shell(tmp_path):
    exe = _fake(tmp_path, f"""
        signal.signal(signal.SIGINT, lambda *a: sys.exit(130))
        for e in {[START, STOP, _wait("shell")]!r}:
            emit(e)
        # travail en arriere-plan : sortie vers un fichier, comme ceux d'opencode
        job = subprocess.Popen(["sleep", "300"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        open(sys.argv[0] + ".pid", "w").write(str(job.pid))
        time.sleep(300)
    """)
    r, elapsed, marker = _run(tmp_path, exe, 1)
    assert r.returncode == 0 and elapsed < 15
    assert marker["signal"] == "SIGINT" and marker["opencode_rc"] == 130
    assert marker["idle_s"] >= 1 and marker["jobs"][0]["kind"] == "shell"
    # stdout relaye tel quel (le `| tee` de l'agent en aval)
    assert [json.loads(line)["type"] for line in r.stdout.splitlines()] == [
        "step_start", "step_finish", "background_wait"]
    # le faux n'arrete pas son `sleep` (opencode, lui, arrete ses travaux) : nettoyage du test
    subprocess.run(["kill", Path(str(exe) + ".pid").read_text()], check=False)


def test_a_subagent_wait_is_left_alone(tmp_path):
    """Un sous-agent en arriere-plan : silence, puis la session reprend (vu sur 2.6.1)."""
    exe = _fake(tmp_path, f"""
        for e in {[START, STOP, _wait("shell", "subagent")]!r}:
            emit(e)
        time.sleep(3)
        for e in {[START, STOP]!r}:
            emit(e)
        sys.exit(0)
    """)
    r, elapsed, marker = _run(tmp_path, exe, 1)
    assert r.returncode == 0 and marker is None and elapsed >= 3
    assert len(r.stdout.splitlines()) == 5


def test_activity_within_the_grace_resets_it(tmp_path):
    """La fin du `shell` est annoncee au modele, qui reprend : pas d'arret."""
    exe = _fake(tmp_path, f"""
        emit({_wait("shell")!r})
        time.sleep(1)
        emit({START!r})
        time.sleep(2.5)
        emit({STOP!r})
        sys.exit(3)
    """)
    r, _, marker = _run(tmp_path, exe, 2)
    assert r.returncode == 3 and marker is None      # code d'opencode transmis tel quel


def test_zero_never_stops(tmp_path):
    exe = _fake(tmp_path, f"""
        emit({_wait("shell")!r})
        time.sleep(2)
        sys.exit(0)
    """)
    r, _, marker = _run(tmp_path, exe, 0)
    assert r.returncode == 0 and marker is None


def test_an_agent_deaf_to_sigint_and_sigterm_is_killed(tmp_path):
    exe = _fake(tmp_path, f"""
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        emit({_wait("shell")!r})
        time.sleep(300)
    """)
    r, elapsed, marker = _run(tmp_path, exe, 0.5, "--grace-sigint", "0.5", "--grace-sigterm",
                              "0.5")
    assert r.returncode == 0 and elapsed < 15
    assert marker["signal"] == "SIGKILL" and marker["opencode_rc"] == -9


def test_a_stop_from_outside_reaches_opencode(tmp_path):
    """Le sandbox arrete l'essai (delai de l'agent) : le signal va a opencode, qui sort."""
    exe = _fake(tmp_path, f"""
        signal.signal(signal.SIGTERM, lambda *a: sys.exit(143))
        emit({START!r})
        time.sleep(300)
    """)
    marker = tmp_path / "idle.json"
    p = subprocess.Popen([sys.executable, str(WATCH), "--marker", str(marker), "--",
                          sys.executable, str(exe)], stdout=subprocess.PIPE, text=True)
    assert json.loads(p.stdout.readline())["type"] == "step_start"
    p.terminate()
    assert p.wait(timeout=15) == 143 and not marker.exists()
