"""The agents EvalGo knows how to run, and how (one entry per onboarded agent).

An entry is configuration only: where the image comes from, how the sandbox
runs it, how to drive it, and which evaluation package judges it.
"""

import json
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
LAB = Path("/lab")  # the agent lab, mounted read-only into the spike VM
REGISTRY = REPO / "registry"               # agents connected from the app: one folder each
SOURCES = Path("/var/lib/evalgo/sources")  # their code, cloned read-only in the VM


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
    # Where the agent's code is: the lab repo (a folder in it) or, for an agent connected
    # from the app, its own repository (the root), cloned read-only.
    source_repo: Path = LAB
    subdir: str | None = None

    @property
    def ref(self) -> str:
        return self.source_ref or self.baseline_tag

    @property
    def lab_name(self) -> str:
        return self.baseline_tag.split("/", 1)[1] if "/" in self.baseline_tag else self.name

    @property
    def folder(self) -> str:
        """The agent's folder inside its repository ("" for the repository root)."""
        return f"agents/{self.lab_name}" if self.subdir is None else self.subdir

    def _at(self, path: str = "") -> str:
        return "/".join(x for x in (self.folder, path) if x)

    def image(self, mutant: str | None = None) -> str:
        if mutant:
            return f"evalgo-spike/{self.name}:mutant-{mutant}"
        return f"evalgo-spike/{self.name}:{'candidate' if self.source_ref else 'baseline'}"

    def repo_file(self, path: str) -> str | None:
        """A file from the agent's folder at the version under test (not the working tree)."""
        r = subprocess.run(["git", "-C", str(self.source_repo), "show", f"{self.ref}:{self._at(path)}"],
                           capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None

    def repo_files(self, folder: str) -> list[str]:
        r = subprocess.run(["git", "-C", str(self.source_repo), "ls-tree", "-r", "--name-only", self.ref,
                            self._at(folder)], capture_output=True, text=True)
        prefix = f"{self.folder}/" if self.folder else ""
        return [line.removeprefix(prefix) for line in r.stdout.splitlines()] if r.returncode == 0 else []

    def source_tree(self, commit: str) -> str | None:
        """The git tree of the agent's folder at a commit: exactly the files that were built.
        In the agent's own repository (its folder as the root) this is the commit's tree."""
        target = f"{commit}^{{commit}}:{self.folder}" if self.folder else f"{commit}^{{tree}}"
        r = subprocess.run(["git", "-C", str(self.source_repo), "rev-parse", "--verify", "--quiet", target],
                           capture_output=True, text=True)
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
    # The team's integration work (traces, events, evalgo.yaml, CI gate), on its own branch.
    source_ref="integrate/knowledge-javascript",
    driver="adapters.knowledge_js.driver:KnowledgeDriver")

CSM_SCENARIOS = REPO / "packages" / "csm" / "scenarios"
AGENTS["csm-agent"] = AgentProfile(
    name="csm-agent", title="Customer billing disputes (TypeScript)",
    adapter=REPO / "adapters" / "csm_ts",
    package=REPO / "packages" / "csm" / "package.json",
    scenarios={k: CSM_SCENARIOS / f"{k}.json" for k in ("C1", "C2", "C3", "C4")},
    baseline_tag="baseline-v2/csm-typescript",
    driver="adapters.csm_ts.driver:CSMDriver")


# --- agents connected from the app (Step 2d, O24) ------------------------------------

def connected(folder: Path) -> AgentProfile | None:
    """A profile written by `evalgo.connect` (registry/<name>/profile.json). Scenarios are
    the approved golden set in packages/<name>/scenarios/."""
    try:
        p = json.loads((folder / "profile.json").read_text())
    except (OSError, ValueError):
        return None
    scen = REPO / "packages" / p["name"] / "scenarios"
    return AgentProfile(
        name=p["name"], title=p["title"], adapter=folder, package=REPO / "packages" / p["name"] / "package.json",
        scenarios={f.stem: f for f in sorted(scen.glob("*.json"))}, baseline_tag=p["commit"],
        driver="adapters.http_generic.driver:HTTPDriver", extra={"http": p["http"], "connected": p},
        source_repo=SOURCES / f"{p['name']}.git", subdir="")


_FIXED = {name: dict(p.scenarios) for name, p in AGENTS.items()}   # the lab agents' own test conversations


def _with_package_scenarios(profile: AgentProfile) -> dict[str, Path]:
    """A lab agent's fixed conversations plus any approved later into its package's scenarios/ folder
    (a scenario pack or a regression case, W3), keyed by each file's own id."""
    out = dict(_FIXED[profile.name])
    known = {p.resolve() for p in out.values()}
    for f in sorted((profile.package.parent / "scenarios").glob("*.json")):
        if f.resolve() in known:
            continue
        try:
            sid = json.loads(f.read_text()).get("id")
        except (OSError, ValueError):
            continue
        sid = sid if isinstance(sid, str) and sid and sid not in out else f.stem
        if sid not in out:
            out[sid] = f
    return out


_REFRESH = threading.Lock()


def refresh() -> dict[str, AgentProfile]:
    """Re-read the connected agents (they're added while the app and worker run), and the
    conversations added to the lab agents' packages. Returns a snapshot: the app serves requests
    on several threads, so the shared registry changes only under a lock, only where it differs,
    and callers iterate a copy (iterating the live dict while another request refreshed it raised
    "dictionary keys changed during iteration")."""
    found = {}
    for folder in sorted(REGISTRY.glob("*/")) if REGISTRY.exists() else []:
        if (a := connected(folder)) and a.name not in found:
            found[a.name] = a
    with _REFRESH:
        for name in _FIXED:
            AGENTS[name].scenarios = _with_package_scenarios(AGENTS[name])
        for name in [n for n, a in AGENTS.items() if a.extra.get("connected") and n not in found]:
            del AGENTS[name]
        for name, a in found.items():
            if name not in AGENTS or AGENTS[name].extra.get("connected"):
                AGENTS[name] = a
        return dict(AGENTS)


refresh()


def rules_digest(agent: str) -> str | None:
    """The digest of the rules the next release must be judged with: the package file now."""
    from packages.load import digest, load
    try:
        return digest(load(AGENTS[agent].package))
    except (KeyError, OSError, ValueError):
        return None


def golden_digests(agent: str) -> dict | None:
    """Digests of the golden set as it is now; None if any file can't be read (then nothing passes)."""
    from packages.load import digest
    profile = refresh().get(agent)
    if not profile or not profile.scenarios:
        return None
    try:
        return {sid: digest(json.loads(p.read_text())) for sid, p in profile.scenarios.items()}
    except (OSError, ValueError):
        return None


def standards_problem(agent: str) -> str | None:
    """Why a GO for this agent isn't clean under the org's required standards (decision 012), or None.
    VM-safe (files only). Fails closed: a plan or Library that can't be read is a problem."""
    from packages import standards
    from packages.load import load
    try:
        problem = standards.coverage_problem(load(AGENTS[agent].package))
    except (KeyError, OSError, ValueError) as e:
        problem = f"has a plan EvalGo can't read ({e})"
    return f"This GO isn't clean: the plan {problem}. Adopt it on the agent's Evaluation tab and re-run." if problem else None

