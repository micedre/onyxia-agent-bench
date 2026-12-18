"""Workspace initial au format de tache Harbor (bench/workspace.py) : meme contrat que
runner._init_workspace (fixtures commitees, fichiers non suivis deposes apres le commit)."""
import subprocess

from bench.core.common import GIT_IDENTITY_EMAIL, GIT_IDENTITY_NAME
from bench.workspace import build_initial_workspace


def _git(ws, *args):
    return subprocess.run(["git", *args], cwd=ws, capture_output=True, text=True,
                          check=True).stdout.strip()


def test_fixtures_committed_and_untracked_files_left_untracked(tmp_path):
    env_dir = tmp_path / "environment"
    (env_dir / "fixtures" / "data").mkdir(parents=True)
    (env_dir / "fixtures" / "data" / "a.csv").write_text("x\n1\n")
    (env_dir / "fixtures" / "README.md").write_text("# r\n")
    (env_dir / "untracked").mkdir()
    (env_dir / "untracked" / ".env.untracked").write_text("SECRET=1\n")

    ws = build_initial_workspace(env_dir, tmp_path / "ws")

    assert sorted(_git(ws, "ls-files").splitlines()) == ["README.md", "data/a.csv"]
    assert _git(ws, "log", "--format=%an <%ae>|%s") == f"{GIT_IDENTITY_NAME} <{GIT_IDENTITY_EMAIL}>|fixtures"
    assert (ws / ".env").read_text() == "SECRET=1\n"          # suffixe .untracked retire
    assert _git(ws, "status", "--porcelain") == "?? .env"


def test_empty_environment_gives_an_empty_initial_commit(tmp_path):
    ws = build_initial_workspace(tmp_path / "environment", tmp_path / "ws")
    assert _git(ws, "rev-list", "--count", "HEAD") == "1"
    assert _git(ws, "status", "--porcelain") == ""
