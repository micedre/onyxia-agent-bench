"""Ancien harnais : materialisation d'une config DANS le workspace (disposition projet).

L'assemblage des couches vit dans bench/layers.py (partage avec le rendu dans le dossier de
config global des agents Harbor). Ce module, le manifeste de hash et `.git/info/exclude`
disparaissent en phase 7 (docs/harbor-rewrite-plan.md) : avec les couches hors du workspace,
il n'y a plus rien a exclure de la notation.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from bench.grading import LAYER_FILES_MANIFEST
from bench.layers import (  # noqa: F401  (reexportes pour l'ancien harnais et ses tests)
    CUSTOM_API_KEY_ENV,
    CUSTOM_BASE_URL_ENV,
    CUSTOM_PROVIDER,
    MODEL_OVERRIDE_EXCLUDE_AGENTS,
    OPENCODE_CONFIG,
    dumps_config,
    layer_files,
    load_ladder,
    opencode_config,
)
from bench.layers import deep_merge as _deep_merge  # noqa: F401
from bench.layers import sha256_file as _sha256
from bench.schema import ConfigSpec


def materialize(config: ConfigSpec, configs_dir: Path, base: str, workspace: Path,
                model: str | None = None) -> Path:
    """Assemble opencode.json (base + patches, `model` impose : voir layers.opencode_config) et
    copie les fichiers des couches a la racine du workspace.

    Renvoie le chemin d'opencode.json. Ecrit aussi `LAYER_FILES_MANIFEST` a la racine du
    workspace : {chemin: sha256} des fichiers deposes par les couches (pas produits par
    l'agent), pour que la notation les exclue tant qu'ils restent inchanges.
    """
    written: dict[str, str] = {}
    for src, rel in layer_files(config, configs_dir):
        target = workspace / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        written[rel.as_posix()] = _sha256(target)

    out = workspace / OPENCODE_CONFIG
    out.write_text(dumps_config(opencode_config(config, configs_dir, base, model)),
                   encoding="utf-8")
    written[OPENCODE_CONFIG] = _sha256(out)
    (workspace / LAYER_FILES_MANIFEST).write_text(
        json.dumps(written, indent=2, sort_keys=True), encoding="utf-8")
    _exclude_from_git(workspace, list(written) + [LAYER_FILES_MANIFEST])
    return out


def _exclude_from_git(workspace: Path, rel_paths: list[str]) -> None:
    """Rend les fichiers de couche invisibles a git dans le workspace (`.git/info/exclude`,
    jamais commite, ne modifie pas le .gitignore que l'agent peut ecrire). Sans ca,
    `git status`/`git add -A` dans la cellule voient AGENTS.md, opencode.json, .opencode/**
    et ce manifeste comme du travail en cours : un agent qui "commite tout" (t09) commitait
    ~50 fichiers du harnais, et `files_changed` les listait comme production de l'agent."""
    info = workspace / ".git" / "info"
    if not (workspace / ".git").is_dir():
        return
    info.mkdir(parents=True, exist_ok=True)
    lines = ["# fichiers deposes par onyxia-agent-bench (couches de config) - pas du travail agent"]
    lines += ["/" + p for p in sorted(set(rel_paths))]
    (info / "exclude").write_text("\n".join(lines) + "\n", encoding="utf-8")
