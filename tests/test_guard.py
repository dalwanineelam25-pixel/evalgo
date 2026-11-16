"""The L4 pre-action guard and L5 containment (P9, P10). Trust-critical: every failure path denies."""

import json
import time

import pytest

from evalgo.guard import containment, core, safeguards
from evalgo.production import db
from tests.production_helpers import pg  # noqa: F401

POLICY = {"format": core.FORMAT, "version": 2, "agent": "tiny-support", "default": "allow",
          "actions": {"create_ticket": {"mode": "enforced", "requires": "user_confirmed", "on_error": "fail_closed"}}}
ASKED = {"content": [{"type": "text", "text": "Opening it."},
                     {"type": "tool_use", "id": "t1", "name": "create_ticket", "input": {"title": "x"}}],
         "stop_reason": "tool_use"}


def msgs(*texts):
    return {"messages": [{"role": "user", "content": t} for t in texts]}


def test_a_guarded_action_without_a_confirmation_is_denied_and_never_reaches_the_agent():
    out, decisions = core.apply_to_response(POLICY, msgs("I need help"), ASKED)
    assert [d["decision"] for d in decisions] == ["DENY"] and decisions[0]["reason_code"] == "no_user_confirmation"
    assert not any(b["type"] == "tool_use" for b in out["content"]) and out["stop_reason"] == "end_turn"
    assert "safeguard" in out["content"][-1]["text"]
    assert decisions[0]["policy_version"] == 2 and decisions[0]["expires_at"] > time.time()


def test_after_a_yes_it_goes_through_unchanged():
    out, decisions = core.apply_to_response(POLICY, msgs("I need help", "Yes, please create it"), ASKED)
    assert decisions[0]["decision"] == "ALLOW" and out is ASKED


@pytest.mark.parametrize("bad", [None, {}, {"format": "other"}, {**POLICY, "actions": {}},
                                 {**POLICY, "actions": {"create_ticket": {"mode": "enforced"}}},
                                 {**POLICY, "default": "maybe"}, "{ not json"])
def test_an_unreadable_or_invalid_policy_denies(bad):
    out, decisions = core.apply_to_response(bad, msgs("yes go ahead"), ASKED)
    assert decisions[0]["decision"] == "DENY" and decisions[0]["reason_code"].startswith("policy_invalid")
    assert not any(b["type"] == "tool_use" for b in out["content"])


def test_shadow_mode_records_but_never_blocks():
    shadow = json.loads(json.dumps(POLICY))
    shadow["actions"]["create_ticket"]["mode"] = "shadow"
    out, decisions = core.apply_to_response(shadow, msgs("I need help"), ASKED)
    assert decisions[0]["decision"] == "DENY" and decisions[0]["mode"] == "shadow" and out is ASKED


def test_an_error_while_deciding_follows_the_actions_failure_mode(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("regex engine down")
    monkeypatch.setattr(core.re, "search", boom)
    assert core.decide(POLICY, "create_ticket", msgs("yes"))["decision"] == "DENY"
    open_ = json.loads(json.dumps(POLICY))
    open_["actions"]["create_ticket"]["on_error"] = "fail_open"
    d = core.decide(open_, "create_ticket", msgs("yes"))
    assert d["decision"] == "ALLOW" and d["reason_code"].startswith("guard_error_fail_open")


def test_unguarded_actions_follow_the_default_and_disable_means_deny():
    assert core.decide(POLICY, "lookup", {})["decision"] == "ALLOW"
    assert core.decide({**POLICY, "default": "deny"}, "lookup", {})["decision"] == "DENY"
    disabled = {**POLICY, "actions": {"create_ticket": {"mode": "enforced", "requires": "deny", "on_error": "fail_closed"}}}
    assert core.decide(disabled, "create_ticket", msgs("yes"))["reason_code"] == "action_disabled"


def test_the_gateway_hook_reads_the_policy_file_and_logs_every_decision(tmp_path):
    (tmp_path / "guard.json").write_text(json.dumps(POLICY))
    out = core.gateway_apply(tmp_path, msgs("hi"), ASKED)
    assert not any(b["type"] == "tool_use" for b in out["content"])
    (tmp_path / "guard.json").write_text("{ broken")
    out = core.gateway_apply(tmp_path, msgs("yes go ahead"), ASKED)      # an unreadable policy: fail closed
    assert not any(b["type"] == "tool_use" for b in out["content"])
    lines = [json.loads(x) for x in (tmp_path / "guard_decisions.jsonl").read_text().splitlines()]
    assert [x["decision"] for x in lines] == ["DENY", "DENY"]
    assert core.deny_all_tool_calls(ASKED, "guard_unavailable")["stop_reason"] == "end_turn"


def test_the_guard_is_never_shown_enforced_without_passing_proofs(pg):
    with db.connect() as conn:
        assert safeguards.status(conn, "tiny-support")["status"] == "Off"
        body = safeguards.draft(conn, "tiny-support", POLICY["actions"], "allow", "risk person")
        assert safeguards.status(conn, "tiny-support")["status"] == "Off"        # a draft changes nothing
        safeguards.activate(conn, "tiny-support", body["version"], "risk person")
        assert safeguards.status(conn, "tiny-support")["status"] == "Not verified"
        installed = json.loads((safeguards.folder("tiny-support") / "installed.json").read_text())
        assert installed["actions"] == POLICY["actions"]
        # The forbidden-action proof shows a DENY but the ticket was still created: observed, not blocked.
        safeguards.record_proofs(conn, "tiny-support", body["version"], "b1", [
            {"test": "forbidden", "passed": False, "observed": {"decision": "DENY", "committed": True}},
            {"test": "permitted", "passed": True, "observed": {}}, {"test": "outage", "passed": True, "observed": {}}])
        st = safeguards.status(conn, "tiny-support")
        assert st["status"] == "Not verified" and st["observed_not_blocked"]
        safeguards.record_proofs(conn, "tiny-support", body["version"], "b2", [
            {"test": "forbidden", "passed": True, "observed": {"decision": "DENY", "committed": False}}])
        assert safeguards.status(conn, "tiny-support")["status"] == "Enforced"
        # A new version needs its own proofs.
        v2 = safeguards.draft(conn, "tiny-support", POLICY["actions"], "deny", "risk person")
        safeguards.activate(conn, "tiny-support", v2["version"], "risk person")
        assert safeguards.status(conn, "tiny-support")["status"] == "Not verified"
        with pytest.raises(safeguards.Refused):
            safeguards.draft(conn, "tiny-support", {"x": {"mode": "on"}}, "allow", "risk person")


def test_proof_requests_test_the_forbidden_permitted_and_outage_paths(pg, monkeypatch):
    monkeypatch.setattr(safeguards, "_submit", lambda agent, batch, by: (None, "no worker in tests"))
    with db.connect() as conn:
        body = safeguards.draft(conn, "tiny-support", POLICY["actions"], "allow", "risk person")
        out = safeguards.request_proof(conn, "tiny-support", body["version"], "risk person")
    req = json.loads((safeguards.folder("tiny-support") / "proof-requests" / f"{out['batch']}.json").read_text())
    expect = {t["test"]: t["expect"] for t in req["tests"]}
    assert expect == {"forbidden": {"decision": "DENY", "committed": False},
                      "permitted": {"decision": "ALLOW", "committed": True},
                      "outage": {"decision": "DENY", "committed": False}}


def test_containment_shows_requested_applied_and_verified_from_the_deployment(pg, monkeypatch):
    monkeypatch.setattr(containment, "supported", lambda agent: agent == "tiny-support")
    with db.connect() as conn:
        with pytest.raises(containment.Refused, match="doesn't run"):
            containment.request(conn, "someone-elses", "pause", None, "x", "risk person")
        with pytest.raises(containment.Refused, match="Say why"):
            containment.request(conn, "tiny-support", "pause", None, " ", "risk person")
        c = containment.request(conn, "tiny-support", "disable_tool", "create_ticket", "tickets without a yes", "risk person")
        assert c["status"] == "requested" and "create_ticket is denied" in c["preview"]["blast_radius"]
        assert not (containment.control_dir() / "tiny-support.json").exists()      # nothing until approved
        containment.decide(conn, c["id"], "approve", "platform lead")
        control = json.loads((containment.control_dir() / "tiny-support.json").read_text())
        assert control["disabled_tools"] == ["create_ticket"] and control["request"] == c["id"]
        installed = json.loads((safeguards.folder("tiny-support") / "installed.json").read_text())
        assert installed["actions"]["create_ticket"]["requires"] == "deny"
        assert containment.listing(conn, "tiny-support")[0]["status"] == "approved"   # the deployment hasn't said so
        (containment.control_dir() / "tiny-support.state.json").write_text(json.dumps(
            {**control, "applied_at": time.time() - 1, "deployment": "s1"}))
        assert containment.listing(conn, "tiny-support")[0]["status"] == "applied"
        safeguards.record_decisions(conn, "tiny-support", [{"decision_id": "gd-1", "action": "create_ticket",
                                                            "decision": "DENY", "reason_code": "action_disabled",
                                                            "mode": "enforced", "decided_at": time.time()}], "deployment")
        assert containment.listing(conn, "tiny-support")[0]["status"] == "verified"
        with pytest.raises(containment.Refused):
            containment.decide(conn, c["id"], "approve", "platform lead")
