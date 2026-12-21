"""Rendu des couches C0..C4 dans le dossier de config GLOBAL des agents (bench/layers.py) :
opencode ($XDG_CONFIG_HOME/opencode) et traduction pour Claude Code (CLAUDE_CONFIG_DIR)."""
from __future__ import annotations

import json
import re
from pathlib import Path

from bench.core.grading import _is_layer_path
from bench.layers import (
    OPENCODE_CONFIG,
    load_ladder,
    render_claude,
    render_opencode,
    tree_digest,
)

REPO = Path(__file__).resolve().parent.parent
CONFIGS = REPO / "configs"
BASE, LADDER = load_ladder(CONFIGS)


def test_c0_is_only_the_base_config(tmp_path):
    written = render_opencode(LADDER["C0"], CONFIGS, BASE, tmp_path / "oc")
    assert list(written) == [OPENCODE_CONFIG]
    cfg = json.loads((tmp_path / "oc" / OPENCODE_CONFIG).read_text())
    assert cfg == json.loads((CONFIGS / BASE / OPENCODE_CONFIG).read_text())
    assert list(render_claude(LADDER["C0"], CONFIGS, tmp_path / "cl")) == ["settings.json"]


def test_web_tools_are_denied_on_every_rung(tmp_path):
    """Base commune : ni `webfetch` ni `websearch` (opencode 2.x) a l'agent principal. Une
    permission `ask` est annulee en mode non interactif et `opencode run` sort en erreur (code 1)
    une fois la tache finie (docs/harbor-rebaseline-report.md). `guardrails` (C4) ne garde que
    son `webfetch: ask` amont ; `websearch` reste refuse sur toute l'echelle."""
    for rung, config in LADDER.items():
        written = render_opencode(config, CONFIGS, BASE, tmp_path / rung)
        perm = json.loads((tmp_path / rung / OPENCODE_CONFIG).read_text())["permission"]
        assert perm["websearch"] == "deny", rung
        assert perm["webfetch"] in ("deny", "ask"), rung
        assert OPENCODE_CONFIG in written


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


def test_model_override_spares_reviewer(tmp_path):
    render_opencode(LADDER["C4"], CONFIGS, BASE, tmp_path / "oc", model="onyxia/autre")
    cfg = json.loads((tmp_path / "oc" / OPENCODE_CONFIG).read_text())
    assert cfg["model"] == "onyxia/autre"
    for name, agent in cfg["agent"].items():
        if "model" in agent:
            assert (agent["model"] == "onyxia/autre") == (name != "reviewer")


def test_custom_provider_reads_env_not_values(tmp_path):
    render_opencode(LADDER["C0"], CONFIGS, BASE, tmp_path / "oc", model="custom/mon-modele")
    cfg = json.loads((tmp_path / "oc" / OPENCODE_CONFIG).read_text())
    opts = cfg["provider"]["custom"]["options"]
    assert opts == {"baseURL": "{env:OPENCODE_CUSTOM_BASE_URL}",
                    "apiKey": "{env:OPENCODE_CUSTOM_API_KEY}"}
    assert cfg["provider"]["custom"]["models"] == {"mon-modele": {}}


def test_custom_provider_in_c4_drives_the_build_agent(tmp_path):
    render_opencode(LADDER["C4"], CONFIGS, BASE, tmp_path / "oc", model="custom/foo")
    text = (tmp_path / "oc" / OPENCODE_CONFIG).read_text()
    cfg = json.loads(text)
    assert cfg["provider"]["custom"]["models"] == {"foo": {}}
    assert cfg["model"] == "custom/foo" and cfg["agent"]["build"]["model"] == "custom/foo"
    assert "{env:OPENCODE_CUSTOM_BASE_URL}" in text          # jamais la valeur de la cle


def test_claude_c0_is_bare(tmp_path):
    dest = tmp_path / "cfg"
    assert list(render_claude(LADDER["C0"], CONFIGS, dest)) == ["settings.json"]
    perms = json.loads((dest / "settings.json").read_text())["permissions"]
    assert "Bash" in perms["allow"] and "WebFetch" in perms["deny"]


def test_claude_c4_translation(tmp_path):
    dest = tmp_path / "cfg"
    written = render_claude(LADDER["C4"], CONFIGS, dest)
    assert {"CLAUDE.md", "settings.json"} <= set(written)
    claude_md = (dest / "CLAUDE.md").read_text()
    assert "Onyxia" in claude_md                       # AGENTS.md
    assert "{file:" not in claude_md                   # prompt de build resolu
    assert len(list(dest.glob("skills/*/SKILL.md"))) >= 10
    agents = {p.stem for p in dest.glob("agents/*.md")}
    assert {"python-ds", "r-ds", "mlops", "reviewer"} <= agents
    assert "dataviz-vision" not in agents              # retire : qwen3-vl n'est plus servi
    assert "build" not in agents and "plan" not in agents
    rev = (dest / "agents" / "reviewer.md").read_text()
    assert rev.startswith("---\nname: reviewer\n") and "tools: Read, Grep, Glob, Bash" in rev
    assert "{file:" not in rev
    perms = json.loads((dest / "settings.json").read_text())["permissions"]
    # `*: ask` -> plus de Bash nu ; ask/deny nommes -> deny ; allow nommes conserves
    assert "Bash" not in perms["allow"]
    assert "Bash(git *)" in perms["allow"] and "Bash(uv *)" in perms["allow"]
    assert "Bash(git push*)" in perms["deny"] and "Bash(rm *)" in perms["deny"]
    assert {"WebFetch", "WebSearch"} <= set(perms["deny"])
    assert {"Skill", "Task"} <= set(perms["allow"])


def test_layer_files_copied_into_a_workspace_are_never_deliverables(tmp_path):
    """Un agent qui recopie sa config dans le workspace ne produit pas de livrable pour autant."""
    claude = render_claude(LADDER["C4"], CONFIGS, tmp_path / "cl")
    opencode = render_opencode(LADDER["C4"], CONFIGS, BASE, tmp_path / "oc")
    for rel in [*(f".claude/{r}" for r in claude), *(f".opencode/{r}" for r in opencode)]:
        assert _is_layer_path(Path(rel)), rel
    assert _is_layer_path(Path("CLAUDE.md")) and _is_layer_path(Path("AGENTS.md"))


def test_tree_digest_tracks_content(tmp_path):
    a = render_opencode(LADDER["C4"], CONFIGS, BASE, tmp_path / "a")
    b = render_opencode(LADDER["C4"], CONFIGS, BASE, tmp_path / "b")
    c = render_opencode(LADDER["C4"], CONFIGS, BASE, tmp_path / "c", model="onyxia/autre")
    assert tree_digest(a) == tree_digest(b) != tree_digest(c)
