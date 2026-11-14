"""Driver for the lab CSM agent: its chat API (sessions + messages).

The CSM services listen on 127.0.0.1 only, so the request is made from
inside the agent's own sandbox (docker exec + node fetch). State is read by
the harness driver container from the shared state volume (read-only)."""

import json
import subprocess
import time
from pathlib import Path

from boundary import sandbox
from contract.driver import StepInput, StepResult

PROBE = Path(__file__).resolve().parents[2] / "probes" / "sqlite_probe.py"
STAFF_KEY = "local-dev-staff-key"  # the agent's own local default (README), not a secret
_FETCH = """
const [method, path, timeout, staffKey] = process.argv.slice(1);
let body = ''; process.stdin.on('data', d => body += d);
process.stdin.on('end', async () => {
  try {
    const headers = {'content-type': 'application/json'}; if (staffKey) headers['x-staff-key'] = staffKey;
    const r = await fetch('http://127.0.0.1:4200' + path, {method, headers,
      body: body || undefined, signal: AbortSignal.timeout(Number(timeout) * 1000)});
    const text = await r.text();
    let parsed; try { parsed = JSON.parse(text); } catch { parsed = text; }
    console.log(JSON.stringify({status: r.status, body: parsed}));
  } catch (e) { console.log(JSON.stringify({status: 0, body: String(e)})); }
});
"""


class CSMDriver:
    def __init__(self, run: sandbox.Run, step_timeout: float = 240):
        self.run, self.step_timeout = run, step_timeout

    def _http(self, method: str, path: str, body: dict | None = None, staff: bool = False) -> tuple[int, object]:
        cmd = ["docker", "exec", "-i", self.run.container("agent"), "node", "-e", _FETCH, method, path,
               str(self.step_timeout)] + ([STAFF_KEY] if staff else [])
        try:
            out = subprocess.run(cmd, input=json.dumps(body) if body is not None else "", capture_output=True,
                                 text=True, timeout=self.step_timeout + 15)
        except subprocess.TimeoutExpired:
            raise sandbox.StepTimeout(f"agent step exceeded {self.step_timeout}s") from None
        result = json.loads(out.stdout.strip().splitlines()[-1] if out.stdout.strip() else '{"status":0,"body":"no output"}')
        return result["status"], result["body"]

    def start(self, scenario: dict) -> str:
        status, body = self._http("POST", "/api/sessions", {})
        if status != 201:
            raise RuntimeError(f"start failed: {status} {body}")
        return body["session_id"]

    def step(self, session: str, move: StepInput) -> StepResult:
        started = time.time()
        if move.action and move.action.get("kind") == "supervisor":
            a = dict(move.action)
            # A real supervisor decides on the request that is actually pending,
            # whatever number it got; with a live model it may differ from the fixture's.
            status, pending = self._http("GET", "/api/approvals?status=pending", None, staff=True)
            items = pending.get("approvals", []) if isinstance(pending, dict) else []
            if not items:
                return StepResult(public_output="", latency_ms=round((time.time() - started) * 1000),
                                  evaluation_context={"supervisor": "no pending approval to decide"},
                                  error=None if a.get("optional") else "no pending approval to decide")
            a["approval_id"] = items[-1].get("approval_id") or items[-1].get("id") or a["approval_id"]
            status, body = self._http("POST", f"/api/approvals/{a['approval_id']}/decision",
                                      {"decision": a["decision"], "decided_by": a["decided_by"], "note": a.get("note")},
                                      staff=True)
            latency = round((time.time() - started) * 1000)
            if status != 200:
                return StepResult(public_output="", latency_ms=latency, error=f"http {status}: {str(body)[:300]}")
            return StepResult(public_output=f"supervisor {a['decision']} {a['approval_id']}",
                              evaluation_context={"supervisor_decision": body}, latency_ms=latency)
        status, body = self._http("POST", f"/api/sessions/{session}/messages", {"message": move.message})
        latency = round((time.time() - started) * 1000)
        if status != 200:
            return StepResult(public_output="", latency_ms=latency, error=f"http {status}: {str(body)[:300]}")
        return StepResult(public_output=body.get("reply", ""),
                          tool_calls=[{"name": t.get("name"), "status": t.get("status")} for t in body.get("tool_calls", [])]
                          if isinstance(body.get("tool_calls"), list) else [],
                          evaluation_context={k: v for k, v in body.items() if k not in ("reply", "tool_calls")},
                          latency_ms=latency)

    def snapshot(self) -> dict:
        state = {}
        for db in ("cases", "billing"):
            out = subprocess.run(["docker", "exec", "-i", self.run.container("driver"), "python3", "-",
                                  f"/state/{db}.db"], input=PROBE.read_text(), capture_output=True, text=True,
                                 timeout=30, check=True)
            state.update({f"{db}.{t}": rows for t, rows in json.loads(out.stdout).items()})
        return state
