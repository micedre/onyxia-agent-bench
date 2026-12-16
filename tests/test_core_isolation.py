"""Le coeur de mesure porte (notation, parseurs, stats, couches, taches) ne charge ni Harbor, ni
k8s, ni MLflow : il doit tourner dans le pod verifier (sans dependances du harnais) et sous
l'ingestion des jobs Harbor, et rester testable seul."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from bench.transcripts import parse_transcript

REPO = Path(__file__).resolve().parent.parent
CORE = ["bench.schema", "bench.grading", "bench.outcome", "bench.transcripts", "bench.stats",
        "bench.layers", "bench.registry", "bench.workspace", "bench.cellenv"]
FORBIDDEN = ("harbor", "mlflow", "bench.k8s", "bench.runner", "bench.opencode_driver",
             "bench.claude_driver", "bench.configs", "bench.agents", "bench.mlflow_logging")


def test_core_modules_import_nothing_from_the_harness():
    code = (f"import sys\nfor m in {CORE!r}: __import__(m)\n"
            f"bad = sorted(m for m in sys.modules if m.startswith({FORBIDDEN!r}))\n"
            "print(','.join(bad))")
    r = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True,
                       check=True)
    assert r.stdout.strip() == "", f"modules du harnais charges par le coeur : {r.stdout}"


def test_parse_transcript_rejects_unknown_agent():
    assert parse_transcript("opencode", "").events == []
    assert parse_transcript("claude", "").events == []
    with pytest.raises(ValueError, match="agent inconnu"):
        parse_transcript("autre", "")
