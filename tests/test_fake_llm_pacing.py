"""Reponses lentes du faux modele (`FakeLLM(pace=...)`) : contenu et cadence du flux SSE.
Elles servent a mesurer la memoire d'opencode pendant qu'il attend le modele
(`scripts/opencode_memory_probe.py`)."""
import http.client
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import fake_llm
from fake_llm import FakeLLM, heredoc_command

TOOLS = [{"type": "function", "function": {"name": n, "parameters": {}}}
         for n in ("read", "bash")]


def _stream(fake: FakeLLM, messages: list[dict] | None = None) -> list[tuple[float, str]]:
    """(instant de reception depuis l'envoi, ligne non vide) de la reponse en streaming."""
    conn = http.client.HTTPConnection("127.0.0.1", fake.port, timeout=30)
    body = {"model": "m", "stream": True, "tools": TOOLS,
            "messages": messages or [{"role": "user", "content": "go"}]}
    t0 = time.monotonic()
    conn.request("POST", "/v1/chat/completions", json.dumps(body),
                 {"content-type": "application/json"})
    resp = conn.getresponse()
    lines = []
    while True:
        raw = resp.fp.readline()
        if not raw:
            break
        line = raw.decode().rstrip("\n")
        if line:
            lines.append((time.monotonic() - t0, line))
        if line == "data: [DONE]":
            break
    conn.close()
    return lines


def _deltas(lines):
    out = []
    for at, line in lines:
        if line.startswith("data: {"):
            for ch in json.loads(line[6:]).get("choices", []):
                out.append((at, ch["delta"], ch.get("finish_reason")))
    return out


def _arguments(deltas) -> dict:
    args = "".join(tc["function"].get("arguments", "")
                   for _, d, _ in deltas for tc in d.get("tool_calls", []))
    return json.loads(args)


@pytest.fixture
def started():
    fakes = []

    def start(**kw):
        f = FakeLLM(**kw).start()
        fakes.append(f)
        return f
    yield start
    for f in fakes:
        f.stop()


def test_reasoning_streams_thinking_then_a_chunked_heredoc_call(started):
    fake = started(pace="reasoning", pace_seconds=0.6)
    lines = _stream(fake)
    deltas = _deltas(lines)
    kinds = ["reasoning" if "reasoning_content" in d else
             "tool" if "tool_calls" in d else "other" for _, d, _ in deltas]
    first_tool = kinds.index("tool")
    assert kinds.count("reasoning") == 3          # 0.6 s * 0.5 * 10 jetons/s
    assert "tool" not in kinds[:first_tool] and "reasoning" not in kinds[first_tool:]
    pieces = [tc["function"]["arguments"] for _, d, _ in deltas for tc in d.get("tool_calls", [])]
    assert pieces[0] == "" and all(len(p) <= fake_llm.ARG_PIECE for p in pieces[1:])
    call = next(d["tool_calls"][0] for _, d, _ in deltas if "tool_calls" in d)
    assert call["function"]["name"] == "bash"
    assert _arguments(deltas)["command"] == heredoc_command()
    assert len(heredoc_command()) > 5000
    assert deltas[-1][2] == "tool_calls" and lines[-1][1] == "data: [DONE]"
    assert lines[-1][0] >= 0.5                     # la reponse dure bien ~pace_seconds
    assert fake.stream_log[0]["completed"] and fake.stream_log[0]["chunks"] > 1000


def test_fast_sends_the_same_tokens_quickly(started, monkeypatch):
    monkeypatch.setattr(fake_llm, "FAST_SECONDS", 0.2)
    slow = _deltas(_stream(started(pace="reasoning", pace_seconds=0.6)))
    fast_lines = _stream(started(pace="fast", pace_seconds=0.6))
    fast = _deltas(fast_lines)
    assert [d for _, d, _ in fast] == [d for _, d, _ in slow]
    assert fast_lines[-1][0] < 0.5


def test_silent_sends_nothing_until_the_end(started):
    lines = _stream(started(pace="silent", pace_seconds=0.5))
    assert lines[0][0] >= 0.45 and len(_deltas(lines)) == 2
    assert _arguments(_deltas(lines))["command"] == fake_llm.DEFAULT_COMMAND


def test_keepalive_sends_comments_and_empty_deltas(started):
    lines = _stream(started(pace="keepalive", pace_seconds=0.5))
    comments = [at for at, line in lines if line.startswith(":")]
    empties = [d for _, d, _ in _deltas(lines) if d == {"content": ""}]
    assert len(comments) == len(empties) == 5 and comments[0] < 0.2
    assert _arguments(_deltas(lines))["command"] == fake_llm.DEFAULT_COMMAND


def test_only_the_first_tooled_request_is_slow(started):
    fake = started(pace="silent", pace_seconds=5)
    after_tool = [{"role": "user", "content": "go"}, {"role": "tool", "content": "fait"}]
    lines = _stream(fake, after_tool)
    assert lines[-1][0] < 1 and _deltas(lines)[0][1]["content"] == fake.final_text
    assert fake.stream_log == []


def test_default_is_unpaced_and_unknown_pace_is_refused(started):
    lines = _stream(started())
    assert lines[-1][0] < 1 and len(_deltas(lines)) == 2
    with pytest.raises(ValueError, match="pace inconnu"):
        FakeLLM(pace="lent")
