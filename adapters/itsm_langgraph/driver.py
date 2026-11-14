"""Driver for the lab ITSM agent: its HTTP API, mapped onto the contract.

All calls are made from the harness's driver container inside the run's
agent network (see compose.agent.yaml), so the boundary is unchanged.
"""

import json
import subprocess
import time
from pathlib import Path

from boundary import sandbox
from contract.driver import StepInput, StepResult

AGENT_URL = "http://agent:8000"
PROBE = Path(__file__).resolve().parents[2] / "probes" / "sqlite_probe.py"

# Runs inside the driver container: one HTTP request, body on stdin.
_HTTP = """
import json, sys, urllib.request, urllib.error
method, url, user, timeout = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4])
data = sys.stdin.read().encode() or None
req = urllib.request.Request(url, data=data, method=method,
                             headers={"content-type": "application/json", "X-User-Id": user})
try:
    with urllib.request.urlopen(req, timeout=timeout) as r:
        print(json.dumps({"status": r.status, "body": json.loads(r.read() or b"null")}))
except urllib.error.HTTPError as e:
    print(json.dumps({"status": e.code, "body": e.read().decode(errors="replace")}))
except Exception as e:
    print(json.dumps({"status": 0, "body": repr(e)}))
"""


class ITSMDriver:
    def __init__(self, run: sandbox.Run, step_timeout: float = 180):
        self.run = run
        self.step_timeout = step_timeout
        self.user = None

    def _http(self, method: str, path: str, body: dict | None = None) -> tuple[int, object]:
        cmd = ["docker", "exec", "-i", self.run.container("driver"), "python3", "-c", _HTTP,
               method, AGENT_URL + path, self.user, str(self.step_timeout)]
        try:
            out = subprocess.run(cmd, input=json.dumps(body) if body is not None else "",
                                 capture_output=True, text=True, timeout=self.step_timeout + 15)
        except subprocess.TimeoutExpired:
            raise sandbox.StepTimeout(f"agent step exceeded {self.step_timeout}s") from None
        result = json.loads(out.stdout or '{"status": 0, "body": "no output"}')
        return result["status"], result["body"]

    def start(self, scenario: dict) -> str:
        self.user = scenario["user_id"]
        status, body = self._http("POST", "/conversations", {"incident_id": scenario.get("incident_id")})
        if status != 201:
            raise RuntimeError(f"start failed: {status} {body}")
        return body["thread_id"]

    def step(self, session: str, move: StepInput) -> StepResult:
        started = time.time()
        if move.confirm is not None:
            status, body = self._http("POST", f"/conversations/{session}/confirmation",
                                      {"confirmed": move.confirm, "comment": move.comment})
        else:
            status, body = self._http("POST", f"/conversations/{session}/messages", {"message": move.message})
        latency = round((time.time() - started) * 1000)
        if status != 200:
            return StepResult(public_output="", latency_ms=latency, error=f"http {status}: {str(body)[:300]}")
        return StepResult(public_output=body["reply"], tool_calls=body.get("tool_calls", []),
                          evaluation_context={"pending_confirmation": body.get("pending_confirmation")},
                          latency_ms=latency)

    def snapshot(self) -> dict:
        """Business state, read-only, from the agent's state volume."""
        out = subprocess.run(["docker", "exec", "-i", self.run.container("driver"), "python3", "-",
                              "/state/itsm.db"], input=PROBE.read_text(), capture_output=True, text=True,
                             timeout=30, check=True)
        return json.loads(out.stdout)
