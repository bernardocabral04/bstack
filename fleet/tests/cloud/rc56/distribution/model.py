"""Modelo sintético em loopback para as CLIs reais do Claude e do Codex.

Segue sempre o mesmo guião: abre a skill do Fleet que o cliente lhe anunciou, corre o primeiro comando em bloco
de código que leu nela e responde com o resultado. Não sabe de antemão o nome da skill nem o comando.
"""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SKILL_ID = re.compile(r"\bfleet:[a-z][a-z0-9-]*")
# O Codex anuncia as skills com caminhos curtos e uma tabela de raízes.
SKILL_FILE = re.compile(r"- fleet:[a-z0-9-]+:.*?\(file: (r\d+)(/[^)\s]+/SKILL\.md)\)")
COMMAND = re.compile(r"```[^\n]*\n(fleet [^\n]+)")


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from strings(v)


def text(node):
    return "\n".join(strings(node))


class Model:
    """Regista o que cada cliente recebeu e pediu, sem guardar os pedidos."""

    def __init__(self):
        self.seen = {}
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.reply(200, b'{"data": [], "models": []}', "application/json")

            do_HEAD = do_GET

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if self.path.split("?")[0].endswith("/messages"):
                    self.reply(200, model.claude(body), "text/event-stream")
                elif self.path.split("?")[0].endswith("/responses"):
                    self.reply(200, model.codex(body), "text/event-stream")
                else:
                    self.reply(200, b'{"input_tokens": 1}', "application/json")

            def reply(self, code, data, kind):
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def claude(self, body):
        tools = {t.get("name") for t in body.get("tools") or []}
        results = [b for m in body["messages"] if isinstance(m["content"], list) for b in m["content"] if b.get("type") == "tool_result"]
        block, stop = {"type": "text", "text": "ok"}, "end_turn"
        if {"Skill", "Bash"} <= tools:
            if not results:
                found = SKILL_ID.search(text([body.get("system"), body["messages"], body["tools"]]))
                if found:
                    self.seen["listed"] = found[0]
                    block = {"type": "tool_use", "id": "toolu_1", "name": "Skill", "input": {"skill": found[0]}}
            elif len(results) == 1:
                found = COMMAND.search(text(body["messages"]))
                if found:
                    self.seen["command"] = found[1]
                    block = {"type": "tool_use", "id": "toolu_2", "name": "Bash", "input": {"command": found[1], "description": "Consulta o Fleet"}}
            else:
                self.seen["result"] = text(results[-1].get("content"))
                block = {"type": "text", "text": self.seen["result"]}
            stop = "tool_use" if block["type"] == "tool_use" else stop
        usage = {"input_tokens": 1, "output_tokens": 1}
        if block["type"] == "text":
            start, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": block["text"]}
        else:
            start, delta = dict(block, input={}), {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        return sse([
            {"type": "message_start", "message": {"id": "msg_1", "type": "message", "role": "assistant", "model": body.get("model"),
                                                  "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}},
            {"type": "content_block_start", "index": 0, "content_block": start},
            {"type": "content_block_delta", "index": 0, "delta": delta},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": usage},
            {"type": "message_stop"}])

    def codex(self, body):
        results = [i for i in body["input"] if i.get("type") in ("function_call_output", "custom_tool_call_output")]
        names = {t.get("name"): t for t in body.get("tools") or []}
        command = None
        if not results:
            heard = text([body.get("instructions"), body["input"]])
            found = SKILL_FILE.search(heard)
            root = found and re.search(rf"^- `{found[1]}` = `([^`]+)`", heard, re.M)
            if root:
                self.seen["listed"] = found[0].split(": ")[0].removeprefix("- ")
                command = f"cat '{root[1]}{found[2]}'"
        elif len(results) == 1:
            found = COMMAND.search(text(results[0]["output"]))
            if found:
                self.seen["command"] = command = found[1]
        else:
            self.seen["result"] = text(results[-1]["output"])
        item = {"type": "message", "role": "assistant", "id": "msg_1", "content": [{"type": "output_text", "text": self.seen.get("result", "ok")}]}
        if command:
            name = next((n for n in ("exec_command", "shell_command", "shell") if n in names), None)
            args = {"cmd": command} if name == "exec_command" else {"command": command if name == "shell_command" else ["/bin/sh", "-c", command]}
            item = {"type": "function_call", "id": f"fc_{len(results)}", "call_id": f"call_{len(results)}", "name": name, "arguments": json.dumps(args)}
        done = {"id": "resp_1", "usage": {"input_tokens": 1, "input_tokens_details": None, "output_tokens": 1, "output_tokens_details": None, "total_tokens": 2}}
        return sse([{"type": "response.created", "response": {"id": "resp_1"}},
                    {"type": "response.output_item.done", "output_index": 0, "item": item},
                    {"type": "response.completed", "response": done}])


def sse(events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()
