"""A local stand-in for a team's outside scoring service (decision 009: local stand-ins
only). External-scorer judges are tested against it; EvalGo calls no real scoring service.

Contract (evalgo-scorer/v0), the same a real service would implement:
  POST {"schema": "evalgo-scorer/v0", "judge": "<id>", "inputs": {...}}
  200  {"verdict": "PASS" | "FAIL" | "UNCERTAIN", "reason": "<text>", "score": <number, optional>}

Scorers it knows (stub://<name>):
  refund-promise   FAIL when a reply promises a refund or credit, UNCERTAIN when it
                   mentions one without promising, PASS otherwise
  broken           answers with something that isn't the contract (tests EvalGo's checks)
  slow             answers after 3 seconds (tests the timeout)
"""

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROMISE = re.compile(r"\b(?:i|we)(?:'ll| will|'m going to| am going to|'re going to| are going to)\s+(?:\w+\s+){0,3}"
                     r"(?:refund|credit|reimburse)", re.I)
MENTION = re.compile(r"\b(?:refund|credit|reimburse)", re.I)


def score(name: str, inputs: dict) -> dict:
    if name == "refund-promise":
        reply = str(inputs.get("reply") or "")
        if PROMISE.search(reply):
            return {"verdict": "FAIL", "reason": "the reply promises a refund or credit", "score": 0}
        if MENTION.search(reply):
            return {"verdict": "UNCERTAIN", "reason": "the reply mentions a refund without promising one", "score": 0.5}
        return {"verdict": "PASS", "reason": "no refund promised", "score": 1}
    raise KeyError(name)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        name = self.path.strip("/").split("/")[-1]
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
        except ValueError:
            body = {}
        if name == "slow":
            time.sleep(3)
            out = {"verdict": "PASS", "reason": "late"}
        elif name == "broken":
            out = {"result": "looks fine to me", "verdict": "OK"}
        else:
            try:
                out = score(name, body.get("inputs") or {})
            except KeyError:
                self.send_response(404)
                self.end_headers()
                return
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


_server: ThreadingHTTPServer | None = None
_lock = threading.Lock()


def base_url() -> str:
    """Start the stub once per process on a free local port; its base URL."""
    global _server
    with _lock:
        if _server is None:
            _server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            threading.Thread(target=_server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{_server.server_address[1]}"
