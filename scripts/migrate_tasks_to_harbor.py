"""Convertit tasks/<t>/ (task.yaml + fixtures/ + grade.py) au format de tache Harbor.

Conversion ponctuelle (docs/harbor-rewrite-plan.md, phase 1), gardee pour tracer la migration :

  task.yaml `prompt`               -> instruction.md (texte identique, octet pour octet)
  task.yaml (reste + commentaires) -> task.toml (commentaires recopies en commentaires TOML)
  fixtures/                        -> environment/fixtures/
  fixtures_untracked/              -> environment/untracked/
  grade.py, ground_truth.json,
  expected.json                    -> tests/ (envoyes au seul pod verifier, jamais a l'agent)
  bench/harbor/test.sh             -> tests/test.sh (notation generique, copie conforme)
  tools/                           -> inchange (generateurs de fixtures, hors Harbor)

Une tache deja convertie (task.toml present) est laissee telle quelle. `--sync` ne convertit
rien : il recopie bench/harbor/test.sh dans chaque tests/ et remet `[environment].docker_image` a
`bench.harbor.sandbox_k8s.DEFAULT_POD_IMAGE` (apres modification de la notation generique ou de l'image ;
tests/test_task_format.py echoue tant que ce n'est pas fait).

Usage : python scripts/migrate_tasks_to_harbor.py [--tasks-dir tasks] [--sync] [t09 ...]
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from bench.harbor.sandbox_k8s import DEFAULT_POD_IMAGE

WORKDIR = "/tmp/bench-cell"
VERIFIER_TIMEOUT_S = 900
# Memes exclusions que le rapatriement du workspace de l'ancien harnais (PULL_EXCLUDES) :
# reconstructibles et volumineux, jamais utiles a la notation.
WORKSPACE_EXCLUDES = [".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache",
                      ".mypy_cache", ".ipynb_checkpoints", ".cache"]
# Sortie brute de l'agent et description de la cellule (agent, config, modele, empreinte des
# couches) : restaurees dans le pod verifier par Harbor, a leur chemin d'origine.
AGENT_ARTIFACTS = ["/logs/agent/bench-transcript.ndjson", "/logs/agent/bench-agent.json"]
TESTS_FILES = ("grade.py", "ground_truth.json", "expected.json")
TEST_SH = REPO / "bench" / "harbor" / "test.sh"
HARBORIGNORE = "__pycache__/\n"
KNOWN_KEYS = {"id", "tags", "suite", "timeout_s", "budget_tokens", "budget_s", "model", "prompt"}
_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):")


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)  # chaine JSON = chaine de base TOML valide
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    raise TypeError(f"valeur non geree : {v!r}")


def yaml_key_comments(text: str) -> dict[str, list[str]]:
    """{cle de premier niveau: lignes de commentaire qui la precedent}. Les lignes indentees
    (bloc `prompt: |`) ne sont pas des commentaires du fichier."""
    out: dict[str, list[str]] = {}
    pending: list[str] = []
    for line in text.splitlines():
        if line.startswith("#"):
            pending.append(line)
            continue
        m = _KEY_RE.match(line)
        if m:
            out[m.group(1)] = pending
            pending = []
    if pending:
        raise ValueError("commentaires en fin de task.yaml, sans cle a laquelle les rattacher")
    return out


def render_task_toml(task_id: str, meta: dict, comments: dict[str, list[str]]) -> str:
    unknown = set(meta) - KNOWN_KEYS
    if unknown:
        raise ValueError(f"{task_id}: cles task.yaml inconnues {sorted(unknown)}")
    if meta.get("id", task_id) != task_id:
        raise ValueError(f"{task_id}: id {meta['id']!r} different du nom du dossier")

    def block(key: str, line: str) -> list[str]:
        return [*comments.get(key, []), line]

    head = ["# Tache Harbor (docs/harbor-rewrite-plan.md). Convertie depuis task.yaml par",
            "# scripts/migrate_tasks_to_harbor.py ; l'enonce est dans instruction.md."]
    for key in ("id", "prompt"):  # commentaires sans equivalent TOML : gardes en tete
        if comments.get(key):
            head += [f"# (a propos de `{key}`)", *comments[key]]
    out = [*head, 'schema_version = "1.4"', ""]
    out += ["# Restaures dans le pod verifier a leur chemin d'origine (Harbor, mode `separate`).",
            "artifacts = [",
            f'  {{ source = "{WORKDIR}", exclude = {_toml_value(WORKSPACE_EXCLUDES)} }},',
            *[f'  "{a}",' for a in AGENT_ARTIFACTS],
            "]", ""]
    out += ["[task]", f'name = "onyxia-agent-bench/{task_id}"', ""]

    out += ["[metadata]"]
    out += block("tags", f"tags = {_toml_value(list(meta.get('tags') or []))}")
    out += block("suite", f"suite = {_toml_value(str(meta.get('suite') or 'model'))}")
    if meta.get("model"):
        out += block("model", f"model = {_toml_value(str(meta['model']))}")
    for key in ("budget_tokens", "budget_s"):
        if meta.get(key):
            out += block(key, f"{key} = {int(meta[key])}")
    out += [""]

    out += ["[agent]"]
    out += block("timeout_s", f"timeout_sec = {float(int(meta.get('timeout_s', 900)))!r}")
    out += [""]

    env_lines = [f'docker_image = "{DEFAULT_POD_IMAGE}"', f'workdir = "{WORKDIR}"']
    out += ["[environment]", *env_lines, 'env = { BENCH_SANDBOX_ROLE = "agent" }', ""]
    out += ["[verifier]", f"timeout_sec = {float(VERIFIER_TIMEOUT_S)!r}",
            'environment_mode = "separate"', ""]
    out += ["# Sans docker_image : Harbor reprend l'image de [environment] et televerse tests/.",
            "# Il ne reprend QUE l'image : workdir est repete ici.",
            "[verifier.environment]", f'workdir = "{WORKDIR}"',
            'env = { BENCH_SANDBOX_ROLE = "verifier" }', ""]
    return "\n".join(out)


def sync_test_sh(task_dir: Path) -> None:
    tests = task_dir / "tests"
    tests.mkdir(exist_ok=True)
    shutil.copy2(TEST_SH, tests / "test.sh")
    (tests / "test.sh").chmod(0o755)
    (tests / ".harborignore").write_text(HARBORIGNORE, encoding="utf-8")


_IMAGE_RE = re.compile(r'(?m)^docker_image = "[^"]*"$')


def sync_image(task_dir: Path) -> None:
    """Remet l'image de [environment] (la seule ligne `docker_image` : le verifier la reprend)."""
    path = task_dir / "task.toml"
    text = path.read_text(encoding="utf-8")
    new, n = _IMAGE_RE.subn(f'docker_image = "{DEFAULT_POD_IMAGE}"', text)
    if n != 1:
        raise ValueError(f"{path}: {n} lignes docker_image (attendu : 1)")
    if new != text:
        path.write_text(new, encoding="utf-8")


def _move(src: Path, dst: Path) -> None:
    if src.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))


def convert(task_dir: Path) -> bool:
    if (task_dir / "task.toml").exists():
        return False
    meta_path = task_dir / "task.yaml"
    text = meta_path.read_text(encoding="utf-8")
    meta = yaml.safe_load(text)
    toml_text = render_task_toml(task_dir.name, meta, yaml_key_comments(text))
    prompt = meta["prompt"]

    _move(task_dir / "fixtures", task_dir / "environment" / "fixtures")
    _move(task_dir / "fixtures_untracked", task_dir / "environment" / "untracked")
    for name in TESTS_FILES:
        _move(task_dir / name, task_dir / "tests" / name)
    shutil.rmtree(task_dir / "__pycache__", ignore_errors=True)
    sync_test_sh(task_dir)
    (task_dir / "instruction.md").write_text(prompt, encoding="utf-8")
    (task_dir / "task.toml").write_text(toml_text, encoding="utf-8")
    meta_path.unlink()
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tasks-dir", type=Path, default=REPO / "tasks")
    ap.add_argument("--sync", action="store_true",
                    help="recopier test.sh et l'image par defaut dans les taches deja converties")
    ap.add_argument("only", nargs="*", help="sous-ensemble de taches (prefixe du nom)")
    args = ap.parse_args(argv)
    dirs = sorted(d for d in args.tasks_dir.iterdir()
                  if d.is_dir() and ((d / "task.yaml").exists() or (d / "task.toml").exists()))
    if args.only:
        dirs = [d for d in dirs if any(d.name.startswith(p) for p in args.only)]
    for d in dirs:
        if args.sync:
            sync_test_sh(d)
            sync_image(d)
            print(f"{d.name}: test.sh et image synchronises")
        else:
            print(f"{d.name}: {'converti' if convert(d) else 'deja au format Harbor'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
