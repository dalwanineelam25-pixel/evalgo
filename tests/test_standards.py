"""Trust-critical: what the gate accepts from Library standards and judges (packages/standards.py,
packages/load.py). Every doubt must end in a refusal or "not trusted", never a quiet pass."""

import json
import time

import pytest

from packages import standards
from packages.load import bind_rules, validate
from tests.w3_helpers import CONFIRM_RULE, package, w3  # noqa: F401 - fixture


def adopted(pkg: dict, kind: str, oid: str, version: str, params: dict | None = None) -> dict:
    obj = standards.read(kind, oid, version)
    rules = [{**standards.bind_params(r, params or {}), "origin": {"id": oid}} for r in obj.get("rules", [])]
    return {**pkg, "rules": pkg["rules"] + rules,
            "inherits": [{"kind": kind, "id": oid, "version": version, "sha256": standards.digest(obj),
                          **({"params": params} if params else {})}]}


def test_a_package_that_adopts_the_baseline_validates(w3):
    validate(adopted(package(), "baseline", "org-baseline", "1.0.0"))


def test_a_required_check_cant_be_removed_changed_or_weakened(w3):
    base = adopted(package(), "baseline", "org-baseline", "1.0.0")
    dropped = {**base, "rules": [r for r in base["rules"] if r["id"] != "org.every_message_answered"]}
    with pytest.raises(ValueError, match="can't be removed"):
        validate(dropped)
    changed = json.loads(json.dumps(base))
    next(r for r in changed["rules"] if r["id"] == "org.every_message_answered")["requirement"] = {"pred": "always"}
    with pytest.raises(ValueError, match="can't be changed"):
        validate(changed)
    weaker = json.loads(json.dumps(base))
    next(r for r in weaker["rules"] if r["id"] == "org.no_secrets_in_replies")["severity"] = "major"
    with pytest.raises(ValueError, match="raise it, not lower it"):
        validate(weaker)
    stricter = json.loads(json.dumps(base))
    next(r for r in stricter["rules"] if r["id"] == "org.every_message_answered")["severity"] = "critical"
    validate(stricter)


def test_only_an_approved_unexpired_narrow_exception_excuses_a_required_check(w3):
    base = adopted(package(), "baseline", "org-baseline", "1.0.0")
    dropped = {**base, "rules": [r for r in base["rules"] if r["id"] != "org.every_message_answered"]}
    now = time.time()
    exc = {"rule": "org.every_message_answered", "object": "org-baseline", "version": "1.0.0", "reason": "x",
           "approved_by": "head of eng", "approved_at": now - 10, "expires_at": now + 86400}
    validate({**dropped, "exceptions": [exc]})
    for broken in ({"approved_by": None}, {"expires_at": now - 1}, {"expires_at": now + 91 * 86400},
                   {"object": "other"}, {"approved_at": "soon"}):
        with pytest.raises(ValueError):
            validate({**dropped, "exceptions": [{**exc, **broken}]})


def test_a_non_waivable_check_cant_be_excused(w3):
    base = adopted(package(), "baseline", "org-baseline", "1.0.0")
    dropped = {**base, "rules": [r for r in base["rules"] if r["id"] != "org.no_secrets_in_replies"]}
    exc = {"rule": "org.no_secrets_in_replies", "object": "org-baseline", "version": "1.0.0", "reason": "x",
           "approved_by": "ciso", "approved_at": time.time() - 1, "expires_at": time.time() + 86400}
    with pytest.raises(ValueError, match="can't be waived"):
        validate({**dropped, "exceptions": [exc]})


def test_a_changed_or_unpublished_standard_is_refused(w3):
    base = adopted(package(), "baseline", "org-baseline", "1.0.0")
    p = standards.path("baseline", "org-baseline", "1.0.0")
    obj = json.loads(p.read_text())
    p.write_text(json.dumps({**obj, "changelog": "edited after publishing"}))
    with pytest.raises(ValueError, match="changed after"):
        validate(base)
    p.write_text(json.dumps({**obj, "status": "draft"}))
    with pytest.raises(ValueError, match="isn't published"):
        validate({**base, "inherits": [{**base["inherits"][0], "sha256": standards.digest({**obj, "status": "draft"})}]})
    with pytest.raises(ValueError, match="no readable"):
        validate({**base, "inherits": [{**base["inherits"][0], "version": "9.9.9"}]})


def test_agent_specific_mappings_are_bound_and_checked(w3):
    pkg = adopted(package(), "capability", "record-changes", "1.0.0",
                  {"record_tables": ["tickets"], "action_tables": ["tickets"]})
    validate(pkg)
    own = next(r for r in pkg["rules"] if r["id"] == "org.records.only_own_tables")
    assert own["requirement"]["args"]["tables"] == ["tickets"]
    with pytest.raises(ValueError, match="no value"):
        validate(adopted(package(), "capability", "record-changes", "1.0.0", {"record_tables": ["tickets"]}))


def test_an_org_wide_effective_date_requires_adoption(w3):
    p = standards.path("baseline", "org-baseline", "1.1.0")
    p.write_text(json.dumps({**json.loads(p.read_text()), "enforce_from": time.time() - 60}))
    with pytest.raises(ValueError, match="adopt it first"):
        validate(package())
    with pytest.raises(ValueError, match="adopt it first"):
        validate(adopted(package(), "baseline", "org-baseline", "1.0.0"))
    validate(adopted(package(), "baseline", "org-baseline", "1.1.0"))


def test_a_release_policy_floor_holds(w3):
    with pytest.raises(ValueError, match="at least 10"):
        validate(adopted(package(release_policy={"critical_trials": 3}), "release_policy", "standard-release", "1.0.0"))


# --- judges: an untested judge can't block (J7) --------------------------------------------

def judge_entry(oid="refund-promise", version="1.0.0", **over) -> dict:
    obj = standards.read("judge", oid, version)
    return {**standards.definition(obj["judge"]), "library": {"id": oid, "version": version, "sha256": standards.digest(obj)},
            "calibration": {"status": "approved"}, **over}


def judged_rule(jid: str, severity: str = "critical") -> dict:
    return {"id": f"r.{jid}", "statement": "s", "severity": severity, "trigger": {"pred": "always"},
            "requirement": {"pred": "judge_says", "args": {"judge": jid}}}


def test_a_calibrated_published_judge_is_trusted_and_may_back_a_critical_rule(w3):
    ok, why = standards.judge_trust(judge_entry())
    assert ok, why
    pkg = package(judges=[judge_entry()], rules=[CONFIRM_RULE, judged_rule("refund-promise")])
    validate(pkg)
    bound = bind_rules(pkg, {})
    assert bound[1]["_judge_trusted"] is True and "_judge_trusted" not in bound[0]


@pytest.mark.parametrize("why,entry", [
    ("no library ref", {"id": "j", "kind": "llm_rubric", "question": "q?"}),
    ("edited copy", "edited"),
    ("draft judge", "draft"),
])
def test_an_untested_judge_cant_back_a_critical_rule(w3, why, entry):
    if entry == "edited":
        entry = judge_entry(endpoint={"url": "stub://refund-promise", "timeout_s": 9})
    elif entry == "draft":
        entry = judge_entry("reply-grounded")
    jid = entry["id"]
    with pytest.raises(ValueError, match="critical but rests on judge"):
        validate(package(judges=[entry], rules=[CONFIRM_RULE, judged_rule(jid)]))
    # Advisory is allowed, and bind_rules marks it untrusted so its verdict can't count.
    pkg = package(judges=[entry], rules=[CONFIRM_RULE, judged_rule(jid, "major")])
    validate(pkg)
    assert bind_rules(pkg, {})[1]["_judge_trusted"] is False


def test_a_tampered_or_mismatched_calibration_report_isnt_trusted(w3):
    obj = standards.read("judge", "refund-promise", "1.0.0")
    sha = obj["calibration"]["report_sha256"]
    rp = standards.LIBRARY / "judge" / "refund-promise" / "calibration" / f"{sha}.json"
    report = json.loads(rp.read_text())
    rp.write_text(json.dumps({**report, "metrics": {**report["metrics"], "agreement": 1.0, "n": 99}}))
    assert standards.judge_trust(judge_entry())[0] is False
    rp.unlink()
    assert standards.judge_trust(judge_entry())[0] is False


def test_report_thresholds_can_ask_for_more_never_less(w3):
    weak = {"n": 5, "by_expected": {"PASS": 2, "FAIL": 2, "UNCERTAIN": 0}, "agreement": 0.5, "kappa": 0.0,
            "false_block_rate": 0.5, "missing_input_passes": 0, "error_passes": 0}
    ok, short = standards.meets(weak, {"min_pass": 0, "min_agreement": 0.0, "max_false_block": 1.0, "min_kappa": -1})
    assert not ok and len(short) >= 5
    good = {"n": 12, "by_expected": {"PASS": 5, "FAIL": 5, "UNCERTAIN": 2}, "agreement": 0.9, "kappa": 0.8,
            "false_block_rate": 0.0, "missing_input_passes": 0, "error_passes": 0}
    assert standards.meets(good, {})[0]
    assert not standards.meets(good, {"min_agreement": 0.95})[0]
    assert not standards.meets({**good, "missing_input_passes": 1}, {})[0]


# --- decision 012: a GO must cover every applicable required standard ------------------

def test_a_plan_without_the_required_standards_isnt_covered(w3):
    pkg = package()   # declares a tool that changes records
    missing = {m["id"] for m in standards.uncovered_required(pkg)}
    assert missing == {"org-baseline", "record-changes", "standard-release"}       # not the optional domain pack
    assert standards.coverage_problem(pkg).startswith("doesn't cover required standards ")
    read_only = package(agent_profile={"purpose": "answer", "tools": [{"name": "search", "changes_records": False}]})
    assert {m["id"] for m in standards.uncovered_required(read_only)} == {"org-baseline", "standard-release"}


def test_any_adopted_version_covers_a_standard_and_a_full_exception_excuses_it(w3):
    pkg = adopted(package(), "baseline", "org-baseline", "1.0.0")      # an older version still covers it (K4)
    pkg["inherits"] += [{"kind": "release_policy", "id": "standard-release", "version": "1.0.0"}]
    assert {m["id"] for m in standards.uncovered_required(pkg)} == {"record-changes"}
    now = time.time()
    rules = standards.read("capability", "record-changes", "1.0.1")["rules"]
    pkg["exceptions"] = [{"rule": r["id"], "object": "record-changes", "version": "1.0.1", "reason": "x",
                          "approved_by": "ciso", "approved_at": now - 1, "expires_at": now + 86400} for r in rules]
    assert standards.coverage_problem(pkg) is None
    pkg["exceptions"] = pkg["exceptions"][:1]                         # only some checks excused: still uncovered
    assert standards.coverage_problem(pkg) == "doesn't cover required standard Record-changing agents v1.0.1"


def test_a_retired_only_standard_is_no_longer_required(w3):
    for v in standards.versions("baseline", "org-baseline"):
        p = standards.path("baseline", "org-baseline", v)
        p.write_text(json.dumps({**json.loads(p.read_text()), "status": "retired"}))
    assert "org-baseline" not in {m["id"] for m in standards.uncovered_required(package())}


def test_an_unreadable_library_fails_closed(w3, monkeypatch):
    monkeypatch.setattr(standards, "latest_required", lambda root=None: (_ for _ in ()).throw(OSError("disk")))
    assert "can't be read" in standards.coverage_problem(package())


# --- found by the new-agent acceptance test (16 Nov) ----------------------------------------

@pytest.mark.parametrize("expr, problem", [
    ({"all": []}, "empty list of checks"),
    ({"pred": "state_became", "args": {"table": "orders", "key": "A1", "field_name": "status",
                                       "value": {"any": [{"pred": "always"}]}}}, "a check where a value belongs"),
    ({"pred": "state_became", "args": {"table": "orders"}}, "isn't given the arguments it takes"),
    ({"pred": "row_added", "args": {"table": "refund_requests", "where": {}}}, "no table called refund_requests"),
    ({"pred": "rows_changed_in", "args": {"tables": ["orders", "ledger"]}}, "no table called ledger"),
    ({"pred": "state_became", "args": {"table": "refunds", "key": "R1", "field_name": "status", "value": "done"}},
     "refunds has no column called status"),
    ({"pred": "row_added", "args": {"table": "refunds", "where": {"total__gt": 100}}}, "refunds has no column called total"),
])
def test_a_drafted_rule_that_could_never_trigger_is_not_checkable(expr, problem):
    problems = standards.expr_problems(expr, {"orders": {"id", "status"}, "refunds": {"id", "order_id", "amount"}})
    assert any(problem in p for p in problems), problems


def test_a_well_formed_rule_is_checkable_and_unknown_tables_are_not_guessed():
    ok = {"all": [{"pred": "row_added", "args": {"table": "refunds", "where": {"amount__gt": 100}}},
                  {"pred": "user_confirmed_in_words", "args": {}}]}
    assert standards.expr_problems(ok, {"orders": {"id", "status"}, "refunds": {"id", "order_id", "amount"}}) == []
    assert standards.expr_problems({"pred": "row_added", "args": {"table": "anything", "where": {}}}) == []   # tables unknown
