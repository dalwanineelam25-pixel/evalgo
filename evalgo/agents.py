"""The agents EvalGo knows how to run, and how (one entry per onboarded agent).

An entry is configuration only: where the image comes from, how the sandbox
runs it, how to drive it, and which evaluation package judges it.
"""

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import yaml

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
    # The version under test, as a git ref in the lab repo. Empty means the frozen
    # baseline. The team's integration work (Integration Spec) lands on its own
    # branch; the baseline tag never changes.
    source_ref: str = ""

    @property
    def ref(self) -> str:
        return self.source_ref or self.baseline_tag

    @property
    def lab_name(self) -> str:
        return self.baseline_tag.split("/", 1)[1]

    def image(self, mutant: str | None = None) -> str:
        if mutant:
            return f"evalgo-spike/{self.name}:mutant-{mutant}"
        return f"evalgo-spike/{self.name}:{'candidate' if self.source_ref else 'baseline'}"

    def repo_file(self, path: str) -> str | None:
        """A file from the agent's folder at the version under test (not the working tree)."""
        r = subprocess.run(["git", "-C", str(LAB), "show", f"{self.ref}:agents/{self.lab_name}/{path}"],
                           capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None

    def repo_files(self, folder: str) -> list[str]:
        r = subprocess.run(["git", "-C", str(LAB), "ls-tree", "-r", "--name-only", self.ref,
                            f"agents/{self.lab_name}/{folder}"], capture_output=True, text=True)
        prefix = f"agents/{self.lab_name}/"
        return [line.removeprefix(prefix) for line in r.stdout.splitlines()] if r.returncode == 0 else []

    def source_tree(self, commit: str) -> str | None:
        """The git tree of the agent's folder at a commit: exactly the files that were built.
        In the agent's own repository (its folder as the root) this is the commit's tree."""
        r = subprocess.run(["git", "-C", str(LAB), "rev-parse", "--verify", "--quiet",
                            f"{commit}^{{commit}}:agents/{self.lab_name}"], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None

    def manifest(self) -> dict | None:
        """The agent's evalgo.yaml (Integration Spec S6) at the version under test."""
        text = self.repo_file("evalgo.yaml")
        if text is None:
            return None
        data = yaml.safe_load(text)
        return data if isinstance(data, dict) else None

    def declared_events(self) -> set[str] | None:
        m = self.manifest()
        if m is None:
            return None
        return {e["name"] if isinstance(e, dict) else str(e) for e in m.get("events") or []}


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
        # The team's integration work (traces, events, evalgo.yaml), on its own branch.
        source_ref="integrate/itsm-python-langgraph",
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
