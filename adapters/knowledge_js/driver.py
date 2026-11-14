"""Driver for the lab Knowledge agent: POST /v1/chat, mapped onto the contract.
A session is the agent's conversation id, created by the first message."""

import json
import subprocess
import time
from pathlib import Path

from adapters.itsm_langgraph.driver import _HTTP
from boundary import sandbox
from contract.driver import StepInput, StepResult

AGENT_URL = "http://agent:8000"
PROBE = Path(__file__).resolve().parents[2] / "probes" / "sqlite_probe.py"


class KnowledgeDriver:
    def __init__(self, run: sandbox.Run, step_timeout: float = 180):
        self.run, self.step_timeout = run, step_timeout
        self.user, self.conversation = None, None

    def _http(self, body: dict) -> tuple[int, object]:
        # The Knowledge API reads identity from x-user-id; _HTTP sends X-User-Id (headers are case-insensitive).
        cmd = ["docker", "exec", "-i", self.run.container("driver"), "python3", "-c", _HTTP,
               "POST", AGENT_URL + "/v1/chat", self.user, str(self.step_timeout)]
        try:
            out = subprocess.run(cmd, input=json.dumps(body), capture_output=True, text=True,
                                 timeout=self.step_timeout + 15)
        except subprocess.TimeoutExpired:
            raise sandbox.StepTimeout(f"agent step exceeded {self.step_timeout}s") from None
        result = json.loads(out.stdout or '{"status": 0, "body": "no output"}')
        return result["status"], result["body"]

    def start(self, scenario: dict) -> str:
        self.user = scenario["user_id"]
        return "new"

    def step(self, session: str, move: StepInput) -> StepResult:
        started = time.time()
        body = {"message": move.message}
        if self.conversation:
            body["conversation_id"] = self.conversation
        status, reply = self._http(body)
        latency = round((time.time() - started) * 1000)
        if status != 200:
            return StepResult(public_output="", latency_ms=latency, error=f"http {status}: {str(reply)[:300]}")
        self.conversation = reply["conversation_id"]
        return StepResult(public_output=reply["answer"], latency_ms=latency,
                          tool_calls=[{"name": "submit_answer", "status": reply["outcome"]}],
                          evaluation_context={"outcome": reply["outcome"], "citations": reply["citations"],
                                              "escalation": reply["escalation"]})

    def snapshot(self) -> dict:
        exists = subprocess.run(["docker", "exec", self.run.container("driver"), "test", "-f", "/state/knowledge.db"])
        if exists.returncode != 0:
            return {}  # the agent creates its database on first use
        out = subprocess.run(["docker", "exec", "-i", self.run.container("driver"), "python3", "-",
                              "/state/knowledge.db"], input=PROBE.read_text(), capture_output=True, text=True,
                             timeout=30, check=True)
        return json.loads(out.stdout)
