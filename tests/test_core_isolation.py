"""bench.core (notation, parseurs, schema, registre) est televerse TEL QUEL dans le pod verifier :
il n'importe que la bibliotheque standard, PyYAML et lui-meme, et se suffit pour noter chaque
tache. Le reste du coeur de mesure (stats, couches, workspace) ne charge ni Harbor ni MLflow :
il sert a l'ingestion et doit rester testable seul."""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from bench.core.benchlib import lib_files
from bench.core.transcripts import parse_transcript

REPO = Path(__file__).resolve().parent.parent
CORE_DIR = REPO / "bench" / "core"
# Imports de tete de module autorises dans bench.core. Les imports PARESSEUX (dans une fonction)
# de bibliotheques presentes dans l'image des essais (pyarrow, mlflow pour les graders qui les
# lisent) ne sont pas concernes : ils ne s'executent que si la tache en a besoin.
ALLOWED_TOP_LEVEL = {"yaml", "bench"}
HARNESS = ["bench.stats", "bench.layers", "bench.workspace", "bench.report", "bench.compare"]
FORBIDDEN = ("harbor", "mlflow", "bench.agents", "bench.sandbox_k8s", "bench.sandbox_local",
             "bench.plugins", "bench.jobgen", "bench.ingest")


def _top_level_imports(path: Path) -> list[str]:
    names = []
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
    return names


@pytest.mark.parametrize("path", sorted(CORE_DIR.glob("*.py")), ids=lambda p: p.name)
def test_core_imports_only_stdlib_yaml_and_itself(path):
    for name in _top_level_imports(path):
        root = name.split(".")[0]
        if root == "bench":
            assert name == "bench" or name.startswith("bench.core"), f"{path.name} : {name}"
        else:
            assert root in sys.stdlib_module_names or root in ALLOWED_TOP_LEVEL, \
                f"{path.name} importe {name} (hors stdlib/yaml/bench.core)"


def test_shipped_files_are_bench_init_and_all_of_core():
    rels = [rel for _, rel in lib_files()]
    assert rels[0] == "bench/__init__.py"
    assert set(rels[1:]) == {p.relative_to(REPO).as_posix() for p in CORE_DIR.rglob("*.py")
                             if "__pycache__" not in p.parts}


def test_harness_core_imports_nothing_from_harbor():
    modules = [rel[:-3].replace("/", ".").removesuffix(".__init__") for _, rel in lib_files()]
    code = (f"import sys\nfor m in {[*modules, *HARNESS]!r}: __import__(m)\n"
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
    """La copie televersee dans le pod verifier se suffit : ses modules et le grader de CHAQUE
    tache s'importent depuis elle seule, sans ce depot."""
    from bench.core.benchlib import write_lib
    lib = write_lib(tmp_path / "lib")
    modules = [rel[:-3].replace("/", ".").removesuffix(".__init__") for _, rel in lib_files()]
    code = (
        "import sys, pathlib\n"
        f"for m in {modules!r}: __import__(m)\n"
        "from bench.core.registry import load_grade_fn\n"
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
