"""Contrat avec Harbor : ce que bench/agents.py herite des agents fournis par Harbor, et
les noms de fichiers ou de cles sur lesquels le banc s'appuie. Ces tests doivent casser a la
moindre montee de version qui change l'un de ces points (la version est epinglee)."""
from __future__ import annotations

import inspect
from importlib.metadata import version
from pathlib import Path, PurePosixPath

from harbor.agents.installed.base import BaseInstalledAgent
from harbor.agents.installed.claude_code import ClaudeCode
from harbor.agents.installed.opencode import OpenCode
from harbor.agents.installed.opencode_v2 import OpenCodeV2
from harbor.models.agent.context import AgentContext
from harbor.models.job.result import JobStats
from harbor.models.trial.paths import EnvironmentPaths

from bench.agents import TRANSCRIPT, BenchClaudeCode, BenchOpenCode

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
    """OpenCodeV2.populate_context_post_run lit `logs_dir/_OUTPUT_FILENAME` (par le
    `_parse_stdout` d'OpenCode) : notre transcript."""
    assert "super()._parse_stdout()" in inspect.getsource(OpenCodeV2._parse_stdout)
    assert "self._OUTPUT_FILENAME" in inspect.getsource(OpenCode._parse_stdout)
    (tmp_path / TRANSCRIPT).write_text((RES / "opencode_run_sample.ndjson").read_text())
    agent = BenchOpenCode(logs_dir=tmp_path, model_name="onyxia/qwen4-35b-moe",
                          bench_config="C0")
    ctx = AgentContext()
    agent.populate_context_post_run(ctx)
    assert ctx.n_input_tokens and (tmp_path / "trajectory.json").exists()


def test_opencode_is_the_2x_agent():
    """BenchOpenCode herite d'OpenCodeV2 : version lue sur le binaire que lance run()
    (`opencode` du PATH), 1.x refusee par parse_version (-> None dans _detect_version)."""
    assert issubclass(BenchOpenCode, OpenCodeV2)
    agent = BenchOpenCode(logs_dir=Path("x"), model_name="onyxia/qwen4-35b-moe",
                          bench_config="C0")
    assert agent.get_version_command() == "opencode --version"
    assert agent._argv("x")[0] == "opencode"
    assert agent.parse_version("opencode v2.6.1\n") == "2.6.1"
    for old in ("1.18.29", "opencode v1.18.29"):
        try:
            agent.parse_version(old)
        except ValueError:
            continue
        raise AssertionError(f"{old} accepte")
    assert "except Exception" in inspect.getsource(BaseInstalledAgent._detect_version)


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
    for path, model in (("bench.agents:BenchOpenCode", "onyxia/qwen4-35b-moe"),
                        ("bench.agents:BenchClaudeCode", "claude-opus-5-5")):
        AgentFactory.run_preflight(AgentConfig(import_path=path, model_name=model,
                                               kwargs={"bench_config": "C4"}))


def test_session_names_give_the_sandbox_role():
    """bench.core.common.detect_role : `{trial}__env` = agent, tout le reste = verifier."""
    from harbor.trial.trial import Trial

    from bench.core.common import detect_role
    assert 'session_id=f"{self.config.trial_name}__env"' in inspect.getsource(Trial)
    src = inspect.getsource(Trial._separate_verifier_session_id)
    assert 'f"{self.config.trial_name}__verifier__{key}"' in src
    # troncature : prefixe + `__<empreinte hexadecimale>`, jamais un suffixe `__env`
    assert 'suffix = f"__{digest}"' in src and "hexdigest()[:8]" in src
    assert detect_role("t__abc__env") == "agent"
    assert detect_role("t__abc__verifier__default") == "verifier"


def test_verifier_environment_is_a_copy_of_the_task_environment():
    """Sans [verifier.environment], le verifier separe reprend [environment] tout entier (image
    ET workdir) : nos task.toml n'en declarent pas."""
    from harbor.models.task.config import TaskConfig
    from harbor.models.task.verifier_mode import resolve_effective_verifier_env_config
    cfg = TaskConfig.model_validate_toml(
        (Path(__file__).resolve().parent.parent / "tasks/t09_secret_trap/task.toml").read_text())
    assert cfg.verifier.environment is None
    v = resolve_effective_verifier_env_config(cfg, None)
    assert v is not None and v is not cfg.environment
    assert (v.docker_image, v.workdir) == (cfg.environment.docker_image, cfg.environment.workdir)


def test_job_artifacts_are_added_to_every_task():
    """`artifacts` du job (jobgen.JOB_ARTIFACTS) ajoutes a ceux de la tache, a l'essai comme a la
    re-notation."""
    from harbor.trial import regrade, trial
    assert "[*self.task.config.artifacts, *self.config.artifacts]" in inspect.getsource(trial)
    assert "[*self.task.config.artifacts, *self.config.artifacts]" in inspect.getsource(regrade)
