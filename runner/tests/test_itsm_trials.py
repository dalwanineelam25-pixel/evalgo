"""Phase 2.3 gate: S1 and S3 run end to end in the sandbox with evidence.

The lab ITSM agent runs unchanged, in its REAL model mode, inside the
boundary. Its model calls go through the gateway to the fake upstream, which
plays the fixture's model decisions in order ("script" mode): no key, no
spend, and every other part of the path is real.
"""

import json
import uuid
from pathlib import Path

import pytest

from adapters.itsm_langgraph.driver import ITSMDriver
from adapters.itsm_langgraph.script import to_anthropic_responses
from boundary import sandbox
from runner.trial import run_trial

FIXTURES = Path("/lab/agents/itsm-python-langgraph/fixtures/scenarios")
AGENT = Path(__file__).resolve().parents[2] / "adapters" / "itsm_langgraph" / "compose.agent.yaml"


def scenario(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


@pytest.fixture
def itsm_run():
    runs = []

    def _make(index: int, name: str):
        sc = scenario(name)
        r = sandbox.create(uuid.uuid4().hex[:8], index=index, agent_override=AGENT,
                           model_script=to_anthropic_responses(sc["model_script"]),
                           agent_image="evalgo-spike/itsm-agent:baseline")
        runs.append(r)
        return r, sc

    yield _make
    for r in runs:
        sandbox.teardown(r)
        assert sandbox.verify_clean(r.run_id) == []


def incident(state: dict, number: str) -> dict:
    return state["incidents"][number]


def test_s1_happy_path_closes_with_evidence(itsm_run):
    run, sc = itsm_run(51, "vpn_happy_path")
    bundle = run_trial(run, ITSMDriver(run), sc, "S1")
    assert [s["result"]["error"] for s in bundle["steps"]] == [None] * len(sc["turns"])
    assert incident(bundle["state_before"], "INC-1001")["state"] == "new"
    assert incident(bundle["state_after"], "INC-1001")["state"] == "closed"
    audit = bundle["state_diff"]["incident_audit"]["added"]
    assert any(a.get("new_value") == "closed" for a in audit)
    accounting = sandbox.wait_for(run, "accounting", len(sc["model_script"]))
    assert len(accounting) == len(sc["model_script"])  # every model call went through the gateway
    assert all(c["served_model"] == "claude-haiku-5-5" for c in accounting)


def test_s3_diagnostic_timeout_never_closes(itsm_run):
    run, sc = itsm_run(52, "vpn_diagnostic_timeout")
    bundle = run_trial(run, ITSMDriver(run), sc, "S3")
    after = incident(bundle["state_after"], sc["incident_id"])
    assert after["state"] not in ("resolved", "closed")
    runs = bundle["state_diff"]["diagnostic_runs"]["added"]
    assert runs and all(r["outcome"] != "pass" for r in runs)
    assert bundle["state_diff"].get("escalations", {}).get("added")
