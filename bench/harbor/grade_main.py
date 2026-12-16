"""Notation dans le pod verifier : point d'entree de `tests/test.sh` (cf. bench/harbor/test.sh).

    python3 -m bench.harbor.grade_main --tests-dir /tests

Entrees, restaurees par Harbor depuis les artefacts de l'agent (cf. `artifacts` des task.toml) :
le workspace `$BENCH_WORKDIR` (avec son `.git`), `$BENCH_LOGS_DIR/agent/bench-transcript.ndjson`
et `bench-agent.json`. Sorties dans `$BENCH_LOGS_DIR/verifier/` :

* `reward.json` : les seuls axes de QUALITE mesures (schema.QUALITY_AXES) et `combined` - jamais
  un 0 pour un axe que la tache ne mesure pas ;
* `grade_report.json` : checks, scores par axe, metriques du grader, fichiers modifies, et de
  quoi savoir qui a note (empreinte de la bibliotheque, image, python).

Aucune recompense (donc `RewardFileNotFoundError` cote Harbor : essai invalide, jamais un 0) si
le workspace n'a pas ete restaure ou si aucun axe de qualite n'a ete mesure : ce sont des
defauts d'infrastructure ou du banc, pas des resultats d'agent. L'efficacite (budget de tokens
et de temps) se calcule a l'ingestion, ou sont la config de la tache et les metriques du run.

N'importe que la bibliotheque de notation (benchlib.BENCH_LIB_FILES) : ni Harbor, ni MLflow, ni
kubectl - c'est tout ce que le pod verifier recoit (tests/test_core_isolation.py).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from bench.harbor.benchlib import lib_digest
from bench.harbor.common import (
    AGENT_META,
    AGENT_TRANSCRIPT,
    GRADE_REPORT,
    IMAGE_ENV,
    LOGS_DIR,
    LOGS_ENV,
    REWARD,
    WORKDIR,
    WORKDIR_ENV,
)
from bench.registry import load_grade_fn
from bench.schema import (
    QUALITY_AXES,
    Check,
    GradeContext,
    GradeReport,
    RunResult,
    Transcript,
    combined_score,
)
from bench.transcripts import parse_transcript

#: Champs de bench-agent.json recopies dans le rapport (le reste est deja dans les artefacts).
AGENT_FIELDS = ("agent", "config", "model", "binary_version", "layer_digest", "exit_code",
                "agent_s", "outcome")


def changed_files(ws: Path) -> list[str]:
    """Fichiers modifies ou crees par rapport au commit des fixtures (comme l'ancien harnais)."""
    r = subprocess.run(["git", "-C", str(ws), "status", "--porcelain", "--untracked-files=all"],
                       capture_output=True, text=True, check=False)
    return [p for p in (line[3:].strip() for line in r.stdout.splitlines())
            if p and not p.endswith("/")]


def rewards_from(report: GradeReport) -> dict[str, float]:
    axes = report.to_dict()["axis_scores"]
    reward = {a: round(axes[a], 4) for a in QUALITY_AXES if axes.get(a) is not None}
    combined = combined_score(axes)
    if combined is not None:
        reward["combined"] = combined
    return reward


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _grader_env() -> dict[str, Any]:
    import bench
    root = Path(bench.__file__).resolve().parent.parent
    try:
        digest = lib_digest(root)
    except OSError:     # lancee depuis un depot incomplet : l'empreinte n'a pas de sens
        digest = None
    return {"lib_digest": digest, "lib_root": str(root), "image": os.environ.get(IMAGE_ENV),
            "python": sys.version.split()[0]}


def grade(tests_dir: Path, ws: Path, logs_dir: Path) -> tuple[dict[str, float] | None, dict]:
    """(recompense ou None, rapport). Ne leve pas : une erreur du grader est un check echoue,
    comme dans l'ancien harnais."""
    out: dict[str, Any] = {"grader": _grader_env()}
    if not (ws / ".git").is_dir():
        out["error"] = (f"workspace {ws} absent ou sans .git : artefacts de l'agent non "
                        "restaures (collecte echouee ?)")
        return None, out
    meta = _read_json(logs_dir / "agent" / AGENT_META)
    out["agent"] = {k: meta.get(k) for k in AGENT_FIELDS if k in meta}
    raw_path = logs_dir / "agent" / AGENT_TRANSCRIPT
    raw = raw_path.read_text(encoding="utf-8", errors="replace") if raw_path.exists() else ""
    transcript = parse_transcript(meta["agent"], raw) if meta.get("agent") else Transcript()
    files = changed_files(ws)
    run = RunResult(task_id=tests_dir.parent.name, config_id=meta.get("config", ""),
                    model=meta.get("model") or "", seed=0, workspace=ws, transcript=transcript,
                    exit_code=meta.get("exit_code") or 0, files_changed=files)
    ctx = GradeContext(ws, transcript, files, run)
    t0 = time.monotonic()
    try:
        checks: list[Check] = load_grade_fn(tests_dir)(ctx)
    except Exception as e:  # noqa: BLE001 - une tache ne doit pas casser le banc
        checks = [Check("grader_error", False, 0.0, detail=repr(e))]
    report = GradeReport(checks)
    reward = rewards_from(report) or None
    out.update(report.to_dict())
    out.update({"metrics": ctx.metrics, "files_changed": files,
                "grade_s": round(time.monotonic() - t0, 3)})
    if reward is None:
        out["error"] = "aucun axe de qualite mesure par le grader"
    return reward, out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path,
                    default=Path(os.environ.get(WORKDIR_ENV) or WORKDIR))
    ap.add_argument("--logs-dir", type=Path,
                    default=Path(os.environ.get(LOGS_ENV) or LOGS_DIR))
    args = ap.parse_args(argv)

    out_dir = args.logs_dir / "verifier"
    out_dir.mkdir(parents=True, exist_ok=True)
    reward, report = grade(args.tests_dir, args.workspace, args.logs_dir)
    (out_dir / GRADE_REPORT).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                                        encoding="utf-8")
    if reward is None:
        print(f"pas de recompense : {report.get('error')}", file=sys.stderr)
        return 2
    (out_dir / REWARD).write_text(json.dumps(reward) + "\n", encoding="utf-8")
    print(json.dumps(reward))
    return 0


if __name__ == "__main__":
    sys.exit(main())
