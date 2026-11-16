"""The first-use journey (UX §5): every stage's status comes from evidence, and the next step is the first one not done."""

from evalgo.web import views as v

PKG = {"package": {"id": "itsm-python-langgraph", "version": "0.2.0", "status": "APPROVED"},
       "rules": [{"severity": "critical"}, {"severity": "critical"}, {"severity": "major"}]}
VERIFY = {"requirements": {f"S{i}": {"status": "met"} for i in range(1, 9)} | {"S7": {"status": "not met"}}}
NOT_CONNECTED = {"status": "Not connected", "enforced": False, "note": "no gate check on record",
                 "plain": "Not enforced: a release can still ship without a GO."}
ENFORCED = {"status": "Enforced at merge", "enforced": True, "plain": "",
            "note": "verified just now on GitHub; proof: pull request #2; deploy not checked"}
REF, BASE = "integrate/itsm-python-langgraph", "baseline-v2/itsm-python-langgraph"


def journey(**over):
    args = dict(verify=VERIFY, conformance="partial (limited coverage)",
                drafted={"package": {"status": "APPROVED"}, "rules": [1, 2, 3, 4], "rejected_rules": [1]}, open_drafts=0,
                package=PKG, current_ref=REF, baseline_ref=BASE,
                latest_live={"source_ref": REF, "package": {"version": "0.2.0"}, "created_at": 0},
                decision=v.decision_view("GO"), next_step="Connect the CI gate", ci=NOT_CONNECTED)
    return v.journey("itsm-agent", **(args | over))


def status(j):
    return [s["status"] for s in j["stages"]]


def test_seven_stages_in_the_spec_order():
    j = journey()
    assert [s["name"] for s in j["stages"]] == list(v.JOURNEY) and [s["n"] for s in j["stages"]] == list(range(1, 8))


def test_a_go_without_an_enforced_gate_points_at_wiring_ci():
    j = journey()
    assert status(j) == ["done", "done", "partial", "done", "done", "todo", "todo"]
    assert j["next"] == 6 and j["done"] == 5   # a GO nothing enforces doesn't complete the journey
    assert "Not connected" in j["stages"][5]["detail"] and j["stages"][5]["action"]["tab"] == "gate"
    assert "A CI pipeline runs the EvalGo gate" in j["stages"][2]["detail"]


def test_everything_done_only_when_the_gate_is_enforced_and_coverage_is_full():
    j = journey(ci=ENFORCED, conformance="full", verify={"requirements": {f"S{i}": {"status": "met"} for i in range(1, 9)}})
    assert status(j) == ["done"] * 7 and j["next"] is None


def test_a_brand_new_agent_starts_at_connect():
    j = journey(verify=None, conformance=None, drafted=None, latest_live=None, decision=None)
    assert j["next"] == 1 and j["stages"][0]["action"]["start"] == "verify"     # a button, not a terminal command
    assert j["stages"][1]["action"]["start"] == "discover"
    assert j["stages"][4]["action"]["run"] is True and j["stages"][6]["status"] == "todo"


def test_open_drafted_rules_send_you_to_the_inbox():
    j = journey(drafted={"package": {"status": "DRAFT"}, "rules": [1, 2]}, open_drafts=2)
    assert j["stages"][1]["status"] == "todo" and j["stages"][1]["action"]["goto"] == "inbox"
    assert "2 drafted rule(s)" in j["stages"][1]["detail"]


def test_a_run_of_an_older_version_or_older_rules_doesnt_count():
    old_code = journey(latest_live={"source_ref": None, "package": {"version": "0.2.0"}, "created_at": 0})
    assert old_code["stages"][4]["status"] == "todo" and BASE in old_code["stages"][4]["detail"]
    assert old_code["stages"][6]["status"] == "todo"   # its GO is not this version's GO
    old_rules = journey(latest_live={"source_ref": REF, "package": {"version": "0.1.0"}, "created_at": 0})
    assert old_rules["stages"][4]["status"] == "todo" and "v0.1.0" in old_rules["stages"][4]["detail"]


def test_a_non_go_names_the_decision_and_the_next_step():
    j = journey(decision=v.decision_view("INCOMPLETE"), next_step="Re-run to collect more.")
    assert j["stages"][6]["status"] == "todo" and j["stages"][6]["action"]["tab"] == "runs"
    assert j["stages"][6]["detail"].endswith("Re-run to collect more.")


def test_rules_without_a_must_pass_rule_dont_complete_the_plan():
    j = journey(package={"package": {"status": "APPROVED", "version": "0.3.0"}, "rules": [{"severity": "major"}]})
    assert j["stages"][3]["status"] == "todo"
    assert journey(package=None)["stages"][3]["status"] == "todo"


def test_a_run_in_progress_is_shown_instead_of_offering_another():
    j = journey(latest_live=None, decision=None, running={"mode": "live", "done": 12, "total": 60})
    st = j["stages"][4]
    assert st["status"] == "todo" and "conversation 12 of 60" in st["detail"]
    assert st["action"]["tab"] == "runs" and not st["action"].get("run")


def test_each_rule_says_how_it_is_checked_and_what_it_reads():
    from evalgo.web.api import _judges, _rules
    pkg = {"rules": [
        {"id": "a", "severity": "critical", "trigger": {"pred": "always"},
         "requirement": {"first_decisive": [{"pred": "transcript_confirmed"}, {"pred": "event_seen", "args": {"name": "x"}}]}},
        {"id": "b", "severity": "major", "trigger": {"pred": "row_added", "args": {}}, "requirement": {"pred": "judge_says", "args": {"judge": "j"}}},
        {"id": "c", "severity": "critical", "trigger": {"pred": "always"},
         "requirement": {"all": [{"pred": "judge_says", "args": {"judge": "j"}}, {"pred": "diff_only_in", "args": {"tables": []}}]}}],
        "judges": [{"id": "j", "question": "Is it supported?", "k": 3, "min_confidence": 4, "calibration": "not yet calibrated"}]}
    a, b, c = _rules(pkg)
    assert (a.checked_by, a.reads, a.advisory) == ("code", ["events the agent reports", "the conversation"], False)
    assert (b.checked_by, b.advisory) == ("llm_judge", True) and "an LLM judge" in b.reads
    assert c.checked_by == "code_and_judge"
    [j] = _judges(pkg)
    assert (j.votes, j.min_confidence, j.calibration) == (3, 4, "not yet calibrated")


def test_screens_never_show_internal_phase_names():
    assert v.no_phases("not yet calibrated (phase 2.9); results go to NEEDS_REVIEW, never NO_GO") == \
        "not yet calibrated; results go to NEEDS REVIEW, never NO-GO"
    assert v.no_phases("advisory until calibrated in phase 2.9)") == "advisory until calibrated)"
