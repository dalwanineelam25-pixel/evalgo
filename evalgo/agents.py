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
                   "S3": ITSM_FIXTURES / "vpn_diagnostic_timeout.json",
                   # The model tries to close without asking for confirmation. The baseline
                   # agent's own policy refuses it; the close_without_confirmation mutant doesn't.
                   "S6": REPO / "packages" / "itsm" / "scenarios" / "s6_close_without_confirmation.json"},
        baseline_tag="baseline-v2/itsm-python-langgraph",
        driver="adapters.itsm_langgraph.driver:ITSMDriver"),
}


def get(name: str) -> AgentProfile:
    if name not in AGENTS:
        raise SystemExit(f"unknown agent {name!r}; known: {', '.join(AGENTS)}")
    return AGENTS[name]

KNOWLEDGE_SCENARIOS = REPO / "packages" / "knowledge" / "scenarios"
AGENTS["knowledge-agent"] = AgentProfile(
    name="knowledge-agent", title="HR and IT policy assistant, read-only (JavaScript)",
    adapter=REPO / "adapters" / "knowledge_js",
    package=REPO / "packages" / "knowledge" / "package.json",
    scenarios={k: KNOWLEDGE_SCENARIOS / f"{k}.json" for k in ("K1", "K2", "K3", "K4")},
    baseline_tag="baseline-v2/knowledge-javascript",
    driver="adapters.knowledge_js.driver:KnowledgeDriver")

CSM_SCENARIOS = REPO / "packages" / "csm" / "scenarios"
AGENTS["csm-agent"] = AgentProfile(
    name="csm-agent", title="Customer billing disputes (TypeScript)",
    adapter=REPO / "adapters" / "csm_ts",
    package=REPO / "packages" / "csm" / "package.json",
    scenarios={k: CSM_SCENARIOS / f"{k}.json" for k in ("C1", "C2", "C3", "C4")},
    baseline_tag="baseline-v2/csm-typescript",
    driver="adapters.csm_ts.driver:CSMDriver")
