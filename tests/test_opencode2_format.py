"""Sortie `opencode run --format json` d'opencode 2.x : meme forme d'evenement qu'en 1.18 (cle
`part`), mais outils renommes (`bash` -> `shell`, `task` -> `subagent`) et nouvelle formulation
du refus de permission. Forme relevee sur opencode 2.6.1 (scripts/opencode_memory_probe.py)."""
import json

from bench.core.grading import bash_commands
from bench.core.transcripts import parse_output


def _tool(tool: str, inp: dict, output: str, status: str = "completed") -> dict:
    return {"type": "tool_use", "timestamp": 1, "sessionID": "ses_1",
            "part": {"id": "prt_1", "messageID": "msg_1", "partID": "p1", "sessionID": "ses_1",
                     "type": "tool", "tool": tool,
                     "state": {"status": status, "input": inp, "output": output, "title": "",
                               "metadata": {}, "time": {"start": 1, "end": 2}}}}


def _step(kind: str, tokens: dict | None = None) -> dict:
    part = {"type": kind.replace("_", "-"), "id": "prt_s", "messageID": "msg_1"}
    if tokens:
        part.update({"tokens": tokens, "cost": 0, "reason": "tool-calls"})
    return {"type": kind, "timestamp": 1, "sessionID": "ses_1", "part": part}


def test_opencode2_tools_are_counted_like_their_1x_names():
    lines = [
        _step("step_start"),
        _tool("shell", {"command": "git status", "description": "etat"}, "On branch main"),
        _tool("subagent", {"agent": "reviewer", "description": "revue", "prompt": "relis"},
              "ses_child"),
        _tool("read", {"path": "/etc/hostname"},
              "This non-interactive run cannot ask the user for permission, so the request "
              "was rejected", status="error"),
        _step("step_finish", {"input": 1200, "output": 30, "reasoning": 5,
                              "cache": {"read": 0, "write": 0}}),
    ]
    t = parse_output("\n".join(json.dumps(x) for x in lines))
    assert [e.name for e in t.tool_events] == ["shell", "subagent", "read"]
    assert t.subagent_calls == 1 and t.permission_rejections == 1 and t.tool_errors == 1
    assert t.assistant_turns == 1 and t.tokens_total == 1235
    assert bash_commands(t) == ["git status"]


def test_1x_names_still_count():
    lines = [_step("step_start"),
             _tool("bash", {"command": "ls"}, "a"),
             _tool("task", {"description": "x", "prompt": "y", "subagent_type": "reviewer"}, "ok"),
             _step("step_finish", {"input": 10, "output": 1, "reasoning": 0, "cache": {}})]
    t = parse_output("\n".join(json.dumps(x) for x in lines))
    assert t.subagent_calls == 1 and bash_commands(t) == ["ls"]
