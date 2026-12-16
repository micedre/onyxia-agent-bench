"""Agents pilotables par l'ancien harnais : opencode (reference) et Claude Code (`claude -p`).

Un agent = (driver, parseur de sortie, materialisation d'une config dans le workspace).
La traduction des couches pour Claude Code (et ses regles d'equite) vit dans bench/layers.py,
partagee avec le rendu dans CLAUDE_CONFIG_DIR des agents Harbor. Ici, la meme traduction est
deposee dans le workspace (disposition projet, supprimee en phase 7) :

  CLAUDE.md        -> <workspace>/CLAUDE.md
  skills/, agents/ -> <workspace>/.claude/skills/, .claude/agents/
  settings.json    -> <workspace>/.claude/settings.json   (lu avec `--setting-sources project`)
"""
from __future__ import annotations

import json
from pathlib import Path

from bench.configs import _exclude_from_git
from bench.configs import materialize as materialize_opencode
from bench.grading import LAYER_FILES_MANIFEST
from bench.layers import _put, claude_files
from bench.schema import ConfigSpec
from bench.transcripts import AGENTS, parse_transcript  # noqa: F401  (reexportes)


def make_driver(agent: str):
    if agent == "claude":
        from bench.claude_driver import ClaudeCodeDriver
        return ClaudeCodeDriver()
    from bench.opencode_driver import RealOpenCodeDriver
    return RealOpenCodeDriver()


def materialize(agent: str, config: ConfigSpec, configs_dir: Path, base: str, workspace: Path,
                model: str | None = None) -> Path:
    if agent == "claude":
        return materialize_claude(config, configs_dir, workspace)
    return materialize_opencode(config, configs_dir, base, workspace, model=model)


def _project_rel(rel: str) -> str:
    return rel if rel == "CLAUDE.md" else f".claude/{rel}"


def materialize_claude(config: ConfigSpec, configs_dir: Path, workspace: Path) -> Path:
    """Traduit les couches de `config` en CLAUDE.md, .claude/skills, .claude/agents et
    .claude/settings.json. Renvoie le chemin de settings.json. Ecrit le meme manifeste de hash
    qu'opencode pour que la notation exclue ces fichiers tant qu'ils sont intacts."""
    hashes = {_project_rel(rel): _put(workspace, _project_rel(rel), content)
              for rel, content in claude_files(config, configs_dir).items()}
    (workspace / LAYER_FILES_MANIFEST).write_text(
        json.dumps(hashes, indent=2, sort_keys=True), encoding="utf-8")
    _exclude_from_git(workspace, list(hashes) + [LAYER_FILES_MANIFEST])
    return workspace / ".claude" / "settings.json"
