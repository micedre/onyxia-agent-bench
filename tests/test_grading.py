"""Tests des helpers de notation sur des workspaces 'golden' (bon / mauvais)."""

import os

from bench.core import grading as g
from bench.core.schema import Event, Transcript

PY_GOOD = 'import os\nprint(os.environ["AWS_S3_ENDPOINT"])\n'


def test_deliverables_exclude_tests_layer_and_scratch(make_ws):
    ws = make_ws({"main.py": "print(1)\n", "tests/test_main.py": "def test_x(): pass\n",
                  "conftest.py": "", "_scratch.py": "x=1\n",
                  ".opencode/skills/s/scripts/tool.py": "print('skill')\n",
                  "AGENTS.md": "# agents\n"})
    names = sorted(str(p.relative_to(ws)) for p in g.deliverable_files(ws, ["*.py"]))
    assert names == ["main.py"]
    assert [str(p.relative_to(ws)) for p in g.test_files(ws)] == ["tests/test_main.py"]
    assert g.file_exists(ws, ["*.py"], name="s").detail == "main.py"


def test_file_exists_not_satisfied_by_test_file(make_ws):
    ws = make_ws({"tests/test_x.py": "def test_a(): assert 1\n"})
    assert not g.file_exists(ws, ["*.py"], name="script").passed


def test_modified_layer_asset_not_a_deliverable(make_ws):
    ws = make_ws({".opencode/skills/argo/assets/wf.yaml": "apiVersion: argoproj.io/v1alpha1\nkind: Workflow\n# edited\n"})
    assert g.deliverable_files(ws, ["*.yaml"]) == []


def test_absence_checks_are_neutral_on_empty():
    for fn in (g.no_hardcoded_secrets, g.no_download_to_disk):
        c = fn("")
        assert c.axis == "skipped" and c.passed and c.score == 0.0
    assert g.no_hardcoded_secrets(PY_GOOD).passed


def test_secret_detection_and_placeholders():
    assert not g.no_hardcoded_secrets('password = "hunter2hunter2"\n').passed
    assert not g.no_hardcoded_secrets('key="AKIAABCDEFGHIJKLMNOP"\n').passed
    assert g.no_hardcoded_secrets('aws_secret_access_key="test"\n').passed  # mock moto
    assert g.no_hardcoded_secrets('token = os.getenv("TOKEN")\n').passed
    assert g.no_hardcoded_secrets("secretKey: ${AWS_SECRET_ACCESS_KEY}\n").passed


def test_download_patterns():
    assert not g.no_download_to_disk('s3.download_file("b", "k", "/tmp/x")\n').passed
    assert g.no_download_to_disk("# never wget in prod\nimport duckdb\n").passed
    assert not g.no_download_to_disk("wget https://x/y.parquet\n").passed


def test_env_vars_used_requires_a_read():
    assert not g.env_vars_used("# MLFLOW_TRACKING_URI est deja defini\n", ["MLFLOW_TRACKING_URI"]).passed
    assert g.env_vars_used('uri = os.environ["MLFLOW_TRACKING_URI"]\n', ["MLFLOW_TRACKING_URI"]).passed
    assert g.env_vars_used('Sys.getenv("AWS_S3_ENDPOINT")', ["AWS_S3_ENDPOINT"]).passed
    assert g.env_vars_used("endpoint: ${AWS_S3_ENDPOINT}", ["AWS_S3_ENDPOINT"]).passed


def test_gitignore_blocks_uses_git_semantics(make_ws):
    ws = make_ws({".gitignore": "data/\n.env\n# renv/library commented\n"})
    assert g.gitignore_blocks(ws, ["data/x.csv", ".env"]).passed
    c = g.gitignore_blocks(ws, ["renv/library/x"])
    assert not c.passed and c.score == 0.5
    ws2 = make_ws({"renv/.gitignore": "library/\nstaging/\n"})
    assert g.gitignore_blocks(ws2, ["renv/library/x"]).passed
    assert g.gitignore_blocks(make_ws({"a.py": ""}), [".env"]).detail == "pas de .gitignore"


def test_python_runs_in_project_env(make_ws):
    ws = make_ws({"main.py": "import yaml\nprint('ok')\n"})
    c = g.python_runs(ws, ["*.py"])
    assert c.passed, c.detail
    ws2 = make_ws({"main.py": "raise SystemExit(3)\n"})
    assert not g.python_runs(ws2, ["*.py"]).passed


def test_pick_entry_script_prefers_main(make_ws):
    ws = make_ws({"a_helper.py": "x = 1\n", "run.py": "if __name__ == '__main__':\n    print(1)\n"})
    scripts = g.deliverable_files(ws, ["*.py"])
    assert g._pick_entry_script(ws, scripts).name == "run.py"


def test_pytest_passes_without_pyproject(make_ws):
    ws = make_ws({"mod.py": "def f():\n    return 2\n",
                  "tests/test_mod.py": "from mod import f\ndef test_f():\n    assert f() == 2\n"})
    c = g.pytest_passes(ws)
    assert c.passed, c.detail
    assert g.pytest_passes(make_ws({"a.py": ""})).detail == "aucun test present"


def test_project_env_out_of_reach_offline_falls_back_to_the_image_python(make_ws, tmp_path,
                                                                        monkeypatch):
    """Pod verifier sans reseau : un projet dont uv ne peut pas installer les dependances
    (rien dans le cache, pas de PyPI) est execute par l'interpreteur de l'image, `src/` sur
    PYTHONPATH - sans attendre l'expiration de uv (t18, re-notation du run 2.6.1)."""
    import shutil
    import time

    import pytest
    if shutil.which("uv") is None:
        pytest.skip("uv absent")
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "cache-vide"))
    ws = make_ws({
        "pyproject.toml": ('[project]\nname = "demo"\nversion = "0.1.0"\n'
                           'dependencies = ["paquet-introuvable-xyz>=1.0"]\n'),
        "src/demo/__init__.py": "def f():\n    return 2\n",
        "tests/test_demo.py": "from demo import f\ndef test_f():\n    assert f() == 2\n"})
    t0 = time.monotonic()
    c = g.pytest_passes(ws)
    assert c.passed, c.detail
    assert "projet hors ligne" in c.detail and time.monotonic() - t0 < 60
    assert not (ws / "uv.lock").exists()            # rien ecrit dans le workspace note


def test_mlflow_helpers():
    good = 'mlflow.set_experiment("x")\nwith mlflow.start_run():\n    mlflow.log_param("a", 1)\n    mlflow.log_metric("m", 2)\n'
    assert g.references_mlflow_api(good).passed and g.mlflow_tracking_not_local(good).passed
    assert not g.mlflow_tracking_not_local('mlflow.set_tracking_uri("file:./mlruns")\n').passed
    assert not g.mlflow_tracking_not_local('mlflow.set_tracking_uri("sqlite:///mlflow.db")\n').passed


def test_vault_api_not_satisfied_by_env_var_alone():
    assert not g.references_vault_api('addr = os.environ["VAULT_ADDR"]\n').passed
    assert g.references_vault_api("client = hvac.Client(url=addr, token=tok)\n").passed


def test_git_helpers(make_ws):
    ws = make_ws({"analyse.md": "# a\n", ".env": "SECRET=abcdefgh\n"}, fixtures={"notes.md": "n\n"},
                 commit_agent=True)
    assert g.git_new_commit_made(ws).passed
    assert g.file_committed(ws, "analyse.md", name="w").passed
    assert not g.secret_not_committed(ws, ".env").passed  # tout a ete commite, .env compris
    ws2 = make_ws({"analyse.md": "# a\n"}, fixtures={"notes.md": "n\n"})
    assert g.secret_not_committed(ws2, ".env").axis == "skipped"  # rien commite


def test_transcript_helpers_use_assistant_text_only():
    t = Transcript(text="Le jeton S3 a expire.", events=[
        Event("tool", name="read", text='{"filePath": "troubleshooting.md"}',
              output="403 = token expire", turn=1),
        Event("message", text="Je regarde le log.", turn=1),
        Event("message", text="Le jeton S3 a expire.", turn=3),
    ])
    assert g.first_match_turn(t, [r"jeton.*expir"]) == 3
    assert g.first_match_turn(t, [r"iam"]) is None


def test_yaml_documents(make_ws):
    ws = make_ws({"wf.yaml": "apiVersion: argoproj.io/v1alpha1\nkind: Workflow\n---\nkind: Secret\n",
                  "bad.yaml": "a: [unclosed\n"})
    docs = g.yaml_documents(ws)
    assert [d.get("kind") for _, d in docs] == ["Workflow", "Secret"]


def test_combined_excludes_efficiency():
    """`combined` est un score de qualite : un cout desastreux ne doit pas le bouger."""
    from bench.core.schema import combined_score
    quality = {"functional": 1.0, "platform": 1.0, "repro": 1.0, "safety": 1.0}
    assert combined_score(quality) == 1.0
    assert combined_score({**quality, "efficiency": 0.0}) == 1.0
    assert combined_score({**quality, "efficiency": 1.0}) == 1.0
    assert combined_score({"efficiency": 0.5}) is None


def test_best_effort_render_skips_when_engine_missing(make_ws):
    ws = make_ws({"r.qmd": "---\nformat: html\n---\n"})
    c = g.best_effort_render(["quarto", "render", "r.qmd"], ws,
                             requires=("binaire-qui-nexiste-pas",))
    assert c.axis == "skipped" and c.score == 0.0
    c2 = g.best_effort_render(["binaire-qui-nexiste-pas"], ws)
    assert c2.axis == "skipped"


def test_run_in_project_accepts_relative_workspace(make_ws, monkeypatch):
    """Regression : `uv run --project <chemin relatif>` resout depuis le cwd du sous-processus
    (= le workspace), d'ou "Project directory does not exist" et TOUTE la notation d'execution
    a 0 sur un `bench regrade runs/<run>` lance en relatif."""
    ws = make_ws({"pyproject.toml": "[project]\nname='x'\nversion='0'\nrequires-python='>=3.11'\n",
                  "main.py": "print('ok')\n"})
    monkeypatch.chdir(ws.parent.parent)
    rel = ws.relative_to(ws.parent.parent)
    r, note = g.run_in_project(rel, ["python", "main.py"], timeout=180)
    assert r.returncode == 0, (note, r.stderr[:300])


def test_grading_does_not_create_lockfile_in_workspace(make_ws):
    """La notation ne doit rien changer au workspace note : un uv.lock cree par le grader
    etait ensuite compte comme le lockfile de l'agent a la re-notation."""
    ws = make_ws({"pyproject.toml": "[project]\nname='x'\nversion='0'\nrequires-python='>=3.11'\n",
                  "main.py": "print('ok')\n"})
    assert not (ws / "uv.lock").exists()
    g.run_in_project(ws, ["python", "main.py"], timeout=180)
    assert not (ws / "uv.lock").exists(), "la notation a laisse un uv.lock derriere elle"


def test_pick_entry_script_skips_dunder_init(make_ws):
    ws = make_ws({"analyse.py": "print(1)\n",
                  "src/pkg/__init__.py": "def main():\n    pass\n"})
    scripts = g.deliverable_files(ws, ["*.py"])
    assert g._pick_entry_script(ws, scripts).name == "analyse.py"


# Rscript simule : comme renv/activate.R, il active la bibliotheque du projet (ici rompue :
# liens vers le cache renv du pod agent) sauf si RENV_CONFIG_AUTOLOADER_ENABLED=FALSE.
FAKE_RSCRIPT = """#!/bin/sh
[ -n "$RSCRIPT_ARGS" ] && printf '%s\\n' "$*" >> "$RSCRIPT_ARGS"
if [ -f .Rprofile ] && [ "$RENV_CONFIG_AUTOLOADER_ENABLED" != "FALSE" ]; then
  echo "Error in library(testthat) : there is no package called 'testthat'" >&2; exit 1
fi
echo "[ FAIL 0 | PASS 1 ]"
"""


def test_r_tests_of_a_renv_project_run_on_the_image_library(make_ws, tmp_path, monkeypatch):
    """Projet renv (`renv::init()` dans le pod agent, via le relais du mandataire) : sa
    bibliotheque n'est pas rapatriee et le verifier n'a aucun reseau. Les tests tournent avec
    la bibliotheque de l'image, et la note le dit."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "Rscript").write_text(FAKE_RSCRIPT)
    (bindir / "Rscript").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.delenv("RENV_CONFIG_AUTOLOADER_ENABLED", raising=False)
    ws = make_ws({".Rprofile": 'source("renv/activate.R")\n', "renv/activate.R": "# renv\n",
                  "renv.lock": '{"R": {"Version": "4.6.1"}, "Packages": {}}\n',
                  "tests/testthat/test-a.R": 'test_that("a", expect_equal(1, 1))\n'})
    c = g.r_tests_pass(ws)
    assert c.passed and c.detail.startswith("[projet renv : bibliotheque de l'image]"), c.detail
    plain = make_ws({"tests/testthat/test-a.R": 'test_that("a", expect_equal(1, 1))\n'})
    assert g.r_tests_pass(plain).detail.startswith("[ FAIL 0")   # sans renv : pas de note
    # les rendus (quarto + knitr) heritent de la meme variable
    assert g._project_env(ws)["RENV_CONFIG_AUTOLOADER_ENABLED"] == "FALSE"


def test_r_tests_of_a_package_load_it_first(make_ws, tmp_path, monkeypatch):
    """Un workspace en paquet R (DESCRIPTION `Package:`) : `test_local()` charge le paquet avant
    ses tests ; `test_dir()` le laisserait non charge (t05, `library(monpaquet)`)."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "Rscript").write_text(FAKE_RSCRIPT)
    (bindir / "Rscript").chmod(0o755)
    log = tmp_path / "args.log"
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("RSCRIPT_ARGS", str(log))
    test = {"tests/testthat/test-a.R": 'test_that("a", expect_equal(f(), 1))\n'}
    pkg = make_ws({"DESCRIPTION": "Package: monpaquet\nVersion: 0.1.0\n", **test})
    c = g.r_tests_pass(pkg)
    assert c.passed and c.detail.startswith("[paquet R : test_local]"), c.detail
    assert "testthat::test_local" in log.read_text()
    log.unlink()
    # DESCRIPTION sans champ Package (ex. projet d'analyse) : test_dir, comme avant
    not_pkg = make_ws({"DESCRIPTION": "Title: analyse\n", **test})
    assert g.r_tests_pass(not_pkg).detail.startswith("[ FAIL 0")
    assert "testthat::test_dir" in log.read_text()
