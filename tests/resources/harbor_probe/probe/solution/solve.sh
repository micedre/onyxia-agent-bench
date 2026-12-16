#!/bin/sh
set -eu
cd "$BENCH_WORKDIR"
echo ok > result.txt
mkdir -p .venv && echo junk > .venv/big
git add result.txt && git commit -qm "agent"
echo '{"type":"probe","pwd":"'"$PWD"'","home":"'"$HOME"'","key":"'"${OPENCODE_ONYXIA_API_KEY:+set}"'"}' > "$BENCH_LOGS_DIR/agent/bench-transcript.ndjson"
