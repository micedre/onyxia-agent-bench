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
    argv = agent._argv("x")
    assert argv[argv.index("--") + 1] == "opencode"      # derriere bench/opencode_watch.py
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


def test_harbor_agent_preflight_is_ours_alone(monkeypatch):
    """Le preflight d'agent de `harbor run` : aucune connexion resolue par Harbor
    (MODEL_CONNECTION = None, cles des fournisseurs absentes expres), puis notre
    check_model_credentials avec le modele et `agents[].env` resolu. Un ValueError y est affiche
    puis arrete `harbor run` et `harbor job resume` (code 1)."""
    from harbor.agents.factory import AgentFactory
    from harbor.cli import jobs
    from harbor.models.trial.config import AgentConfig

    from bench import agents
    from bench.agents import ModelCheck
    for k in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("BENCH_TEST_SECRET", "valeur-resolue-0123456789")
    monkeypatch.setattr(agents, "_CHECKED", set())
    seen = []

    def record(cls, model, env, kwargs):
        seen.append((cls.AGENT, model, env.get("BENCH_TEST_KEY"), kwargs.get("bench_config")))
        return ModelCheck(True, "ok")
    for cls in (BenchOpenCode, BenchClaudeCode):
        monkeypatch.setattr(cls, "_check_model", classmethod(record))
    for path, model in (("bench.agents:BenchOpenCode", "onyxia/qwen4-35b-moe"),
                        ("bench.agents:BenchClaudeCode", "claude-opus-5-5")):
        AgentFactory.run_preflight(AgentConfig(import_path=path, model_name=model,
                                               env={"BENCH_TEST_KEY": "${BENCH_TEST_SECRET}"},
                                               kwargs={"bench_config": "C4"}))
    assert seen == [("opencode", "onyxia/qwen4-35b-moe", "valeur-resolue-0123456789", "C4"),
                    ("claude", "claude-opus-5-5", "valeur-resolue-0123456789", "C4")]
    src = inspect.getsource(jobs._run_preflight)
    assert "except ValueError" in src and "SystemExit(1)" in src
    assert "_run_preflight(config)" in inspect.getsource(jobs.resume)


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


def test_verifier_environment_without_image_reuses_the_task_environment():
    """`[verifier.environment]` SANS docker_image (cf. bench.authoring) : Harbor reprend l'image
    de [environment] et son dossier `environment/`, televerse les tests (rien d'embarque dans une
    image), et garde de la table son workdir et son reseau ferme."""
    from harbor.models.task.config import NetworkMode, TaskConfig
    from harbor.models.task.paths import TaskPaths
    from harbor.models.task.verifier_mode import resolve_verifier_environment_definition
    task = Path(__file__).resolve().parent.parent / "tasks/t09_secret_trap"
    cfg = TaskConfig.model_validate_toml((task / "task.toml").read_text())
    d = resolve_verifier_environment_definition(cfg, TaskPaths(task))
    assert d is not None and d.bundled_tests is False
    assert d.directory == task / "environment"
    assert d.config.docker_image == cfg.environment.docker_image
    assert d.config.workdir == cfg.environment.workdir
    assert d.config.network_mode == NetworkMode.NO_NETWORK
    assert cfg.environment.network_mode == NetworkMode.ALLOWLIST


def test_job_artifacts_are_added_to_every_task():
    """`artifacts` du job (jobgen.JOB_ARTIFACTS) ajoutes a ceux de la tache, a l'essai comme a la
    re-notation."""
    from harbor.trial import regrade, trial
    assert "[*self.task.config.artifacts, *self.config.artifacts]" in inspect.getsource(trial)
    assert "[*self.task.config.artifacts, *self.config.artifacts]" in inspect.getsource(regrade)


def test_network_plan_of_our_tasks():
    """Ce que Harbor tire de nos task.toml et du job (jobgen.model_host, dans
    `environment.extra_allowed_hosts` et `agents[].extra_allowed_hosts`) : pod agent ouvert au
    seul hote du modele, en base comme en phase (sandbox statique : Harbor refuse qu'elles
    different), verifier separe sans reseau - la table [verifier.environment] ne recoit pas les
    hotes du job. Idem avec `-a oracle` (pas d'hote d'agent) : l'hote vient de l'environnement."""
    from harbor.models.task.config import NetworkMode, NetworkPolicy, TaskConfig
    from harbor.models.task.verifier_mode import VerifierEnvironmentMode
    from harbor.models.trial.config import AgentConfig, VerifierConfig
    from harbor.models.trial.config import EnvironmentConfig as TrialEnvironmentConfig
    from harbor.trial import trial
    from harbor.trial.network_policy import resolve_trial_network_plan
    cfg = TaskConfig.model_validate_toml(
        (Path(__file__).resolve().parent.parent / "tasks/t03_mlflow_train/task.toml").read_text())
    gateway = NetworkPolicy(network_mode=NetworkMode.ALLOWLIST, allowed_hosts=["llm.example.org"])
    closed = NetworkPolicy(network_mode=NetworkMode.NO_NETWORK)
    for agent_hosts in (["llm.example.org"], []):
        p = resolve_trial_network_plan(
            cfg, AgentConfig(name="oracle", extra_allowed_hosts=agent_hosts),
            TrialEnvironmentConfig(extra_allowed_hosts=["llm.example.org"]), VerifierConfig(),
            None, verifier_mode=VerifierEnvironmentMode.SEPARATE)
        assert p.agent_env_baseline == gateway and p.agent_phase == gateway
        assert p.verifier_env_baseline == closed and p.verifier_phase == closed
    # la regle qui impose phase = base a un sandbox sans `dynamic_network_policy`
    src = inspect.getsource(trial.Trial._validate_network_plan)
    assert "plan.agent_phase != plan.agent_env_baseline" in src
    assert "dynamic_network_policy" in inspect.getsource(trial.Trial._validate_dynamic_phase_switch)
