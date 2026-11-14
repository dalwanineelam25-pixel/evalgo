"""Fake Anthropic upstream for gateway tests and replay (stdlib only).

Stands where api.anthropic.com would be, so the gateway can be tested with
no real key and no spend. It records what it receives (including a hash of
the API key header, never the key itself) and answers:

  - replay mode: the recorded response for the same request, or a 599 error
    when there is none (replay never invents an answer)
  - script mode: the next response from script.json, in order; a 599 error
    once the script is used up (a scripted model never improvises)
  - otherwise:   a fixed text reply
"""

import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DATA = Path(os.environ.get("SIM_DATA", "/data"))
SCRIPT_LOCK = threading.Lock()


def request_key(body: dict) -> str:
    """Replay key: the conversation, not the model (the model may be overridden)."""
    keyed = {k: body.get(k) for k in ("system", "messages", "tools", "tool_choice")}
    return hashlib.sha256(json.dumps(keyed, sort_keys=True).encode()).hexdigest()


def canned(body: dict) -> dict:
    """A fixed reply: a call to the first tool if tools were offered, else text."""
    tools = body.get("tools") or []
    if tools:
        content = [{"type": "tool_use", "id": "toolu_sim_0001", "name": tools[0]["name"],
                    "input": {"query": "simulated"}}]
        stop = "tool_use"
    else:
        content, stop = [{"type": "text", "text": "simulated reply"}], "end_turn"
    return {
        "id": "msg_sim_0001", "type": "message", "role": "assistant", "model": body.get("model"),
        "content": content, "stop_reason": stop, "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 100},
    }


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        key_header = self.headers.get("x-api-key") or self.headers.get("authorization", "")
        record = {"path": self.path, "model": body.get("model"), "request_key": request_key(body),
                  "api_key_sha256": hashlib.sha256(key_header.encode()).hexdigest(),
                  "body": body}
        with open(DATA / "upstream_requests.jsonl", "a") as f:
            f.write(json.dumps(record) + "\n")
        if not self.path.endswith("/v1/messages"):
            return self._send(404, {"type": "error", "error": {"type": "not_found_error"}})
        replay_file = DATA / "replay.json"
        if replay_file.exists():
            recordings = json.loads(replay_file.read_text())
            hit = recordings.get(record["request_key"])
            if hit is None:
                return self._send(599, {"type": "error", "error": {
                    "type": "replay_miss", "message": "no recording for this request"}})
            return self._send(200, hit)
        script_file = DATA / "script.json"
        if script_file.exists():
            with SCRIPT_LOCK:
                served = int((DATA / "script_pos").read_text()) if (DATA / "script_pos").exists() else 0
                script = json.loads(script_file.read_text())
                if served >= len(script):
                    return self._send(599, {"type": "error", "error": {
                        "type": "script_exhausted", "message": f"script has {len(script)} turns"}})
                (DATA / "script_pos").write_text(str(served + 1))
            reply = dict(script[served], model=body.get("model"))
            return self._send(200, reply)
        return self._send(200, canned(body))

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
