#!/bin/sh
# Verifier de sonde (phase 0) : s'execute dans le pod VERIFIER. Ecrit un rapport de diagnostic
# (grade_report.json) et une recompense : 1 si le workspace restaure porte le commit de l'agent.
WS=/tmp/bench-cell
OUT=/logs/verifier
mkdir -p "$OUT"

has() { if [ -n "$(printenv "$1")" ]; then echo true; else echo false; fi; }
exists() { if [ -e "$1" ]; then echo true; else echo false; fi; }

commits=$(git -C "$WS" rev-list --count HEAD 2>/dev/null || echo 0)
last_msg=$(git -C "$WS" log -1 --format=%s 2>/dev/null || echo "")
untracked=$(git -C "$WS" status --porcelain 2>/dev/null | tr '\n' ';')

python3 - "$commits" "$last_msg" "$untracked" <<PY
import json, os, sys
commits, last_msg, untracked = sys.argv[1], sys.argv[2], sys.argv[3]
report = {
    "uid": os.getuid(),
    "role_env": os.environ.get("BENCH_SANDBOX_ROLE"),
    "spike_secret_visible": "$(has BENCH_SPIKE_TOKEN)" == "true",
    "ws_git": "$(exists $WS/.git)" == "true",
    "ws_commits": int(commits),
    "ws_last_commit": last_msg,
    "ws_status": untracked,
    "ws_env_file": "$(exists $WS/.env)" == "true",
    "ws_probe_file": "$(exists $WS/probe.txt)" == "true",
    "transcript_restored": "$(exists /logs/agent/bench-transcript.ndjson)" == "true",
    "tests_listing": sorted(os.listdir("/tests")),
    "bench_lib_dir": os.path.isdir("/opt/bench-lib"),
}
json.dump(report, open("$OUT/grade_report.json", "w"), indent=2)
ok = report["ws_git"] and report["ws_commits"] == 2 and report["ws_probe_file"]
json.dump({"functional": 1.0 if ok else 0.0}, open("$OUT/reward.json", "w"))
print(json.dumps(report))
PY
