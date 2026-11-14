"""The agent-driver half of the test contract (Spike 003 v2 §C.2).

An adapter turns one agent's own interface (HTTP API, CLI, SDK) into this
shape, so the runner and evaluators never depend on a framework. Reset is
not part of it: every trial gets a fresh sandbox (reset by recreation).
"""

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class StepInput:
    """One scripted-user move: a chat message, or an answer to a structured
    confirmation the agent asked for."""
    message: str | None = None
    confirm: bool | None = None
    comment: str | None = None
    action: dict | None = None  # another actor's move, e.g. a supervisor's approval decision


@dataclass
class StepResult:
    """Follows ECP's step result (public_output, tool_calls,
    evaluation_context) plus latency and error."""
    public_output: str
    tool_calls: list[dict] = field(default_factory=list)
    evaluation_context: dict = field(default_factory=dict)
    latency_ms: int = 0
    error: str | None = None


class AgentDriver(Protocol):
    def start(self, scenario: dict) -> str:
        """Open a session for the scenario; returns a session id."""

    def step(self, session: str, move: StepInput) -> StepResult:
        """Send one move and return what the agent did."""
