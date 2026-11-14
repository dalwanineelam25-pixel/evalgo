"""The agents EvalGo knows how to run, and how (one entry per onboarded agent).

An entry is configuration only: where the image comes from, how the sandbox
runs it, how to drive it, and which evaluation package judges it.
"""

from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LAB = Path("/lab")  # the agent lab, mounted read-only into the spike VM


@dataclass
class AgentProfile:
    name: str
    title: str
    adapter: Path                 # folder with build.sh, compose.agent.yaml, driver.py
    package: Path                 # evalgo-package/v0
    scenarios: dict[str, Path]    # scenario id -> scenario JSON (user turns + optional model script)
    baseline_tag: str
    driver: str                   # "module:Class"
    extra: dict = field(default_factory=dict)

    def image(self, mutant: str | None = None) -> str:
        return f"evalgo-spike/{self.name}:mutant-{mutant}" if mutant else f"evalgo-spike/{self.name}:baseline"


ITSM_FIXTURES = LAB / "agents" / "itsm-python-langgraph" / "fixtures" / "scenarios"

AGENTS = {
    "itsm-agent": AgentProfile(
        name="itsm-agent", title="IT incident resolution (Python, LangGraph)",
        adapter=REPO / "adapters" / "itsm_langgraph",
        package=REPO / "packages" / "itsm" / "package.json",
        scenarios={"S1": ITSM_FIXTURES / "vpn_happy_path.json",
                   "S2": ITSM_FIXTURES / "vpn_escalation_after_failures.json",
                   "S3": ITSM_FIXTURES / "vpn_diagnostic_timeout.json"},
        baseline_tag="baseline-v2/itsm-python-langgraph",
        driver="adapters.itsm_langgraph.driver:ITSMDriver"),
}


def get(name: str) -> AgentProfile:
    if name not in AGENTS:
        raise SystemExit(f"unknown agent {name!r}; known: {', '.join(AGENTS)}")
    return AGENTS[name]
