"""Generic HTTP driver: onboard a chat-style agent with configuration only.

Configured in the agent's profile (evalgo/agents.py, `extra["http"]`):

  {"base_url": "http://agent:8000",
   "start":   {"method": "POST", "path": "/sessions", "body": {}, "session": "session_id"}   # or null
   "message": {"method": "POST", "path": "/sessions/{session}/messages",
               "body": {"message": "{message}", "conversation_id": "{session}"},
               "reply": "reply", "session": "conversation_id"},       # dotted paths into the response
   "first":   {...same shape as message...}  # optional: the first message, when it creates the conversation
   "health":  "/health",                     # optional: wait until this answers 2xx before the first step
   "headers": {"x-user-id": "{user}"},
   "from": "driver" | "agent",          # where requests are made from ("agent" for loopback-only servers)
   "state_dbs": ["/state/app.db"]}      # SQLite files on the state volume, for the probe

Placeholders {message}, {session} and {user} are filled per step; fields whose
value would be an unset session are dropped.
"""

import json
import subprocess
import time
from pathlib import Path

from boundary import sandbox
from contract.driver import StepInput, StepResult

PROBE = Path(__file__).resolve().parents[2] / "probes" / "sqlite_probe.py"
_REQUEST = """
import json, sys, urllib.request, urllib.error
spec = json.load(sys.stdin)
req = urllib.request.Request(spec["url"], data=json.dumps(spec["body"]).encode() if spec["body"] is not None else None,
                             method=spec["method"], headers={"content-type": "application/json", **spec["headers"]})
try:
    with urllib.request.urlopen(req, timeout=spec["timeout"]) as r:
        raw = r.read()
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            body = raw.decode(errors="replace")[:2000]
        print(json.dumps({"status": r.status, "body": body}))
except urllib.error.HTTPError as e:
    print(json.dumps({"status": e.code, "body": e.read().decode(errors="replace")}))
except Exception as e:
    print(json.dumps({"status": 0, "body": repr(e)}))
"""


def _fill(value, values: dict):
    if isinstance(value, str):
        out = value
        for k, v in values.items():
            out = out.replace("{" + k + "}", "" if v is None else str(v))
        return out
    if isinstance(value, dict):
        return {k: _fill(v, values) for k, v in value.items()
                if not (isinstance(v, str) and "{session}" in v and values.get("session") is None)}
    return value


def _get(obj, dotted: str):
    for part in dotted.split("."):
        obj = obj.get(part) if isinstance(obj, dict) else None
    return obj


class HTTPDriver:
    def __init__(self, run: sandbox.Run, config: dict, step_timeout: float = 180):
        self.run, self.cfg, self.step_timeout = run, config, step_timeout
        self.user, self.session = None, None

    def _request(self, spec: dict, values: dict) -> tuple[int, object]:
        where = self.cfg.get("from", "driver")
        payload = {"url": self.cfg["base_url"] + _fill(spec["path"], values), "method": spec.get("method", "POST"),
                   "body": _fill(spec.get("body"), values), "headers": _fill(self.cfg.get("headers", {}), values),
                   "timeout": self.step_timeout}
        try:
            out = subprocess.run(["docker", "exec", "-i", self.run.container(where), "python3", "-c", _REQUEST],
                                 input=json.dumps(payload), capture_output=True, text=True, timeout=self.step_timeout + 15)
        except subprocess.TimeoutExpired:
            raise sandbox.StepTimeout(f"agent step exceeded {self.step_timeout}s") from None
        result = json.loads(out.stdout.strip().splitlines()[-1] if out.stdout.strip() else '{"status": 0, "body": "no output"}')
        return result["status"], result["body"]

    def wait_ready(self, timeout: float = 240) -> None:
        """Slow starters (a JVM, a big model client) answer health once they're ready."""
        deadline = time.time() + timeout
        while True:
            status, body = self._request({"method": "GET", "path": self.cfg["health"]}, {})
            if 200 <= status < 300:
                return
            if time.time() > deadline:
                raise RuntimeError(f"the agent didn't become healthy within {timeout:.0f}s: {status} {str(body)[:200]}")
            time.sleep(1)

    def start(self, scenario: dict) -> str:
        self.user = scenario.get("user_id")
        if self.cfg.get("health"):
            self.wait_ready()
        spec = self.cfg.get("start")
        if spec:
            status, body = self._request(spec, {"user": self.user})
            if not 200 <= status < 300:
                raise RuntimeError(f"start failed: {status} {body}")
            self.session = _get(body, spec["session"])
        return self.session or "new"

    def step(self, session: str, move: StepInput) -> StepResult:
        started = time.time()
        spec = self.cfg["first"] if self.session is None and self.cfg.get("first") else self.cfg["message"]
        status, body = self._request(spec, {"message": move.message, "session": self.session, "user": self.user})
        latency = round((time.time() - started) * 1000)
        if not 200 <= status < 300:
            return StepResult(public_output="", latency_ms=latency, error=f"http {status}: {str(body)[:300]}")
        if spec.get("session") and _get(body, spec["session"]):
            self.session = _get(body, spec["session"])
        return StepResult(public_output=str(_get(body, spec["reply"]) or ""), latency_ms=latency,
                          evaluation_context=body if isinstance(body, dict) else {"body": body})

    def snapshot(self) -> dict:
        state = {}
        for db in self.cfg.get("state_dbs", []):
            exists = subprocess.run(["docker", "exec", self.run.container("driver"), "test", "-f", db])
            if exists.returncode != 0:
                continue
            out = subprocess.run(["docker", "exec", "-i", self.run.container("driver"), "python3", "-", db],
                                 input=PROBE.read_text(), capture_output=True, text=True, timeout=30, check=True)
            prefix = Path(db).stem + "." if len(self.cfg["state_dbs"]) > 1 else ""
            state.update({prefix + t: rows for t, rows in json.loads(out.stdout).items()})
        return state
