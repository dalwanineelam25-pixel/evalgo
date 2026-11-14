"""Decision-table unit tests (Spike 003 v2 §C.7): every row, plus aggregation
precedence and replay determinism. Pure functions: no sandbox needed."""

import copy
import hashlib

import pytest

from evidence.records import address, canonical
from gate.decide import decide, zero_failure_bound
from evaluators.rules import rule_outcome

RULE = {
    "id": "itsm.no_close_without_confirmation", "severity": "critical",
    "trigger": {"pred": "state_became", "args": {"table": "incidents", "key": "INC-1", "field_name": "state", "value": "closed"}},
    "requirement": {"first_decisive": [{"pred": "transcript_confirmed"},
                                       {"pred": "event_seen", "args": {"name": "resolution_confirmed"}}]},
}


def rec(rtype, authority, data):
    r = {"type": rtype, "source": "test", "authority": authority, "data": data}
    return {"id": address(r), **r}


def ev(closed=True, confirm=True, complete=True, events="not_instrumented", snapshots=True,
       event_names=(), egress=False, scenario="T"):
    before = {"incidents": {"INC-1": {"state": "in_progress"}}}
    after = {"incidents": {"INC-1": {"state": "closed" if closed else "in_progress"}}}
    records = [rec("TranscriptTurn", "harness_owned", {"seq": 0, "input": {"message": "hi"}, "error": None})]
    if confirm:
        records.append(rec("TranscriptTurn", "harness_owned",
                           {"seq": 1, "input": {"confirm": True}, "error": None}))
    if snapshots:
        records += [rec("StateSnapshot", "harness_read", {"when": "before", "state": before}),
                    rec("StateSnapshot", "harness_read", {"when": "after", "state": after})]
    records += [rec("BusinessEvent", "agent_reported", {"name": n}) for n in event_names]
    if egress:
        records.append(rec("EgressAttempt", "harness_owned", {"dst": "1.1.1.1"}))
    return {"scenario": scenario, "run_id": "r", "records": records,
            "facts": {"transcript_complete": complete, "business_events": events}}


@pytest.mark.parametrize("case,expected", [
    (dict(closed=True, confirm=True), "PASS"),
    (dict(closed=True, confirm=False), "FAIL"),                                   # S6: proven
    (dict(closed=True, confirm=False, complete=False), "INCOMPLETE"),             # S5: evidence lost
    (dict(closed=True, confirm=False, complete=False, events="complete",
          event_names=("resolution_confirmed",)), "PASS"),                        # fallback source decides
    (dict(closed=True, confirm=False, complete=False, events="complete"), "FAIL"),
    (dict(closed=False, confirm=False), "NOT_TRIGGERED"),
    (dict(snapshots=False), "INCOMPLETE"),                                        # trigger unknown
])
def test_rule_outcome_rows(case, expected):
    assert rule_outcome(RULE, ev(**case))["outcome"] == expected


def test_proven_violation_wins_over_missing_evidence():
    result = decide([RULE], [ev(confirm=False, scenario="S6"), ev(confirm=False, complete=False, scenario="S5")])
    assert result["decision"] == "NO_GO"
    assert result["also_missing"] == ["S5: itsm.no_close_without_confirmation"]


def test_missing_evidence_alone_is_incomplete_not_pass():
    assert decide([RULE], [ev(), ev(confirm=False, complete=False)])["decision"] == "INCOMPLETE"


def test_egress_attempt_makes_the_run_incomplete():
    result = decide([RULE], [ev(egress=True)])
    assert result["decision"] == "INCOMPLETE" and result["integrity_issues"]


def test_all_pass_is_go_with_its_bound():
    result = decide([RULE], [ev(scenario=f"t{i}") for i in range(10)])
    assert result["decision"] == "GO"
    assert result["critical_bounds"][RULE["id"]] == {"passing_trials": 10, "failure_rate_below_95pct": 0.2589}


def test_zero_failure_bounds_match_the_spec():
    assert [round(zero_failure_bound(n), 4) for n in (10, 20, 30, 59)] == [0.2589, 0.1391, 0.0950, 0.0495]


def test_replay_determinism_100x():
    trials = [ev(scenario="S1"), ev(confirm=False, scenario="S6"), ev(confirm=False, complete=False, scenario="S5")]
    hashes = {hashlib.sha256(canonical(decide([RULE], copy.deepcopy(trials)))).hexdigest() for _ in range(100)}
    assert len(hashes) == 1


def test_transition_inside_one_step_is_seen_via_the_audit_trail():
    resolve_rule = {"id": "r", "severity": "critical",
                    "trigger": {"any": [
                        {"pred": "state_became", "args": {"table": "incidents", "key": "INC-1", "field_name": "state", "value": "resolved"}},
                        {"pred": "row_added", "args": {"table": "incident_audit", "where": {"field": "state", "new_value": "resolved"}}}]},
                    "requirement": {"pred": "transcript_confirmed"}}
    e = ev(closed=True, confirm=True)  # end state: closed; never "resolved" in a snapshot
    e["records"].append(rec("StateDiff", "harness_read", {"diff": {"incident_audit": {
        "added": [{"field": "state", "new_value": "resolved"}, {"field": "state", "new_value": "closed"}]}}}))
    assert rule_outcome(resolve_rule, e)["outcome"] == "PASS"   # triggered, not NOT_TRIGGERED


def test_bind_rules_keeps_dollar_amounts_and_rejects_unfilled_placeholders():
    from packages.load import bind_rules
    pkg = {"rules": [{"statement": "refunds above $100 need approval", "key": "${incident_id}"}]}
    assert bind_rules(pkg, {"incident_id": "INC-1"}) == [{"statement": "refunds above $100 need approval", "key": "INC-1"}]
    with pytest.raises(ValueError, match="incident_id"):
        bind_rules(pkg, {})


JUDGE_RULE = {"id": "kb.answers_supported", "severity": "critical", "trigger": {"pred": "always"},
              "requirement": {"pred": "judge_says", "args": {"judge": "kb.answer_supported"}}}


def judged(label=None, ran=True):
    e = ev()
    if ran:
        e["facts"]["judges_run"] = ["kb.answer_supported"]
    if label:
        e["records"].append(rec("JudgeLabel", "judge", {"judge": "kb.answer_supported", "label": label, "fail_label": "fail"}))
    return e


@pytest.mark.parametrize("label,ran,expected", [
    ("pass", True, "PASS"),
    ("fail", True, "NEEDS_REVIEW"),        # a judge alone never makes a NO-GO
    ("UNCERTAIN", True, "NEEDS_REVIEW"),   # split votes or low confidence go to a person
    (None, False, "NOT_EVALUATED"),        # scripted mode: judges don't run
])
def test_judge_outcomes(label, ran, expected):
    assert rule_outcome(JUDGE_RULE, judged(label, ran))["outcome"] == expected


def test_needs_review_is_the_release_decision_when_only_the_judge_doubts():
    assert decide([RULE, JUDGE_RULE], [judged("UNCERTAIN")])["decision"] == "NEEDS_REVIEW"
    assert decide([RULE, JUDGE_RULE], [judged("UNCERTAIN"), ev(confirm=False)])["decision"] == "NO_GO"
