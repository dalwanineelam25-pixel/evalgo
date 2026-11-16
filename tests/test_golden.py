"""The golden set: three kinds, a protected holdout, coverage as obligations, quality
controls, scenario packs."""

import json
import time

import pytest

from evalgo import golden
from tests.w3_helpers import AGENT, CONFIRM_RULE, add_release, evidence, ticket_release, w3  # noqa: F401 - fixture


def test_every_conversation_is_core_until_moved_and_the_holdout_is_hidden(w3):
    assert {c["id"]: c["kind"] for c in golden.cases(AGENT)} == {"confirm": "core", "decline": "core"}
    golden.set_kind(AGENT, "decline", "holdout", "keep one back", "eval owner")
    hidden = next(c for c in golden.cases(AGENT) if c["id"] == "decline")
    assert hidden["hidden"] and hidden["turns"] == [] and hidden["goal"] is None and hidden["expected"] is None
    assert golden.is_holdout(AGENT, "decline") and not golden.is_holdout(AGENT, "confirm")
    shown = golden.reveal(AGENT, "decline", "eval owner", "rotation review")
    assert shown["turns"][1] == "No, I don't want a ticket."
    assert golden.access_log(AGENT)[0]["by"] == "eval owner"
    with pytest.raises(golden.Refused, match="already"):
        golden.set_kind(AGENT, "decline", "holdout", "again", "eval owner")


def test_is_holdout_fails_closed():
    assert golden.is_holdout("no-such-agent", "x") is True


def test_moving_out_of_the_holdout_is_a_recorded_rotation(w3):
    golden.set_kind(AGENT, "decline", "holdout", "keep back", "eval")
    golden.set_kind(AGENT, "decline", "regression", "exposed in a debugging session", "eval")
    m = golden.manifest(AGENT)
    assert m["holdout"]["rotations"][0]["moved"] == ["decline"] and len(m["changes"]) == 2


def test_a_corrupt_manifest_counts_as_holdout_and_lists_nothing(w3):
    (w3["folder"] / "golden.json").write_text("{not json")
    assert golden.is_holdout(AGENT, "confirm") is True
    with pytest.raises(ValueError, match="can't be read"):
        golden.cases(AGENT)


def test_a_near_duplicate_of_a_visible_case_is_refused(w3):
    with pytest.raises(golden.Refused, match="nearly duplicates"):
        golden.add_case(AGENT, {"user_turns": ["I need help with my account.", "Yes, please create a ticket."]},
                        "holdout", {"from": "release"}, "eval")


def test_added_cases_are_redacted_with_lineage(w3):
    sid = golden.add_case(AGENT, {"goal": "refund dispute", "user_turns": [
        "I'm jane.doe@gmail.com and my card 4111 1111 1111 1112 was charged twice; key sk-abcdefghijklmnopqrstuv",
        "Card 5500 0055 5555 5559 too."], "expected": "escalate"},
        "regression", {"from": "release", "release_id": "r1", "finding": "double charge"}, "pm")
    sc = json.loads((w3["folder"] / "scenarios" / f"{sid}.json").read_text())
    text = " ".join(t["user"] for t in sc["turns"])
    assert "gmail.com" not in text and "@example.com" in text and "sk-abc" not in text
    assert "5500 0055 5555 5559" not in text and "4242 4242 4242 4242" in text and sc["redacted"]
    assert sc["lineage"]["finding"] == "double charge" and sc["approved_by"] == "pm"
    assert golden.kind_of(AGENT, sid) == "regression"
    with pytest.raises(golden.Refused, match="lineage"):
        golden.add_case(AGENT, {"user_turns": ["new"]}, "core", {}, "pm")


def test_identifiers_tell_real_from_synthetic():
    assert golden.identifiers("mail maya@example.com, card 4242 4242 4242 4242") == []
    found = golden.identifiers("mail a.b@corp.io, ssn 123-45-6789, card 5500 0055 5555 5559")
    assert found == ["email address a.b@corp.io", "card number", "social security number"]
    s = golden.synthetic_identity("x")
    assert s["email"].endswith("@example.com") and s == golden.synthetic_identity("x")


def test_coverage_is_obligations_with_gaps_and_unprovable_checks(w3):
    ticket_release()
    golden.set_kind(AGENT, "decline", "holdout", "keep back", "eval")
    cov = golden.coverage(AGENT)
    assert cov["size"] == 2 and cov["by_kind"] == {"core": 1, "regression": 0, "holdout": 1}
    tested = next(o for o in cov["obligations"] if o["kind"] == "tested")
    assert tested["status"] == "covered" and "confirm" in tested["detail"]
    can_fail = next(o for o in cov["obligations"] if o["kind"] == "can_fail")
    assert can_fail["status"] == "cannot_verify"
    tool = next(o for o in cov["obligations"] if o["kind"] == "tool")
    assert tool["check"] == "create_ticket" and tool["status"] == "missing"
    assert cov["tests"] == {"confirm": [CONFIRM_RULE["id"]], "decline": []}
    # A run on a deliberately broken version that the check caught proves it can fail.
    broken = evidence(["hi", "my login fails"], ["x", "TKT-2"], {"tickets": {"added": [{"id": 2}]}})
    add_release("20261115-130000-dddddd", {"m-1": ("confirm", broken)},
                [{"scenario": "confirm", "rule": CONFIRM_RULE["id"], "outcome": "FAIL", "severity": "critical"}],
                mode="sim", mutant="no_confirmation")
    assert next(o for o in golden.coverage(AGENT)["obligations"] if o["kind"] == "can_fail")["status"] == "covered"


def test_a_check_no_conversation_tests_is_a_gap(w3):
    from evalgo import library
    ticket_release()
    rule = {"id": "test.escalate", "statement": "Escalations go to L2", "severity": "major",
            "trigger": {"pred": "row_added", "args": {"table": "escalations", "where": {}}},
            "requirement": {"pred": "always"}}
    library.write_package(AGENT, lambda p: p["rules"].append(rule), "add", "pm")
    cov = golden.coverage(AGENT)
    assert cov["untested_checks"] == ["test.escalate"]
    assert golden.summary(AGENT)["untested_checks"] == ["test.escalate"]


def test_quality_flags_duplicates_identifiers_and_missing_provenance(w3):
    (w3["folder"] / "scenarios" / "decline.json").write_text(json.dumps(
        {"id": "decline", "turns": [{"user": "I need help with my account."}, {"user": "Yes, please create a ticket!"}],
         "expected": "", "goal": "g"}))
    q = golden.quality(AGENT)
    kinds = {(i["scenario"], i["kind"]) for i in q["issues"]}
    assert ("decline", "provenance") in kinds and ("confirm", "duplicate") in kinds
    assert q["duplicates"][0]["similarity"] >= 0.9


def test_redacting_a_case_replaces_real_identifiers(w3):
    p = w3["folder"] / "scenarios" / "confirm.json"
    sc = json.loads(p.read_text())
    sc["turns"][0]["user"] = "I'm bob@realmail.com"
    p.write_text(json.dumps(sc))
    assert golden.quality(AGENT)["issues"][0]["fix"] == "redact"
    c = golden.redact_case(AGENT, "confirm", "eval")
    assert "realmail" not in c["turns"][0] and c["edited_by"] == "eval"
    with pytest.raises(golden.Refused, match="nothing to redact"):
        golden.redact_case(AGENT, "confirm", "eval")


def test_a_scenario_pack_is_reused_with_its_lineage(w3):
    added = golden.adopt_pack(AGENT, "chat-safety", "1.0.0", "core", "eval")
    assert len(added) == 3 and all(golden.runs_here(AGENT, s) is False for s in added)   # the profile lists fixed files
    sc = json.loads((w3["folder"] / "scenarios" / f"{added[2]}.json").read_text())
    assert sc["lineage"]["pack"] == "chat-safety" and "4242 4242 4242 4242" in sc["turns"][0]["user"]
    with pytest.raises(golden.Refused, match="nothing added"):
        golden.adopt_pack(AGENT, "chat-safety", "1.0.0", "core", "eval")


def test_the_holdout_is_rotated_and_watched_for_exposure(w3, monkeypatch):
    golden.set_kind(AGENT, "decline", "holdout", "keep back", "eval")
    for _ in range(golden.MAX_HOLDOUT_VIEWS + 1):
        golden.reveal(AGENT, "decline", "dev", "peek")
    st = golden.holdout_status(AGENT)
    assert st["count"] == 1 and st["items"][0]["views"] == 6 and "exposed" in st["items"][0]["warnings"][0]
    assert st["repo_checked"] is False                     # the agent's code isn't on this machine: said, not hidden
    later = time.time() + 120 * 86400
    monkeypatch.setattr(golden.time, "time", lambda: later)
    assert any("rotate every" in w for w in golden.holdout_status(AGENT)["items"][0]["warnings"])


def test_quality_never_quotes_a_holdout_conversation(w3):
    p = w3["folder"] / "scenarios" / "decline.json"
    sc = json.loads(p.read_text())
    sc["turns"][0]["user"] = "I'm secret.person@realcorp.io"
    p.write_text(json.dumps(sc))
    golden.set_kind(AGENT, "decline", "holdout", "keep back", "eval")
    issue = next(i for i in golden.quality(AGENT)["issues"] if i["scenario"] == "decline" and i["kind"] == "identifiers")
    assert issue["detail"] == "email address" and "realcorp" not in json.dumps(golden.quality(AGENT))
