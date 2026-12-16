"""Contrat avec Harbor : ce que bench/harbor/agents.py herite des agents fournis par Harbor, et
les noms de fichiers ou de cles sur lesquels le banc s'appuie. Ces tests doivent casser a la
moindre montee de version qui change l'un de ces points (la version est epinglee)."""
from __future__ import annotations

import inspect
from importlib.metadata import version
from pathlib import Path, PurePosixPath

from harbor.agents.installed.base import BaseInstalledAgent
from harbor.agents.installed.claude_code import ClaudeCode
from harbor.agents.installed.opencode import OpenCode
from harbor.models.agent.context import AgentContext
from harbor.models.job.result import JobStats
from harbor.models.trial.paths import EnvironmentPaths

from bench.harbor.agents import TRANSCRIPT, BenchClaudeCode, BenchOpenCode

RES = Path(__file__).resolve().parent / "resources"


def test_harbor_version_is_pinned():
    assert version("harbor") == "0.28.0"


def test_environment_paths():
    p = EnvironmentPaths()
    assert p.agent_dir == PurePosixPath("/logs/agent")
    assert p.verifier_dir == PurePosixPath("/logs/verifier")
    assert p.tests_dir == PurePosixPath("/tests")


def test_setup_skips_install_then_configures():
    """skip_install : install() n'est pas appele, configure() l'est toujours, puis la version
    est lue dans l'environnement (BaseInstalledAgent.setup)."""
    src = inspect.getsource(BaseInstalledAgent.setup)
    assert "self._skip_install" in src and "await self.configure(environment)" in src
    assert "_detect_version" in src


def test_opencode_trajectory_reads_our_transcript(tmp_path):
    """OpenCode.populate_context_post_run lit `logs_dir/_OUTPUT_FILENAME` : notre transcript."""
    assert "self._OUTPUT_FILENAME" in inspect.getsource(OpenCode._parse_stdout)
    (tmp_path / TRANSCRIPT).write_text((RES / "opencode_run_sample.ndjson").read_text())
    agent = BenchOpenCode(logs_dir=tmp_path, model_name="onyxia/qwen4-35b-moe",
                          bench_config="C0")
    ctx = AgentContext()
    agent.populate_context_post_run(ctx)
    assert ctx.n_input_tokens and (tmp_path / "trajectory.json").exists()


def test_claude_context_falls_back_to_our_parser(tmp_path):
    """Sans session persistee, ClaudeCode ne trouve rien ; nos tokens prennent le relais."""
    (tmp_path / TRANSCRIPT).write_text((RES / "claude_stream_success.ndjson").read_text())
    agent = BenchClaudeCode(logs_dir=tmp_path, model_name="claude-opus-5-5", bench_config="C0")
    ctx = AgentContext()
    agent.populate_context_post_run(ctx)
    assert ctx.n_input_tokens and ctx.n_input_tokens > 0


def test_claude_classifier_filters_on_the_stream_json_flag():
    assert '"--output-format=stream-json" not in command' in inspect.getsource(
        ClaudeCode._classify_exec_error)
    assert "--output-format=stream-json" in BenchClaudeCode.CLASSIFY_COMMAND


def test_job_stats_are_keyed_by_agent_info_name():
    """D'ou un nom d'agent par barreau (to_agent_info) : sinon C0..C4 se melangent."""
    assert "trial_result.agent_info.name" in inspect.getsource(JobStats.increment)
    assert JobStats.format_agent_evals_key("bench-opencode-C4", "m", "d") == \
        "bench-opencode-C4__m__d"


def test_harbor_agent_preflight_accepts_both_agents(monkeypatch):
    """Le preflight d'agent de `harbor run` (resolution de connexion + controle des cles) ne
    doit rien exiger : les cles sont l'affaire du sandbox. Cle Claude absente expres."""
    from harbor.agents.factory import AgentFactory
    from harbor.models.trial.config import AgentConfig
    for k in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    for path, model in (("bench.harbor.agents:BenchOpenCode", "onyxia/qwen4-35b-moe"),
                        ("bench.harbor.agents:BenchClaudeCode", "claude-opus-5-5")):
        AgentFactory.run_preflight(AgentConfig(import_path=path, model_name=model,
                                               kwargs={"bench_config": "C4"}))
