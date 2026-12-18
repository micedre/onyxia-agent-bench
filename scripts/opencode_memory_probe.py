"""Memoire d'opencode pendant une reponse lente du modele, en local (phase 6 : agents tues
`OOMKilled` parce qu'opencode grossit pendant les longues etapes du modele).

Un faux modele (`tests/fake_llm.py`, option `pace`) etire la premiere reponse outillee sur
`--duration` secondes selon un scenario (raisonnement lent, silence, keep-alive, temoin
rapide). On lance `opencode run` exactement comme le banc (`BenchOpenCode._argv` / `_env`,
config du barreau rendue par `render_opencode`), avec le binaire donne, dans des dossiers
XDG/HOME temporaires (aucun etat partage entre versions), et on releve toutes les
`--interval` s la RSS et le temps CPU de chaque processus de ce binaire lance par la sonde
(marque par une variable d'environnement, ce qui couvre un serveur detache).

    PYTHONPATH=. uv run python scripts/opencode_memory_probe.py \\
        --binary /chemin/vers/opencode --scenario reasoning --duration 180 --out /tmp/sonde

Ecrit dans --out : samples.json (releves), summary.json (resume), transcript.ndjson,
stderr.txt, fake_requests.json (corps recus par le faux modele, sans secret : cle factice).
Arrete l'agent si la RSS d'opencode depasse --max-rss-gib. Ne tue que les processus marques.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from fake_llm import PACES, FakeLLM

from bench.agents import BenchOpenCode
from bench.core.common import GIT_IDENTITY_ENV
from bench.core.transcripts import parse_transcript

MODEL = "onyxia/deepseek-4-1-flash"
INSTRUCTION = "Ecris tes notes de revue dans notes.md puis commite-les."
MARKER = "BENCH_MEMORY_PROBE"
TICK = os.sysconf("SC_CLK_TCK")
GIB = 2 ** 30
MIB = 2 ** 20


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def marked_processes(marker: str, exe: str) -> list[dict]:
    """Processus portant `MARKER=marker` : pid, binaire sonde ou non, RSS, CPU."""
    out = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/environ", "rb") as f:
                if f"{MARKER}={marker}".encode() not in f.read().split(b"\0"):
                    continue
            proc_exe = os.readlink(f"/proc/{name}/exe")
        except OSError:
            continue
        status = _read(f"/proc/{name}/status") or ""
        stat = _read(f"/proc/{name}/stat") or ""
        rss = next((int(line.split()[1]) * 1024 for line in status.splitlines()
                    if line.startswith("VmRSS:")), 0)
        fields = stat.rsplit(")", 1)[-1].split()
        cpu = (int(fields[11]) + int(fields[12])) / TICK if len(fields) > 12 else 0.0
        out.append({"pid": int(name), "opencode": proc_exe == exe, "rss": rss, "cpu": cpu})
    return out


def kill_marked(marker: str, exe: str) -> int:
    procs = marked_processes(marker, exe)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for p in procs:
            try:
                os.kill(p["pid"], sig)
            except ProcessLookupError:
                pass
        time.sleep(1)
        procs = marked_processes(marker, exe)
        if not procs:
            break
    return len(procs)


def summarize(samples: list[dict], stream: dict | None) -> dict:
    """Montee de la RSS d'opencode pendant la reponse lente, CPU consomme, plus forte chute."""
    peak = max(samples, key=lambda s: s["oc_rss"]) if samples else None
    drops = [a["oc_rss"] - b["oc_rss"] for a, b in itertools.pairwise(samples)]
    out = {"peak_rss_mib": round(peak["oc_rss"] / MIB) if peak else None,
           "max_drop_mib": round(max(drops, default=0) / MIB),
           "max_processes": max((s["n_oc"] for s in samples), default=0)}
    if not stream or not samples:
        return out
    t0, t1 = stream["start"], stream["end"] or samples[-1]["t"]
    before = [s for s in samples if s["t"] <= t0] or samples[:1]
    inside = [s for s in samples if t0 <= s["t"] <= t1]
    if not inside:
        return out
    start = before[-1]
    top = max(inside, key=lambda s: s["oc_rss"])
    span = max(top["t"] - start["t"], 1e-6)
    out.update({
        "stream_s": round(t1 - t0, 1),
        "rss_at_stream_start_mib": round(start["oc_rss"] / MIB),
        "peak_in_stream_mib": round(top["oc_rss"] / MIB),
        "growth_mib_s": round((top["oc_rss"] - start["oc_rss"]) / MIB / span, 2),
        "cpu_in_stream_s": round(inside[-1]["oc_cpu"] - start["oc_cpu"], 1),
        "rss_end_of_stream_mib": round(inside[-1]["oc_rss"] / MIB),
    })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--binary", required=True)
    ap.add_argument("--scenario", required=True, choices=PACES)
    ap.add_argument("--duration", type=float, default=180.0)
    ap.add_argument("--config", default="C0")
    ap.add_argument("--out", required=True)
    ap.add_argument("--interval", type=float, default=0.5)
    ap.add_argument("--max-rss-gib", type=float, default=6.0)
    ap.add_argument("--grace", type=float, default=120.0,
                    help="secondes accordees apres la reponse lente avant d'arreter l'agent")
    ap.add_argument("--keep", action="store_true",
                    help="garder le dossier de travail (workspace, XDG) dans --out")
    ap.add_argument("--project-config", action="store_true",
                    help="comme l'ancien harnais : opencode.json dans le workspace, designe par "
                         "OPENCODE_CONFIG, et XDG_CONFIG_HOME vide (C0 seulement)")
    args = ap.parse_args()
    if args.project_config and args.config != "C0":
        ap.error("--project-config : C0 seulement (l'ancien harnais posait aussi les couches "
                 "de C1+ dans le workspace, non reproduit ici)")

    exe = os.path.realpath(args.binary)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    marker = uuid.uuid4().hex
    fake = FakeLLM(pace=args.scenario, pace_seconds=args.duration).start()
    work = Path(tempfile.mkdtemp(prefix="sonde-", dir=out))
    try:
        dirs = {k: work / k for k in ("config", "data", "state", "cache", "home", "ws")}
        for d in dirs.values():
            d.mkdir()
        agent = BenchOpenCode(logs_dir=work / "logs", model_name=MODEL, bench_config=args.config)
        ws = dirs["ws"]
        if args.project_config:
            rendered = work / "rendu"
            layer_files = agent._render(rendered)
            project_config = ws / "opencode.json"     # non suivi par git, comme l'ancien harnais
            project_config.write_text((rendered / "opencode.json").read_text())
        else:
            layer_files = agent._render(dirs["config"] / "opencode")
            project_config = None
        git_env = {**os.environ, **GIT_IDENTITY_ENV}
        subprocess.run(["git", "init", "-q"], cwd=ws, check=True, env=git_env)
        (ws / "README.md").write_text("# Projet\n\nDepot de travail de la sonde.\n")
        subprocess.run(["git", "add", "README.md"], cwd=ws, check=True, env=git_env)
        subprocess.run(["git", "commit", "-qm", "initial"], cwd=ws, check=True, env=git_env)

        argv = [exe if a == "opencode" else a for a in agent._argv(INSTRUCTION)]
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "TERM": "dumb",
            **agent._env(),
            "XDG_CONFIG_HOME": str(dirs["config"]), "XDG_DATA_HOME": str(dirs["data"]),
            "XDG_STATE_HOME": str(dirs["state"]), "XDG_CACHE_HOME": str(dirs["cache"]),
            "HOME": str(dirs["home"]),
            "OPENCODE_ONYXIA_BASE_URL": fake.base_url, "OPENCODE_ONYXIA_API_KEY": "factice",
            "OPENCODE_DISABLE_AUTOUPDATE": "1", "DISABLE_AUTOUPDATER": "1",
            **GIT_IDENTITY_ENV,
            MARKER: marker,
        }
        if project_config is not None:
            env["OPENCODE_CONFIG"] = str(project_config)
        transcript_p, stderr_p = out / "transcript.ndjson", out / "stderr.txt"
        samples: list[dict] = []
        capped = False
        t_launch = time.time()
        with open(transcript_p, "wb") as so, open(stderr_p, "wb") as se:
            proc = subprocess.Popen(argv, cwd=ws, env=env, stdin=subprocess.DEVNULL, stdout=so,
                                    stderr=se, start_new_session=True)
            deadline = time.monotonic() + args.duration + args.grace
            while True:
                procs = marked_processes(marker, exe)
                oc = [p for p in procs if p["opencode"]]
                samples.append({"t": time.time(), "oc_rss": sum(p["rss"] for p in oc),
                                "all_rss": sum(p["rss"] for p in procs),
                                "oc_cpu": round(sum(p["cpu"] for p in oc), 2), "n_oc": len(oc)})
                if samples[-1]["oc_rss"] > args.max_rss_gib * GIB:
                    capped = True
                    break
                if proc.poll() is not None or time.monotonic() > deadline:
                    break
                time.sleep(args.interval)
            timed_out = proc.poll() is None and not capped
            left = kill_marked(marker, exe)
            try:
                rc = proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                rc = None
        transcript = parse_transcript("opencode", transcript_p.read_text(errors="replace"))
        stream = fake.stream_log[0] if fake.stream_log else None
        summary = {
            "binary": exe, "version": subprocess.run(
                [exe, "--version"], capture_output=True, text=True, timeout=60, check=False,
                env={**env, MARKER: marker + "-v"}).stdout.strip().splitlines()[-1:],
            "scenario": args.scenario, "duration_s": args.duration, "config": args.config,
            "config_placement": "project" if project_config is not None else "global",
            "exit_code": rc, "capped_at_gib": args.max_rss_gib if capped else None,
            "timed_out": timed_out, "processes_left": left,
            "agent_s": round(samples[-1]["t"] - t_launch, 1) if samples else None,
            "fake_requests": len(fake.requests),
            "stream_completed": bool(stream and stream["completed"]),
            "assistant_turns": transcript.assistant_turns,
            "tool_calls": len(transcript.tool_events),
            "tokens_total": transcript.tokens_total,
            "layer_files": sorted(layer_files),
            **summarize(samples, stream),
        }
        (out / "samples.json").write_text(json.dumps({"stream": stream, "samples": samples}))
        (out / "fake_requests.json").write_text(json.dumps(fake.requests))
        (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    finally:
        fake.stop()
        if not args.keep:
            subprocess.run(["rm", "-rf", str(work)], check=False)
    keys = ("version", "scenario", "config", "exit_code", "capped_at_gib", "stream_completed",
            "assistant_turns", "tool_calls", "peak_rss_mib", "rss_at_stream_start_mib",
            "peak_in_stream_mib", "growth_mib_s", "cpu_in_stream_s", "max_drop_mib")
    print(json.dumps({k: summary.get(k) for k in keys}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
