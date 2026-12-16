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
        "bench.layers", "bench.registry", "bench.workspace", "bench.cellenv",
        # ce que le pod verifier execute (test.sh -> grade_main)
        "bench.harbor.grade_main", "bench.harbor.common", "bench.harbor.benchlib"]
FORBIDDEN = ("harbor", "mlflow", "bench.k8s", "bench.runner", "bench.opencode_driver",
             "bench.claude_driver", "bench.configs", "bench.agents", "bench.mlflow_logging",
             "bench.harbor.agents", "bench.harbor.sandbox_k8s", "bench.harbor.sandbox_local")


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


def test_bench_lib_is_self_sufficient(tmp_path):
    """Le sous-ensemble televerse dans le pod verifier (bench/harbor/benchlib.py) se suffit : ses
    modules et le grader de CHAQUE tache s'importent depuis lui seul, sans ce depot."""
    from bench.harbor.benchlib import BENCH_LIB_FILES, write_lib
    lib = write_lib(tmp_path / "lib")
    modules = [f[:-3].replace("/", ".").removesuffix(".__init__") for f in BENCH_LIB_FILES]
    code = (
        "import sys, pathlib\n"
        f"for m in {modules!r}: __import__(m)\n"
        "from bench.registry import load_grade_fn\n"
        f"for d in sorted(pathlib.Path({str(REPO / 'tasks')!r}).iterdir()):\n"
        "    if (d / 'tests' / 'grade.py').exists(): load_grade_fn(d / 'tests')\n"
        "outside = [m for m, mod in sys.modules.items() if (m == 'bench' or m.startswith('bench.'))\n"
        f"           and not str(getattr(mod, '__file__', '')).startswith({str(lib)!r})]\n"
        "print(','.join(outside))\n")
    env = {k: v for k, v in __import__("os").environ.items() if k != "PYTHONPATH"}
    r = subprocess.run([sys.executable, "-c", code], cwd=lib, env=env, capture_output=True,
                       text=True, check=False)
    assert r.returncode == 0, r.stderr[-3000:]
    assert r.stdout.strip().splitlines()[-1:] in ([], [""]), r.stdout
