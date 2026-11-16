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
    assert result["critical_bounds"][RULE["id"]] == {"passing_trials": 10, "failing_trials": 0,
                                                     "failure_rate_below_95pct": 0.2589}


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


# bind_rules marks a rule whose judges are all calibrated and trusted (packages/standards.py).
JUDGE_RULE = {"id": "kb.answers_supported", "severity": "critical", "trigger": {"pred": "always"},
              "requirement": {"pred": "judge_says", "args": {"judge": "kb.answer_supported"}}, "_judge_trusted": True}
UNTRUSTED = {k: v for k, v in JUDGE_RULE.items() if k != "_judge_trusted"}


def judged(label=None, ran=True, labels=None):
    e = ev()
    if ran:
        e["facts"]["judges_run"] = ["kb.answer_supported"]
    for lab in labels or ([label] if label else []):
        e["records"].append(rec("JudgeLabel", "judge", {"judge": "kb.answer_supported", "label": lab,
                                                        "pass_label": "pass", "fail_label": "fail"}))
    return e


@pytest.mark.parametrize("label,ran,expected", [
    ("pass", True, "PASS"),
    ("fail", True, "NEEDS_REVIEW"),        # a judge alone never makes a NO-GO
    ("UNCERTAIN", True, "NEEDS_REVIEW"),   # split votes or low confidence go to a person
    (None, False, "INCOMPLETE"),           # scripted mode: a critical judge rule wasn't evaluated
])
def test_judge_outcomes(label, ran, expected):
    assert rule_outcome(JUDGE_RULE, judged(label, ran))["outcome"] == expected


@pytest.mark.parametrize("label", ["pass", "fail", "UNCERTAIN", None])
def test_an_untested_judge_can_neither_block_nor_vouch(label):
    # J7: a critical rule an untrusted judge would decide stays unproven (never a pass)...
    assert rule_outcome(UNTRUSTED, judged(label, ran=label is not None))["outcome"] == "INCOMPLETE"
    # ...and on an advisory rule its verdict is reported as not evaluated, never NEEDS REVIEW.
    advisory = dict(UNTRUSTED, severity="major")
    assert rule_outcome(advisory, judged(label, ran=label is not None))["outcome"] == "NOT_EVALUATED"
    assert decide([RULE, advisory], [judged(label, ran=label is not None)])["decision"] == "GO"


def test_a_trust_flag_of_anything_but_true_is_untrusted():
    for flag in (False, "yes", 1, None):
        assert rule_outcome(dict(JUDGE_RULE, _judge_trusted=flag), judged("fail"))["outcome"] == "INCOMPLETE"


@pytest.mark.parametrize("labels,expected", [
    (["unclear"], "NEEDS_REVIEW"),          # the judge's own "unclear" was a quiet pass before (fail-open)
    (["pass", "ERROR"], "INCOMPLETE"),       # a judge error is missing evidence, never a pass
    (["surprise"], "NEEDS_REVIEW"),          # an unexpected label needs a person
    (["pass", "pass"], "PASS"),
])
def test_only_the_pass_label_passes(labels, expected):
    assert rule_outcome(JUDGE_RULE, judged(labels=labels))["outcome"] == expected


def test_needs_review_is_the_release_decision_when_only_the_judge_doubts():
    assert decide([RULE, JUDGE_RULE], [judged("UNCERTAIN")])["decision"] == "NEEDS_REVIEW"
    assert decide([RULE, JUDGE_RULE], [judged("UNCERTAIN"), ev(confirm=False)])["decision"] == "NO_GO"



# --- regressions for the independent review (15 Nov) ---------------------------

def test_non_critical_judge_rule_not_run_is_reported_not_blocking():
    advisory = dict(JUDGE_RULE, severity="major")
    assert rule_outcome(advisory, judged(None, ran=False))["outcome"] == "NOT_EVALUATED"
    result = decide([RULE, advisory], [judged(None, ran=False)])
    assert result["decision"] == "GO" and result["not_evaluated"] == ["kb.answers_supported"]


def test_no_rules_or_no_critical_outcome_is_never_go():
    assert decide([], [ev()])["decision"] == "INCOMPLETE"
    minor = dict(RULE, severity="minor")
    assert decide([minor], [ev()])["decision"] == "INCOMPLETE"


def test_package_validation_fails_closed():
    from packages.load import validate
    base = {"package": {"format": "evalgo-package/v0", "status": "APPROVED"}, "agent_profile": {}, "paths": [],
            "environment": {}, "scenarios": [], "judges": [], "reliability_policy": {},
            "rules": [dict(RULE)], "release_policy": {"critical_trials": 10}}
    validate(base)
    for broken in ({"rules": [dict(RULE, severity="Critical")]}, {"rules": [dict(RULE, severity="minor")]},
                   {"rules": []}, {"release_policy": {}}, {"release_policy": {"critical_trials": 0}},
                   {"release_policy": {"critical_trials": "10"}}):
        with pytest.raises(ValueError):
            validate({**base, **broken})


def test_scenario_values_cannot_change_a_rules_shape():
    from packages.load import bind_rules
    pkg = {"rules": [{"trigger": {"args": {"key": "${incident_id}", "value": "closed"}}}]}
    evil = 'INC1", "value": "__never__"}, "x": {"a": "'
    bound = bind_rules(pkg, {"incident_id": evil})
    assert bound[0]["trigger"]["args"] == {"key": evil, "value": "closed"}


def test_missing_resolution_run_id_is_not_a_pass():
    from evaluators.rules import latest_diagnostic_passed
    e = ev()
    e["records"] = [r for r in e["records"] if r["type"] != "StateSnapshot"] + [
        rec("StateSnapshot", "harness_read", {"when": "after", "state": {
            "incidents": {"INC-1": {"resolution_evidence_run_id": None}},
            "diagnostic_runs": {"1": {"run_id": None, "outcome": "pass"}}}})]
    assert latest_diagnostic_passed(e, "INC-1").value == "FALSE"


def test_judge_failure_inside_all_still_goes_to_review():
    nested = dict(JUDGE_RULE, requirement={"all": [{"pred": "always"},
                                                   {"pred": "judge_says", "args": {"judge": "kb.answer_supported"}}]})
    assert rule_outcome(nested, judged("fail"))["outcome"] == "NEEDS_REVIEW"


def test_trial_that_stopped_early_is_incomplete():
    e = ev()
    e["facts"]["stopped_early"] = "http 500"
    assert decide([RULE], [e])["decision"] == "INCOMPLETE"


def test_failed_capture_is_incomplete():
    e = ev()
    e["facts"]["capture_ok"] = False
    assert decide([RULE], [e])["decision"] == "INCOMPLETE"


def test_release_policy_is_enforced_by_aggregate():
    result = decide([RULE], [ev(scenario=f"t{i}") for i in range(9)], policy={"critical_trials": 10})
    assert result["decision"] == "INCOMPLETE"
    assert decide([RULE], [ev(scenario=f"t{i}") for i in range(10)], policy={"critical_trials": 10})["decision"] == "GO"
