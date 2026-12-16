"""Rendu des couches C0..C4 dans le dossier de config GLOBAL des agents (bench/layers.py), et
equivalence avec la disposition projet de l'ancien harnais."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from bench.agents import materialize_claude
from bench.configs import materialize
from bench.layers import (
    OPENCODE_CONFIG,
    global_rel,
    load_ladder,
    render_claude,
    render_opencode,
    tree_digest,
)

REPO = Path(__file__).resolve().parent.parent
CONFIGS = REPO / "configs"
BASE, LADDER = load_ladder(CONFIGS)


def _git_ws(tmp_path: Path, name: str) -> Path:
    ws = tmp_path / name
    ws.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    return ws


def test_c0_is_only_the_base_config(tmp_path):
    written = render_opencode(LADDER["C0"], CONFIGS, BASE, tmp_path / "oc")
    assert list(written) == [OPENCODE_CONFIG]
    cfg = json.loads((tmp_path / "oc" / OPENCODE_CONFIG).read_text())
    assert cfg == json.loads((CONFIGS / BASE / OPENCODE_CONFIG).read_text())
    assert list(render_claude(LADDER["C0"], CONFIGS, tmp_path / "cl")) == ["settings.json"]


def test_c4_global_layout(tmp_path):
    dest = tmp_path / "opencode"
    written = render_opencode(LADDER["C4"], CONFIGS, BASE, dest)
    assert not any(rel.startswith(".opencode") for rel in written)
    assert {"AGENTS.md", OPENCODE_CONFIG} <= set(written)
    tops = {rel.split("/")[0] for rel in written}
    assert {"skills", "command", "prompts"} <= tops
    # chaque {file:./...} de la config se resout depuis le dossier global (verifie en phase 0
    # dans le pod : opencode resout ces chemins par rapport a l'opencode.json global)
    refs = re.findall(r"\{file:([^}]+)\}", (dest / OPENCODE_CONFIG).read_text())
    assert refs
    for ref in refs:
        assert (dest / ref.strip()).is_file(), ref


def test_model_override_spares_reviewer_and_vision(tmp_path):
    render_opencode(LADDER["C4"], CONFIGS, BASE, tmp_path / "oc", model="onyxia/autre")
    cfg = json.loads((tmp_path / "oc" / OPENCODE_CONFIG).read_text())
    assert cfg["model"] == "onyxia/autre"
    for name, agent in cfg["agent"].items():
        if "model" in agent:
            assert (agent["model"] == "onyxia/autre") == (name not in {"reviewer", "dataviz-vision"})


def test_custom_provider_reads_env_not_values(tmp_path):
    render_opencode(LADDER["C0"], CONFIGS, BASE, tmp_path / "oc", model="custom/mon-modele")
    cfg = json.loads((tmp_path / "oc" / OPENCODE_CONFIG).read_text())
    opts = cfg["provider"]["custom"]["options"]
    assert opts == {"baseURL": "{env:OPENCODE_CUSTOM_BASE_URL}",
                    "apiKey": "{env:OPENCODE_CUSTOM_API_KEY}"}
    assert cfg["provider"]["custom"]["models"] == {"mon-modele": {}}


@pytest.mark.parametrize("cid", sorted(LADDER))
def test_opencode_global_equals_legacy_project_layout(tmp_path, cid):
    """Meme contenu que l'ancien harnais, seuls les chemins changent (`.opencode/x` -> `x`) :
    l'effet mesure par l'echelle ne bouge que par l'emplacement, pas par le contenu."""
    dest = tmp_path / "global"
    written = render_opencode(LADDER[cid], CONFIGS, BASE, dest, model="onyxia/m")
    ws = _git_ws(tmp_path, "ws")
    materialize(LADDER[cid], CONFIGS, BASE, ws, model="onyxia/m")
    legacy = json.loads((ws / ".bench_layer_files.json").read_text())
    assert {global_rel(Path(rel)).as_posix(): h for rel, h in legacy.items()} == written


@pytest.mark.parametrize("cid", sorted(LADDER))
def test_claude_global_equals_legacy_project_layout(tmp_path, cid):
    written = render_claude(LADDER[cid], CONFIGS, tmp_path / "cfg")
    ws = _git_ws(tmp_path, "ws")
    materialize_claude(LADDER[cid], CONFIGS, ws)
    legacy = json.loads((ws / ".bench_layer_files.json").read_text())
    assert {rel.removeprefix(".claude/"): h for rel, h in legacy.items()} == written


def test_claude_c4_translation(tmp_path):
    dest = tmp_path / "cfg"
    written = render_claude(LADDER["C4"], CONFIGS, dest)
    assert {"CLAUDE.md", "settings.json"} <= set(written)
    assert any(rel.startswith("skills/") for rel in written)
    assert any(rel.startswith("agents/") for rel in written)
    assert "{file:" not in (dest / "CLAUDE.md").read_text()
    perms = json.loads((dest / "settings.json").read_text())["permissions"]
    assert "Bash" not in perms["allow"]           # `*: ask` de C4 : pas de Bash nu
    assert {"WebFetch", "WebSearch"} <= set(perms["deny"])
    assert {"Skill", "Task"} <= set(perms["allow"])


def test_tree_digest_tracks_content(tmp_path):
    a = render_opencode(LADDER["C4"], CONFIGS, BASE, tmp_path / "a")
    b = render_opencode(LADDER["C4"], CONFIGS, BASE, tmp_path / "b")
    c = render_opencode(LADDER["C4"], CONFIGS, BASE, tmp_path / "c", model="onyxia/autre")
    assert tree_digest(a) == tree_digest(b) != tree_digest(c)
