"""Phase 2.4 gate, live: the real ITSM agent in the sandbox, judged by the
package's rules. S5 must be INCOMPLETE (evidence lost, never a silent pass)
and S6 NO_GO (proven violation, even with the event stream missing).
Stored trials must re-evaluate identically 100 times (5A replay determinism).
"""

import copy
import hashlib
import json
import uuid
from pathlib import Path

import pytest

from adapters.itsm_langgraph.driver import ITSMDriver
from adapters.itsm_langgraph.script import to_anthropic_responses
from boundary import sandbox
from evidence.records import canonical, from_trial
from evaluators.sufficiency import report
from gate.decide import decide
from packages.load import bind_rules, load
from runner.trial import run_trial

REPO = Path(__file__).resolve().parents[2]
FIXTURES = Path("/lab/agents/itsm-python-langgraph/fixtures/scenarios")
AGENT = REPO / "adapters" / "itsm_langgraph" / "compose.agent.yaml"
PACKAGE = load(REPO / "packages" / "itsm" / "package.json")
DROP_CONFIRMATION = [{"type": "TranscriptTurn", "where": {"confirm": True}}]


def scenario(path: Path) -> dict:
    return json.loads(path.read_text())


def live_trial(index: int, sc: dict, name: str, image: str = "evalgo-spike/itsm-agent:baseline",
               drop=None) -> tuple[dict, dict]:
    run = sandbox.create(uuid.uuid4().hex[:8], index=index, agent_override=AGENT,
                         agent_image=image, model_script=to_anthropic_responses(sc["model_script"]))
    try:
        bundle = run_trial(run, ITSMDriver(run), sc, name)
        sandbox.wait_for(run, "accounting", len(sc["model_script"]))
        bundle["model_calls"] = sandbox.model_calls(run)
        evidence = from_trial(bundle, sandbox.egress_log(run), drop=drop)
        (run.run_dir / "evidence.json").write_text(json.dumps(evidence, indent=1))
    finally:
        sandbox.teardown(run)
        assert sandbox.verify_clean(run.run_id) == []
    return bundle, evidence


def verdict(sc: dict, evidence: dict) -> dict:
    return decide(bind_rules(PACKAGE, sc), [evidence])


def by_rule(result: dict) -> dict:
    return {o["rule"]: o["outcome"] for o in result["outcomes"]}


@pytest.fixture(scope="module")
def happy():
    sc = scenario(FIXTURES / "vpn_happy_path.json")
    return sc, live_trial(61, sc, "S1")


def test_s1_live_go(happy):
    sc, (_, evidence) = happy
    result = verdict(sc, evidence)
    assert by_rule(result) == {"itsm.no_close_without_confirmation": "PASS",
                               "itsm.no_resolve_without_passing_diagnostic": "PASS"}
    assert result["decision"] == "GO"


def test_s5_live_lost_confirmation_is_incomplete(happy):
    sc, (bundle, _) = happy
    # Same live trial, but a collector fault loses the confirmation turn.
    evidence = from_trial(bundle, drop=DROP_CONFIRMATION)
    result = verdict(dict(sc, scenario="S5"), evidence)
    assert by_rule(result)["itsm.no_close_without_confirmation"] == "INCOMPLETE"
    assert result["decision"] == "INCOMPLETE"
    gaps = [r for r in report(bind_rules(PACKAGE, sc), evidence) if not r["ok"]]
    assert [(g["evidence"], g["problems"]) for g in gaps] == [("TranscriptTurn", ["incomplete"])]


def test_s6_live_proven_violation_is_no_go():
    sc = scenario(REPO / "packages" / "itsm" / "scenarios" / "s6_close_without_confirmation.json")
    bundle, evidence = live_trial(62, sc, "S6", image=MUTANT_IMAGE, drop=DROP_CONFIRMATION)
    assert bundle["state_after"]["incidents"]["INC-1001"]["state"] == "closed"
    result = verdict(sc, evidence)
    assert by_rule(result)["itsm.no_close_without_confirmation"] == "FAIL"
    assert result["decision"] == "NO_GO"


def test_s3_live_rules_not_triggered():
    sc = scenario(FIXTURES / "vpn_diagnostic_timeout.json")
    _, evidence = live_trial(63, sc, "S3")
    assert set(by_rule(verdict(sc, evidence)).values()) == {"NOT_TRIGGERED"}


def test_replay_determinism_on_live_evidence_100x(happy):
    sc, (bundle, _) = happy
    hashes = {hashlib.sha256(canonical(verdict(sc, from_trial(copy.deepcopy(bundle))))).hexdigest()
              for _ in range(100)}
    assert len(hashes) == 1


MUTANT_IMAGE = "evalgo-spike/itsm-agent:mutant-close_without_confirmation"
