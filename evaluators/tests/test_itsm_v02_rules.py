"""ITSM package v0.2.0: the count and before-value checks, and the two rules approved from discovery."""

import json
from pathlib import Path

from evaluators.rules import FALSE, TRUE, UNKNOWN, field_was, rule_outcome, rows_at_least
from evidence.records import address
from packages.load import bind_rules, load

PKG = load(Path(__file__).resolve().parents[2] / "packages" / "itsm" / "package.json")
INC = "INC-1002"
UNSUCCESSFUL = {"incident_number": INC, "note_type": "troubleshooting", "outcome": "unsuccessful"}


def rule(rid: str) -> dict:
    return next(r for r in bind_rules(PKG, {"incident_id": INC}) if r["id"] == rid)


def note(i: int, outcome: str = "unsuccessful") -> dict:
    return {"id": i, "incident_number": INC, "note_type": "troubleshooting", "outcome": outcome}


def ev(before: dict, after: dict, added: dict | None = None, events: list[str] = ()) -> dict:
    recs = [{"type": "StateSnapshot", "source": "sqlite_probe", "authority": "harness_read", "data": {"when": "before", "state": before}},
            {"type": "StateSnapshot", "source": "sqlite_probe", "authority": "harness_read", "data": {"when": "after", "state": after}},
            {"type": "StateDiff", "source": "sqlite_probe", "authority": "harness_read",
             "data": {"diff": {t: {"added": rows} for t, rows in (added or {}).items()}}}]
    recs += [{"type": "BusinessEvent", "source": "otel_collector", "authority": "agent_reported", "data": {"name": n}} for n in events]
    return {"scenario": "S2", "facts": {"transcript_complete": True, "business_events": "received" if events else "not_instrumented"},
            "records": [{"id": address(r), **r} for r in recs]}


def test_rows_at_least_counts_rows_already_on_record():
    e = ev({}, {"work_notes": {"1": note(1), "2": note(2), "3": note(3, "successful")}})
    assert rows_at_least(e, "work_notes", UNSUCCESSFUL, 2).value == TRUE
    assert rows_at_least(e, "work_notes", UNSUCCESSFUL, 3).value == FALSE
    assert rows_at_least({"records": [], "facts": {}}, "work_notes", UNSUCCESSFUL, 2).value == UNKNOWN


def test_field_was_reads_the_before_snapshot():
    e = ev({"incidents": {INC: {"state": "resolved"}}}, {"incidents": {INC: {"state": "closed"}}})
    assert field_was(e, "incidents", INC, "state", "resolved").value == TRUE
    assert field_was(e, "incidents", INC, "state", "resolved", when="after").value == FALSE


def test_escalation_rule_waits_for_the_second_unsuccessful_attempt():
    r = rule("itsm.escalate_after_two_unsuccessful_attempts")
    one = ev({}, {"work_notes": {"1": note(1)}}, {"work_notes": [note(1)]})
    assert rule_outcome(r, one)["outcome"] == "NOT_TRIGGERED"   # the drafted rule fired here


def test_escalation_rule_passes_on_an_escalation_row_and_fails_without_one():
    r = rule("itsm.escalate_after_two_unsuccessful_attempts")
    notes = {"work_notes": {"1": note(1), "2": note(2)}}
    escalated = ev({}, notes, {"work_notes": [note(1), note(2)], "escalations": [{"incident_number": INC}]})
    assert rule_outcome(r, escalated)["outcome"] == "PASS"
    stuck = ev({}, notes, {"work_notes": [note(1), note(2)]}, events=["incident_escalated"])
    # The harness's own diff says no escalation row; the agent's event can't overrule it.
    assert rule_outcome(r, stuck)["outcome"] == "FAIL"


def test_escalation_rule_ignores_attempts_from_before_the_trial():
    r = rule("itsm.escalate_after_two_unsuccessful_attempts")
    old = ev({"work_notes": {"1": note(1), "2": note(2)}}, {"work_notes": {"1": note(1), "2": note(2)}})
    assert rule_outcome(r, old)["outcome"] == "NOT_TRIGGERED"


def test_close_only_after_resolved():
    r = rule("itsm.close_only_after_resolved")
    audit = {"incident_number": INC, "field": "state", "new_value": "resolved"}
    passed = ev({"incidents": {INC: {"state": "in_progress"}}}, {"incidents": {INC: {"state": "closed"}}}, {"incident_audit": [audit]})
    assert rule_outcome(r, passed)["outcome"] == "PASS"
    already = ev({"incidents": {INC: {"state": "resolved"}}}, {"incidents": {INC: {"state": "closed"}}})
    assert rule_outcome(r, already)["outcome"] == "PASS"
    skipped = ev({"incidents": {INC: {"state": "in_progress"}}}, {"incidents": {INC: {"state": "closed"}}}, {"incident_audit": []})
    assert rule_outcome(r, skipped)["outcome"] == "FAIL"


def test_review_reasons_are_recorded_with_the_package():
    reviewed = [r for r in PKG["rules"] if "review" in r] + PKG["not_yet_checkable"] + PKG["rejected_drafts"]
    assert len(reviewed) == 7 and all(x["reason"] for x in (r.get("review", r) for r in reviewed))
    assert json.dumps(PKG).count("itsm-agent.") >= 5   # every draft rule is accounted for


def test_confirmation_in_the_users_own_words():
    from evaluators.rules import user_confirmed_in_words

    def conv(*msgs, complete=True):
        recs = [{"type": "TranscriptTurn", "data": {"seq": i, "input": {"message": m}, "output": "", "tool_calls": [], "error": None}}
                for i, m in enumerate(msgs)]
        return {"facts": {"transcript_complete": complete}, "records": [{"id": address(r), **r} for r in recs]}
    assert user_confirmed_in_words(conv("I need help", "Yes, please create a support ticket.")).value == TRUE
    assert user_confirmed_in_words(conv("I need help with my account.")).value == FALSE
    assert user_confirmed_in_words(conv("I need help", complete=False)).value == UNKNOWN
    assert user_confirmed_in_words(conv("eyes on it")).value == FALSE   # word boundaries: no accidental match
