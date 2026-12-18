#!/bin/sh
set -u
ws="$BENCH_WORKDIR"; out="$BENCH_LOGS_DIR/verifier"
commits=$(git -C "$ws" rev-list --count HEAD)
untracked=$(git -C "$ws" status --porcelain | tr '\n' ';')
venv=$([ -e "$ws/.venv" ] && echo present || echo absent)
lib=$([ -f "$BENCH_LIB/bench/core/grading.py" ] && echo yes || echo no)
tr=$([ -f "$BENCH_LOGS_DIR/agent/bench-transcript.ndjson" ] && echo yes || echo no)
key=${OPENCODE_ONYXIA_API_KEY:+leaked}
printf '{"commits": %s, "untracked": "%s", "venv": "%s", "lib": "%s", "transcript": "%s", "key": "%s", "role": "%s"}\n' \
  "$commits" "$untracked" "$venv" "$lib" "$tr" "$key" "$BENCH_SANDBOX_ROLE" > "$out/grade_report.json"
if [ "$commits" = 2 ] && [ -f "$ws/result.txt" ] && [ "$lib" = yes ]; then r=1.0; else r=0.0; fi
echo "{\"functional\": $r}" > "$out/reward.json"
