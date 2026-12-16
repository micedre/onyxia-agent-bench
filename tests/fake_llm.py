"""Faux endpoint LLM, compatible OpenAI (chat completions) et Anthropic (Messages), en streaming
SSE, pour les tests d'agents :
aucun modele, aucun reseau, des reponses scriptees.

Scenario « ok » (par defaut) : a la premiere requete outillee, le modele appelle l'outil shell
(`bash`, ou `shell` selon la version d'opencode) avec `command` (ecrit et commite un fichier) ; une fois le resultat d'outil recu, il repond un
texte final. Les requetes sans outils (titre de session...) recoivent un court texte. Chaque corps
de requete est conserve (`requests`) pour verifier ce que l'agent a envoye (prompt systeme, modele).

Scenarios d'echec : `status=401` (cle refusee), `status=404` (modele inconnu), avec le message
d'erreur `error_message`.
"""
from __future__ import annotations

import http.server
import json
import threading
import urllib.parse
from dataclasses import dataclass, field

DEFAULT_COMMAND = ("printf 'ok\\n' > result.txt && git add result.txt && "
                   "git commit -qm 'resultat' && echo fait")
USAGE = {"prompt_tokens": 1200, "completion_tokens": 30, "total_tokens": 1230}


@dataclass
class FakeLLM:
    command: str = DEFAULT_COMMAND
    final_text: str = "Fichier result.txt ecrit et commite."
    status: int = 200
    error_message: str = "fake error"
    requests: list[dict] = field(default_factory=list)
    port: int = 0
    bind: str = "127.0.0.1"
    advertise: str = "127.0.0.1"     # adresse donnee aux agents (IP du pod pour un test cluster)
    _server: http.server.ThreadingHTTPServer | None = None

    @property
    def root_url(self) -> str:
        """Pour ANTHROPIC_BASE_URL (Claude Code ajoute /v1/messages)."""
        return f"http://{self.advertise}:{self.port}"

    @property
    def base_url(self) -> str:
        """Pour une API compatible OpenAI (opencode)."""
        return f"{self.root_url}/v1"

    def start(self) -> FakeLLM:
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0))
                                  or b"{}")
                fake.requests.append(body)
                if fake.status != 200:
                    self._json(fake.status, {"error": {"message": fake.error_message,
                                                       "type": "invalid_request_error",
                                                       "code": fake.status}})
                    return
                path = urllib.parse.urlsplit(self.path).path.rstrip("/")   # ?beta=true...
                if path.endswith("/messages/count_tokens"):
                    self._json(200, {"input_tokens": 1200})
                    return
                if path.endswith("/messages"):
                    self._anthropic(body)
                    return
                chunks = fake._reply(body)
                if not body.get("stream"):
                    self._json(200, _non_stream(chunks, body))
                    return
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("cache-control", "no-cache")
                self.end_headers()
                for c in chunks:
                    self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

            def _anthropic(self, body: dict):
                blocks = fake._anthropic_blocks(body)
                stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
                # un id par reponse : le parseur Claude compte les tours par message.id
                message = {"id": f"msg_bench_{len(fake.requests)}", "type": "message",
                           "role": "assistant",
                           "model": body.get("model", "fake"), "content": [],
                           "stop_reason": None, "stop_sequence": None,
                           "usage": {"input_tokens": USAGE["prompt_tokens"], "output_tokens": 1}}
                if not body.get("stream"):
                    self._json(200, {**message, "content": blocks, "stop_reason": stop,
                                     "usage": {"input_tokens": USAGE["prompt_tokens"],
                                               "output_tokens": USAGE["completion_tokens"]}})
                    return
                events = [("message_start", {"type": "message_start", "message": message})]
                for i, b in enumerate(blocks):
                    if b["type"] == "text":
                        start = {"type": "text", "text": ""}
                        delta = {"type": "text_delta", "text": b["text"]}
                    else:
                        start = {**b, "input": {}}
                        delta = {"type": "input_json_delta", "partial_json": json.dumps(b["input"])}
                    events += [("content_block_start", {"type": "content_block_start", "index": i,
                                                        "content_block": start}),
                               ("content_block_delta", {"type": "content_block_delta", "index": i,
                                                        "delta": delta}),
                               ("content_block_stop", {"type": "content_block_stop", "index": i})]
                events += [("message_delta", {"type": "message_delta",
                                              "delta": {"stop_reason": stop, "stop_sequence": None},
                                              "usage": {"output_tokens": USAGE["completion_tokens"]}}),
                           ("message_stop", {"type": "message_stop"})]
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                for name, data in events:
                    self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())

            def do_GET(self):
                self._json(200, {"object": "list", "data": []})

            def _json(self, status: int, obj: dict):
                raw = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        self._server = http.server.ThreadingHTTPServer((self.bind, self.port), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    # ------------------------------------------------------------------ reponses
    def _reply(self, body: dict) -> list[dict]:
        model = body.get("model", "fake")
        has_tool_result = any(m.get("role") == "tool" for m in body.get("messages", []))
        if body.get("tools") and not has_tool_result:
            names = [t.get("function", {}).get("name") for t in body["tools"]]
            tool = next((n for n in ("bash", "shell") if n in names), names[0])
            call = {"index": 0, "id": "call_bench_1", "type": "function",
                    "function": {"name": tool, "arguments": json.dumps(
                        {"command": self.command, "description": "Ecrire le resultat"})}}
            return [_chunk(model, {"role": "assistant", "tool_calls": [call]}),
                    _chunk(model, {}, "tool_calls"), _usage(model)]
        text = self.final_text if body.get("tools") else "Titre de test"
        return [_chunk(model, {"role": "assistant", "content": text}),
                _chunk(model, {}, "stop"), _usage(model)]


    def _anthropic_blocks(self, body: dict) -> list[dict]:
        """Meme scenario, format Anthropic Messages (Claude Code)."""
        tools = [t.get("name") for t in body.get("tools", [])]
        has_tool_result = any(
            isinstance(m.get("content"), list)
            and any(c.get("type") == "tool_result" for c in m["content"])
            for m in body.get("messages", []))
        if "Bash" in tools and not has_tool_result:
            return [{"type": "tool_use", "id": "toolu_bench_1", "name": "Bash",
                     "input": {"command": self.command, "description": "Ecrire le resultat"}}]
        return [{"type": "text", "text": self.final_text if tools else "Titre de test"}]


def _chunk(model: str, delta: dict, finish: str | None = None) -> dict:
    return {"id": "chatcmpl-bench", "object": "chat.completion.chunk", "created": 0,
            "model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _usage(model: str) -> dict:
    return {"id": "chatcmpl-bench", "object": "chat.completion.chunk", "created": 0,
            "model": model, "choices": [], "usage": USAGE}


def _non_stream(chunks: list[dict], body: dict) -> dict:
    message: dict = {"role": "assistant", "content": None}
    finish = "stop"
    for c in chunks:
        for ch in c.get("choices", []):
            d = ch.get("delta", {})
            if "content" in d:
                message["content"] = d["content"]
            if "tool_calls" in d:
                message["tool_calls"] = [{k: v for k, v in tc.items() if k != "index"}
                                         for tc in d["tool_calls"]]
            finish = ch.get("finish_reason") or finish
    return {"id": "chatcmpl-bench", "object": "chat.completion", "created": 0,
            "model": body.get("model", "fake"),
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": USAGE}
