"""Pre-controle de l'agent (`check_model_credentials` de bench/agents.py, appele par `harbor run`
avant tout essai) : vrais executables simules et vrai serveur HTTP local, jamais de modele ni de
reseau externe."""
import http.server
import json
import stat
import threading
from pathlib import Path
from typing import ClassVar

import pytest
from harbor.agents.factory import AgentFactory
from harbor.models.trial.config import AgentConfig

from bench import agents
from bench.agents import (
    BenchClaudeCode,
    BenchOpenCode,
    ModelCheck,
    agent_mismatch,
    check_claude,
    check_opencode,
    claude_model_hint,
    undeclared_in_bench,
)

RES = Path(__file__).parent / "resources"


def _fake_claude(tmp_path, stdout: str, rc: int = 0, stderr: str = "") -> str:
    """Un faux binaire `claude` qui rend un flux stream-json donne, et trace ses arguments."""
    (tmp_path / "out.ndjson").write_text(stdout)
    (tmp_path / "err.txt").write_text(stderr)
    exe = tmp_path / "claude"
    exe.write_text(f'#!/bin/bash\nprintf \'%s\\n\' "$@" > "{tmp_path}/args.txt"\n'
                   f'env | grep -E "^CLAUDE_CONFIG_DIR=" > "{tmp_path}/env.txt"\n'
                   f'cat "{tmp_path}/out.ndjson"\ncat "{tmp_path}/err.txt" >&2\nexit {rc}\n')
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return str(exe)


def _ok_stream() -> str:
    return "\n".join(json.dumps(o) for o in (
        {"type": "assistant", "message": {"usage": {"input_tokens": 5, "output_tokens": 1},
                                          "content": [{"type": "text", "text": "OK"}]}},
        {"type": "result", "subtype": "success", "is_error": False, "result": "OK"}))


# ------------------------------------------------------------------ claude


def test_claude_ok(tmp_path):
    r = check_claude("claude-opus-5-5", {}, binary=_fake_claude(tmp_path, _ok_stream()))
    assert r.ok and not r.skipped and "claude-opus-5-5" in r.message
    args = (tmp_path / "args.txt").read_text().splitlines()
    # memes options qu'une cellule : headless, flux json, modele demande, config isolee, pas de MCP
    assert args[:2] == ["-p", "Reponds uniquement par le mot OK."]
    assert "--output-format" in args and "stream-json" in args
    assert args[args.index("--model") + 1] == "claude-opus-5-5"
    assert "--strict-mcp-config" in args and "--setting-sources" in args
    assert (tmp_path / "env.txt").read_text().startswith("CLAUDE_CONFIG_DIR=/")


def test_claude_error_message_is_reported_verbatim_from_the_real_sample(tmp_path):
    """Vraie sortie de `claude -p` v2.1.286 avec un jeton invalide (tests/resources)."""
    real = (RES / "claude_stream_auth_error.ndjson").read_text()
    r = check_claude("claude-opus-5-5", {}, binary=_fake_claude(tmp_path, real, rc=1))
    assert not r.ok
    assert "Failed to authenticate" in r.message and "401" in r.message
    assert "claude-opus-5-5" in r.message
    assert "ne ressemble pas" not in r.message             # identifiant valide : pas d'indice


def test_claude_wrong_model_id_gets_a_hint(tmp_path):
    real = (RES / "claude_stream_auth_error.ndjson").read_text()
    r = check_claude("opus-5.5", {}, binary=_fake_claude(tmp_path, real, rc=1))
    assert not r.ok
    assert "`opus-5.5` ne ressemble pas a un identifiant de modele Claude" in r.message
    assert "claude-opus-5-5" in r.message


def test_claude_without_result_uses_stderr(tmp_path):
    r = check_claude("claude-opus-5-5", {}, binary=_fake_claude(tmp_path, "", rc=3,
                                                            stderr="boom: segfault\n"))
    assert not r.ok and "boom: segfault" in r.message
    r2 = check_claude("claude-opus-5-5", {}, binary=_fake_claude(tmp_path, "", rc=3))
    assert not r2.ok and "code de sortie 3" in r2.message


def test_claude_missing_binary_is_skipped_not_failed(monkeypatch, tmp_path):
    r = check_claude("claude-opus-5-5", {}, binary="claude-binaire-introuvable")
    assert r.ok and r.skipped and "ignore" in r.message
    monkeypatch.setenv("HOME", str(tmp_path))        # ni ~/.local/bin/claude ni PATH
    assert check_claude("claude-opus-5-5", {"PATH": "/nulle-part"}).skipped


def test_claude_timeout(tmp_path, monkeypatch):
    exe = tmp_path / "claude"
    exe.write_text("#!/bin/bash\nsleep 30\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    r = check_claude("claude-opus-5-5", {}, binary=str(exe), timeout=1)
    assert not r.ok and "n'a pas repondu" in r.message


@pytest.mark.parametrize("model, hinted", [
    ("claude-opus-5-5", False), ("claude-haiku-4-5-20251001", False), ("opus", False),
    ("sonnet", False), ("haiku", False), ("opus[1m]", False),
    ("opus-5.5", True), ("opus 5.5", True), ("gpt-4", True), ("onyxia/qwen3", True), ("", True),
])
def test_model_hint(model, hinted):
    assert bool(claude_model_hint(model)) is hinted


# ------------------------------------------------------------------ opencode


class _Models(http.server.BaseHTTPRequestHandler):
    status: ClassVar[int] = 200
    body: ClassVar[object] = {"data": [{"id": "qwen3-8-27b"}, {"id": "gemma4-26b-moe"}]}
    seen_auth: ClassVar[list[str | None]] = []
    # completion d'un jeton (POST /chat/completions)
    chat_status: ClassVar[int] = 200
    chat_body: ClassVar[object] = {"choices": [{"message": {"content": "o"}}]}
    seen_chat: ClassVar[list[tuple[str, str | None, dict]]] = []

    def do_GET(self):
        type(self).seen_auth.append(self.headers.get("Authorization"))
        self.send_response(type(self).status)
        self.end_headers()
        if type(self).status == 200:
            self.wfile.write(json.dumps(type(self).body).encode())
        elif type(self).status == 999:
            pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        type(self).seen_chat.append((self.path, self.headers.get("Authorization"), payload))
        self.send_response(type(self).chat_status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(type(self).chat_body).encode())

    def log_message(self, *a):
        pass


def _onyxia(base_url: str) -> dict[str, str]:
    return {"OPENCODE_ONYXIA_BASE_URL": base_url, "OPENCODE_ONYXIA_API_KEY": "k"}


@pytest.fixture
def models_server():
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Models)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Models.status, _Models.seen_auth = 200, []
    _Models.body = {"data": [{"id": "qwen3-8-27b"}, {"id": "gemma4-26b-moe"}]}
    _Models.chat_status, _Models.seen_chat = 200, []
    _Models.chat_body = {"choices": [{"message": {"content": "o"}}]}
    yield f"http://127.0.0.1:{srv.server_port}/v1"
    srv.shutdown()


def test_opencode_ok_sends_the_key(models_server):
    r = check_opencode("onyxia/qwen3-8-27b", {"OPENCODE_ONYXIA_BASE_URL": models_server, "OPENCODE_ONYXIA_API_KEY": "sekret"})
    assert r.ok and not r.skipped and "qwen3-8-27b" in r.message and "repond" in r.message
    assert _Models.seen_auth == ["Bearer sekret"]
    # puis une seule completion d'un jeton, sur le modele, avec la meme cle
    [(path, auth, payload)] = _Models.seen_chat
    assert path == "/v1/chat/completions" and auth == "Bearer sekret"
    assert payload["model"] == "qwen3-8-27b" and payload["max_tokens"] == 1


def test_opencode_listed_model_that_does_not_answer_is_refused(models_server):
    """La passerelle listait qwen3-vl mais repondait `model not found` a toute completion."""
    _Models.chat_status = 404
    _Models.chat_body = {"error": {"message": 'litellm.NotFoundError: model not found: "qwen3-8-27b"',
                                   "code": "404"}}
    r = check_opencode("onyxia/qwen3-8-27b", _onyxia(models_server))
    assert not r.ok and "inutilisable" in r.message and "HTTP 404" in r.message
    assert "model not found" in r.message


@pytest.mark.parametrize("status, needle", [(500, "HTTP 500"), (401, "cle refusee")])
def test_opencode_completion_errors(models_server, status, needle):
    _Models.chat_status, _Models.chat_body = status, "boom"
    r = check_opencode("onyxia/qwen3-8-27b", _onyxia(models_server))
    assert not r.ok and needle in r.message


def test_opencode_unknown_model_lists_available(models_server):
    r = check_opencode("onyxia/qwen3-6-35b-moe", _onyxia(models_server))
    assert not r.ok and "qwen3-6-35b-moe" in r.message
    assert "gemma4-26b-moe" in r.message and "qwen3-8-27b" in r.message


@pytest.mark.parametrize("status, needle", [(401, "cle refusee"), (403, "cle refusee"),
                                            (500, "HTTP 500")])
def test_opencode_http_errors(models_server, status, needle):
    _Models.status = status
    r = check_opencode("onyxia/qwen3-8-27b", _onyxia(models_server))
    assert not r.ok and needle in r.message and f"HTTP {status}" in r.message


def test_opencode_endpoint_without_models_is_skipped(models_server):
    _Models.status = 404
    r = check_opencode("onyxia/qwen3-8-27b", _onyxia(models_server))
    assert r.ok and r.skipped and "404" in r.message
    assert _Models.seen_chat == []


def test_opencode_unreachable_and_missing_settings():
    r = check_opencode("onyxia/m", _onyxia("http://127.0.0.1:9/v1"))
    assert not r.ok and "injoignable" in r.message
    r2 = check_opencode("onyxia/m", {})
    assert not r2.ok and "manquants" in r2.message


def test_opencode_model_forms_and_other_providers():
    assert not check_opencode("sans-fournisseur", {}).ok
    r = check_opencode("autre/modele", _onyxia("http://127.0.0.1:9/v1"))
    assert r.ok and r.skipped                       # fournisseur inconnu du harnais : pas bloque


def test_opencode_model_list_shapes(models_server):
    _Models.body = [{"id": "qwen3-8-27b"}]                # liste nue au lieu de {"data": [...]}
    assert check_opencode("onyxia/qwen3-8-27b", _onyxia(models_server)).ok


# ------------------------------------------------------------------ mauvais agent pour ce modele


@pytest.mark.parametrize("agent, model, needle", [
    ("opencode", "opus", "--agent claude"),                       # le cas du run reel
    ("opencode", "claude-opus-5-5", "--agent claude"),
    ("opencode", "sonnet", "--agent claude"),
    ("claude", "onyxia/qwen3-8-27b", "--agent opencode"),
])
def test_agent_model_mismatch_is_caught_without_any_call(agent, model, needle, monkeypatch):
    cls = BenchOpenCode if agent == "opencode" else BenchClaudeCode
    monkeypatch.setattr(cls, "_check_model", classmethod(lambda *a: pytest.fail("appel inutile")))
    with pytest.raises(ValueError, match="aucun essai") as e:
        cls.check_model_credentials(None, kwargs={"model_name": model}, env={})
    assert needle in str(e.value) and f"`{model}`" in str(e.value)


@pytest.mark.parametrize("agent, model", [("opencode", "onyxia/qwen3-8-27b"),
                                          ("opencode", "onyxia/opus-like"),
                                          ("claude", "claude-opus-5-5"), ("claude", "opus")])
def test_consistent_agent_and_model_are_not_flagged(agent, model):
    assert agent_mismatch(agent, model) == ""


def test_opencode_model_served_but_not_declared_in_the_bench(models_server, tmp_path):
    """Liste par la passerelle mais absente de provider.onyxia.models : OpenCode l'a refuse (exit 1)."""
    (tmp_path / "c0_bare").mkdir()
    (tmp_path / "c0_bare" / "opencode.json").write_text(
        json.dumps({"provider": {"onyxia": {"models": {"gemma4-26b-moe": {}}}}}))
    r = check_opencode("onyxia/qwen3-8-27b", _onyxia(models_server), configs_dir=tmp_path)
    assert not r.ok and "non declare" in r.message and "gemma4-26b-moe" in r.message


def test_bench_declares_the_new_models():
    for m in ("qwen4-35b-moe", "inkling2-mini", "qwen3-8-27b", "gemma4-26b-moe", "glm-5-3-flash",
              "deepseek-4-1-flash"):
        assert undeclared_in_bench(m) == ""
    assert undeclared_in_bench("qwen3-6-35b-moe")
    assert undeclared_in_bench("qwen3-vl")          # retire de la plateforme (2026-12-21)


def test_custom_provider_preflight_uses_custom_env(models_server):
    env = {"OPENCODE_CUSTOM_BASE_URL": models_server, "OPENCODE_CUSTOM_API_KEY": "k"}
    res = check_opencode("custom/not-declared-anywhere", env)
    assert "absent" in res.message          # joint le serveur, modele inconnu : pas "non declare"
    del env["OPENCODE_CUSTOM_API_KEY"]
    assert "OPENCODE_CUSTOM_API_KEY" in check_opencode("custom/x", env).message


# ------------------------------------------------------------------ dans `harbor run`


@pytest.fixture
def fresh_cache(monkeypatch):
    monkeypatch.setattr(agents, "_CHECKED", set())


def _rungs(path: str, model: str, env: dict[str, str]) -> list[AgentConfig]:
    return [AgentConfig(import_path=path, model_name=model, env=env,
                        kwargs={"bench_config": c}) for c in ("C0", "C1", "C2", "C3", "C4")]


def test_harbor_preflight_checks_each_model_once_with_the_job_keys(models_server, fresh_cache,
                                                                   monkeypatch, capsys):
    """AgentFactory.run_preflight, comme `harbor run` pour chaque barreau : les cles sont celles
    de `agents[].env` resolues sur l'hote, et 5 barreaux = 1 appel a la passerelle."""
    monkeypatch.setenv("BENCH_TEST_GATEWAY", models_server)
    monkeypatch.setenv("BENCH_TEST_KEY", "cle-du-job-0123456789")
    env = {"OPENCODE_ONYXIA_BASE_URL": "${BENCH_TEST_GATEWAY}",
           "OPENCODE_ONYXIA_API_KEY": "${BENCH_TEST_KEY}"}
    _Models.body = {"data": [{"id": "qwen4-35b-moe"}]}
    for cfg in _rungs("bench.agents:BenchOpenCode", "onyxia/qwen4-35b-moe", env):
        AgentFactory.run_preflight(cfg)
    assert _Models.seen_auth == ["Bearer cle-du-job-0123456789"]
    err = capsys.readouterr().err
    assert err.count("[bench] pre-controle bench-opencode") == 1 and "cle-du-job" not in err


def test_harbor_preflight_refusal_is_a_value_error(models_server, fresh_cache):
    """ValueError : `harbor run` affiche le message et sort (code 1) avant le premier essai."""
    _Models.status = 401
    (cfg, *_) = _rungs("bench.agents:BenchOpenCode", "onyxia/qwen3-8-27b",
                       {"OPENCODE_ONYXIA_BASE_URL": models_server,
                        "OPENCODE_ONYXIA_API_KEY": "cle-refusee-0123456789"})
    with pytest.raises(ValueError, match="cle refusee"):
        AgentFactory.run_preflight(cfg)
    AgentFactory.run_preflight(cfg, skip_credential_checks=True)   # --skip-credential-checks


def test_claude_preflight_runs_the_trial_command(tmp_path, fresh_cache, monkeypatch):
    exe = _fake_claude(tmp_path, _ok_stream())
    monkeypatch.setattr(BenchClaudeCode, "_check_model",
                        classmethod(lambda cls, m, env, kw: check_claude(m, env, binary=exe)))
    (cfg, *_) = _rungs("bench.agents:BenchClaudeCode", "claude-opus-5-5",
                       {"CLAUDE_CODE_OAUTH_TOKEN": "jeton-factice-0123456789"})
    AgentFactory.run_preflight(cfg)
    args = (tmp_path / "args.txt").read_text().splitlines()
    trial = BenchClaudeCode(logs_dir=tmp_path, model_name="claude-opus-5-5", bench_config="C0")
    assert args == trial._argv("Reponds uniquement par le mot OK.")[1:]


def test_model_check_is_skipped_not_cached_on_failure(fresh_cache, monkeypatch):
    calls = []

    def check(cls, model, env, kwargs):
        calls.append(model)
        return ModelCheck(len(calls) > 1, "ok" if len(calls) > 1 else "refus")
    monkeypatch.setattr(BenchOpenCode, "_check_model", classmethod(check))
    with pytest.raises(ValueError):
        BenchOpenCode.check_model_credentials(None, kwargs={"model_name": "onyxia/m"}, env={})
    BenchOpenCode.check_model_credentials(None, kwargs={"model_name": "onyxia/m"}, env={})
    BenchOpenCode.check_model_credentials(None, kwargs={"model_name": "onyxia/m"}, env={})
    assert calls == ["onyxia/m", "onyxia/m"]
