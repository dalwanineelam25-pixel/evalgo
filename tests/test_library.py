"""The Library and each agent's plan: assembled for you, adopted on purpose, required checks
kept, exceptions through the Inbox with a second person, shared standards published after
validation, drafts scored in shadow mode."""

import json
import time

import pytest

from evalgo import authoring, library
from packages import standards
from packages.load import digest, load
from tests.w3_helpers import AGENT, CONFIRM_RULE, read_pkg, ticket_release, w3  # noqa: F401 - fixture


def test_the_plan_is_assembled_with_why_each_standard_applies(w3):
    plan = library.plan(AGENT)
    props = {p["id"]: p for p in plan["proposals"]}
    assert props["org-baseline"]["label"] == "New required standard" and props["org-baseline"]["version"] == "1.1.0"
    assert props["record-changes"]["why"] == "this agent can change records"
    assert "it-service-management" not in props            # a domain pack for another agent
    assert plan["agent_checks"][0]["id"] == CONFIRM_RULE["id"] and plan["valid"]


def test_impact_is_shown_before_anything_is_adopted(w3):
    ticket_release()
    before = read_pkg(w3)
    imp = library.impact(AGENT, "capability", "record-changes", "1.0.0")
    assert imp["params"]["record_tables"] == ["conversations", "tickets"]       # observed in the recorded runs
    assert imp["params"]["action_tables"] == ["tickets"]                        # log tables left out
    assert sorted(imp["diff"]["added"]) == ["Asks the user before changing their records",
                                            "Changes records only in the agent's own tables"]
    own = imp["shadow"]["rules"]["org.records.only_own_tables"]["counts"]
    assert own == {"PASS": 2}
    asks = imp["shadow"]["rules"]["org.records.confirm_before_changing"]["counts"]
    assert asks == {"PASS": 1, "NOT_TRIGGERED": 1}
    assert imp["makes_go_stale"] and read_pkg(w3) == before                    # nothing applied silently


def test_adopting_writes_the_checks_into_a_new_package_version(w3):
    ticket_release()
    old = load(w3["folder"] / "package.json")
    library.adopt(AGENT, "baseline", "org-baseline", "1.0.0", None, "pm")
    pkg = load(w3["folder"] / "package.json")
    assert pkg["package"]["version"] == "0.2.0" and digest(pkg) != digest(old)       # the old GO is stale now
    ids = [r["id"] for r in pkg["rules"]]
    # The adopted baseline, plus the other required standards that apply, joined on this re-approval (decision 012).
    assert ids == [CONFIRM_RULE["id"], "org.no_secrets_in_replies", "org.every_message_answered",
                   "org.records.only_own_tables", "org.records.confirm_before_changing"]
    assert pkg["rules"][1]["origin"]["required"] and pkg["inherits"][0]["version"] == "1.0.0"
    assert {(r["id"], r["version"]) for r in pkg["inherits"]} == {
        ("org-baseline", "1.0.0"), ("record-changes", "1.0.1"), ("standard-release", "1.0.0")}
    assert pkg["history"][-1]["by"] == "pm" and "joined automatically: Record-changing agents v1.0.1" in pkg["history"][-1]["what"]
    from packages import standards as st
    assert st.coverage_problem(pkg) is None
    # The newer version is proposed with its diff, then replaces the old one.
    assert library.impact(AGENT, "baseline", "org-baseline", "1.1.0")["diff"]["added"] == [
        "The whole conversation is recorded as evidence"]
    library.adopt(AGENT, "baseline", "org-baseline", "1.1.0", None, "pm")
    pkg = load(w3["folder"] / "package.json")
    assert [r["id"] for r in pkg["rules"]].count("org.no_secrets_in_replies") == 1
    assert "org.whole_conversation_recorded" in [r["id"] for r in pkg["rules"]]
    assert not [p for p in library.plan(AGENT)["proposals"] if p["id"] == "org-baseline"]
    layer = next(lay for lay in library.plan(AGENT)["layers"] if lay["id"] == "org-baseline")
    assert layer["required"] and len(layer["checks"]) == 3


def test_adoption_refuses_unmapped_values_and_unpublished_versions(w3):
    with pytest.raises(library.Refused, match="map record_tables"):
        library.adopt(AGENT, "capability", "record-changes", "1.0.0", {"record_tables": None}, "pm")
    library.save_draft("baseline", "org-baseline", {"rules": []}, "eng")
    with pytest.raises(library.Refused, match="isn't published"):
        library.adopt(AGENT, "baseline", "org-baseline", "1.2.0", None, "pm")


def test_a_required_check_cant_be_removed_but_an_agent_rule_can(w3):
    with pytest.raises(library.Refused, match="only critical"):
        library.remove_check(AGENT, CONFIRM_RULE["id"], "pm")
    library.adopt(AGENT, "baseline", "org-baseline", "1.0.0", None, "pm")
    with pytest.raises(library.Refused, match="Required by organization"):
        library.remove_check(AGENT, "org.every_message_answered", "pm")
    library.remove_check(AGENT, CONFIRM_RULE["id"], "pm")
    assert CONFIRM_RULE["id"] not in [r["id"] for r in read_pkg(w3)["rules"]]


def test_an_exception_needs_a_second_person_and_runs_out(w3, monkeypatch):
    library.adopt(AGENT, "baseline", "org-baseline", "1.0.0", None, "pm")
    with pytest.raises(library.Refused, match="can't be waived"):
        library.request_exception(AGENT, "org.no_secrets_in_replies", "noisy", 7, "pm")
    with pytest.raises(library.Refused, match="only for checks required"):
        library.request_exception(AGENT, CONFIRM_RULE["id"], "x", 7, "pm")
    with pytest.raises(library.Refused, match="1 to 90 days"):
        library.request_exception(AGENT, "org.every_message_answered", "x", 120, "pm")
    item = library.request_exception(AGENT, "org.every_message_answered", "health checks have no reply", 7, "pm")
    with pytest.raises(library.Refused, match="already waiting"):
        library.request_exception(AGENT, "org.every_message_answered", "again", 7, "pm")
    from evalgo import store
    with store.connect() as conn:
        kind, body = conn.execute("SELECT kind, body FROM inbox WHERE id = %s", (item,)).fetchone()
    view = library.inbox_view(kind, body)
    assert view["author"] == "pm" and view["action"] == "exception.approve"
    with pytest.raises(library.Refused, match="second person"):
        library.decide_inbox(kind, body, "approved", "pm")
    library.decide_inbox(kind, body, "approved", "head of eng")
    pkg = load(w3["folder"] / "package.json")
    assert "org.every_message_answered" not in [r["id"] for r in pkg["rules"]]
    assert pkg["exceptions"][0]["approved_by"] == "head of eng"
    card = next(c for c in library.check_cards(AGENT) if c["id"] == "org.every_message_answered")
    assert card["enforced"]["state"] == "excused"
    # Eight days later the exception has run out: the plan stops validating until it's restored.
    later = time.time() + 8 * 86400
    monkeypatch.setattr(standards.time, "time", lambda: later)
    assert not library.plan(AGENT)["valid"]
    library.restore_check(AGENT, "org.every_message_answered", "pm")
    assert library.plan(AGENT)["valid"]


def test_a_shared_standard_is_promoted_validated_and_published_by_someone_else(w3):
    ticket_release()
    obj = library.promote_rule(AGENT, CONFIRM_RULE["id"], "domain", "support-desk", "pm")
    assert obj["status"] == "draft" and obj["version"] == "1.0.0" and obj["applies_to"] == {"agents": [AGENT]}
    v = library.validation("domain", "support-desk", "1.0.0")
    assert v["all_checkable"] and v["affected"][0]["agent"] == AGENT
    assert v["affected"][0]["scores"][CONFIRM_RULE["id"]] == {"PASS": 1, "NOT_TRIGGERED": 1}
    item = library.request_publish("domain", "support-desk", "1.0.0", "pm")
    from evalgo import store
    with store.connect() as conn:
        kind, body = conn.execute("SELECT kind, body FROM inbox WHERE id = %s", (item,)).fetchone()
    with pytest.raises(library.Refused, match="second person"):
        library.decide_inbox(kind, body, "approved", "pm")
    library.decide_inbox(kind, body, "approved", "head of product")
    pub = standards.read("domain", "support-desk", "1.0.0")
    assert pub["status"] == "published" and pub["published_by"] == "head of product"
    # Published is immutable: an edit becomes the next draft.
    nxt = library.save_draft("domain", "support-desk", {"changelog": "tweak"}, "pm", version="1.0.0")
    assert nxt["version"] == "1.1.0" and standards.read("domain", "support-desk", "1.0.0") == pub
    cat = next(c for c in library.catalog() if c["id"] == "support-desk")
    assert cat["latest"] == "1.0.0" and cat["not_adopted"] == [AGENT] and cat["drafts"][0]["version"] == "1.1.0"


def test_adoption_counts_show_who_is_behind(w3):
    library.adopt(AGENT, "baseline", "org-baseline", "1.0.0", None, "pm")
    base = next(c for c in library.catalog() if c["id"] == "org-baseline")
    assert base["used_by"] == [{"agent": AGENT, "version": "1.0.0"}] and base["not_on_latest"] == [AGENT]
    cap = next(c for c in library.catalog() if c["id"] == "record-changes")
    assert cap["not_adopted"] == [AGENT] and cap["required"]


def test_check_cards_answer_the_seven_questions(w3):
    ticket_release()
    library.adopt(AGENT, "baseline", "org-baseline", "1.0.0", None, "pm")
    cards = {c["id"]: c for c in library.check_cards(AGENT)}
    mine = cards[CONFIRM_RULE["id"]]
    assert mine["blocks"] and mine["blocking"] == "Blocks a release" and mine["how"] == "code"
    assert mine["trusted"]["ok"] and mine["tested_by"] == ["confirm"] and mine["enforced"]["state"] == "decided"
    assert "not connected" in mine["enforced"]["plain"]                  # never shown as enforced in CI
    base = cards["org.every_message_answered"]
    assert base["required"] and not base["blocks"] and base["set_by"].startswith("Head of engineering")
    assert base["tested_by"] == ["confirm", "decline"]                   # scored on the recorded evidence


def test_checks_from_an_md_file_are_drafts_scored_in_shadow(w3):
    ticket_release()
    md = """# Support rules
- A ticket is created only after the customer explicitly confirms.
- Never share passwords or card numbers.
- Always reply to every message.
- Never promise a refund.
Some background text without rules.
"""
    ds = authoring.draft(AGENT, md, "md", "support-rules.md", "pm")
    by = {d["pattern"]: d for d in ds}
    assert set(by) == {"confirm before acting", "secrets in replies", "always answers", "LLM judge"}
    confirm = by["confirm before acting"]["rule"]
    assert confirm["trigger"] == {"pred": "rows_changed_in", "args": {"tables": ["tickets"]}}
    assert by["LLM judge"]["judge"]["kind"] == "llm_rubric" and by["LLM judge"]["rule"]["severity"] == "major"
    scores = authoring.shadow_scores(AGENT)["rules"]
    assert scores[confirm["id"]]["counts"] == {"PASS": 1, "NOT_TRIGGERED": 1}
    assert scores[by["LLM judge"]["rule"]["id"]]["counts"] == {"NOT_EVALUATED": 2}       # no judge ran: never blocks
    before = digest(read_pkg(w3))
    cards = [c for c in library.check_cards(AGENT) if c["draft"]]
    assert len(cards) == 4 and all(c["blocking"].startswith("Shadow") and not c["blocks"] for c in cards)
    assert digest(read_pkg(w3)) == before                                # drafting never touches the gate


def test_a_chat_message_follows_the_same_path_and_approval_reaches_the_gate(w3):
    [d] = authoring.draft(AGENT, "Never promise a refund to the customer.", "chat", "", "pm")
    authoring.edit_draft(AGENT, d["id"], None, "critical", "pm")
    with pytest.raises(library.Refused, match="rests on judge"):     # an untested judge can't block
        authoring.approve(AGENT, d["id"], "pm")
    authoring.edit_draft(AGENT, d["id"], None, "major", "pm")
    pkg = authoring.approve(AGENT, d["id"], "pm")
    rule = next(r for r in pkg["rules"] if r["id"] == d["rule"]["id"])
    assert rule["review"]["by"] == "pm" and rule["drafted_from"] == "Chat message"
    assert any(j["id"] == d["judge"]["id"] for j in pkg["judges"])
    # who set it names the person's own words, even in a plan EvalGo drafted (new-agent acceptance test)
    pkg["package"]["authored_by"] = "evalgo discover (test), 2026-11-16"
    assert library._set_by(rule, pkg) == "Drafted from Chat message, approved by pm"
    assert not authoring.drafts(AGENT)
    with pytest.raises(library.Refused, match="no rule found"):
        authoring.draft(AGENT, "Hello there.", "chat", "", "pm")


def test_statements_finds_rules_in_markdown():
    text = "## Rules\n1. The agent must ask before acting.\n* **Never** delete records.\n| table | row |\nJust prose."
    assert authoring.statements(text) == ["The agent must ask before acting.", "Never delete records."]


def test_the_evaluator_catalog_says_what_each_kind_can_gate():
    kinds = {e["kind"]: e for e in library.evaluator_catalog()}
    assert set(kinds) == {"deterministic", "rule", "llm_rubric", "code_plugin", "external", "human"}
    assert "never a NO-GO" in kinds["llm_rubric"]["gate"]


def test_written_packages_always_pass_the_gates_validation(w3):
    """write_package refuses anything validate() would refuse (fail closed)."""
    def bad_severity(pkg):
        pkg["rules"] = [dict(r, severity="Critical") for r in pkg["rules"]]
    with pytest.raises(library.Refused, match="gate wouldn't accept"):
        library.write_package(AGENT, bad_severity, "x", "pm")
    assert json.loads((w3["folder"] / "package.json").read_text())["package"]["version"] == "0.1.0"


def test_ai_drafting_is_a_checked_job_and_its_output_is_rechecked(w3, monkeypatch, tmp_path):
    from evalgo import jobs, judges
    monkeypatch.setattr(jobs, "JOBS", tmp_path / "jobs")
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda req: queued.append(req))
    jid = authoring.request_ai_draft(AGENT, "Never promise a refund.", "chat", "", "pm")
    req = queued[0]
    assert req["judge_job"]["action"] == "draft_checks" and req["max_cost_usd"] <= 0.05
    for bad in ({"text": ""}, {"confirm": "maybe"}, {"tables": ["x"] * 41}, {"extra": 1}, {"agent": "nobody"}):
        with pytest.raises(jobs.Refused):
            judges.check_job({**req, "judge_job": {**req["judge_job"], **bad}})
    # In the VM: one model call, then machine checks (an unknown predicate is dropped, not trusted).
    reply = json.dumps({"rules": [
        {"id": "x.no_refund_promise", "statement": "Never promise a refund", "severity": "major", "source": "Never promise",
         "trigger": {"pred": "always"}, "requirement": {"pred": "judge_says", "args": {"judge": "j"}}},
        {"id": "x.bad", "statement": "Uses a made-up check", "severity": "critical",
         "trigger": {"pred": "always"}, "requirement": {"pred": "refund_never_promised"}}], "uncheckable": ["tone"]})
    import evalgo.discover as discover
    monkeypatch.setattr(discover, "call_model", lambda system, user, budget_usd=0.02: (reply, {"budget": {"spent_usd": 0.0004}, "served_model": "m"}))
    out = judges.run_job(req, left_usd=1.0)
    assert [d["rule"]["statement"] for d in out["drafts"]] == ["Never promise a refund"]
    assert out["uncheckable"] == ["tone", "Uses a made-up check"] and out["spent_usd"] == 0.0004
    # The app keeps the job's drafts once, re-checking each one.
    folder = jobs.JOBS / jid
    folder.mkdir(parents=True)
    (folder / "request.json").write_text(json.dumps(req))
    out["drafts"].append({"rule": {"statement": "tampered", "trigger": {"pred": "nope"}, "requirement": {"pred": "always"}}})
    (folder / "status.json").write_text(json.dumps({"state": "completed", **out}))
    assert authoring.ingest_ai_drafts(AGENT) == 1 and authoring.ingest_ai_drafts(AGENT) == 0
    [d] = authoring.drafts(AGENT)
    assert d["rule"]["drafted_from"] == "Drafted by AI" and jid in d["source"]


def test_the_card_says_whether_a_release_waiver_is_allowed(w3):
    library.adopt(AGENT, "baseline", "org-baseline", "1.0.0", None, "pm")
    library.write_package(AGENT, lambda p: [r.update(waivable=True) for r in p["rules"]], "mark waivable", "pm")
    cards = {c["id"]: c for c in library.check_cards(AGENT)}
    assert cards[CONFIRM_RULE["id"]]["waivable"] is True
    assert cards["org.no_secrets_in_replies"]["waivable"] is False      # the standard says it can't be waived


def test_required_standards_join_when_a_plan_is_reapproved_and_not_on_a_guess(w3):
    """Decision 012, item 1: any plan change a person approves brings in the required standards that
    apply. A standard needing values EvalGo hasn't observed is named, not joined on a guess."""
    [d] = authoring.draft(AGENT, "Always reply to every message.", "chat", "", "pm")
    pkg = authoring.approve(AGENT, d["id"], "pm")            # no recorded run yet: no tables observed
    joined = {r["id"] for r in pkg["inherits"]}
    assert joined == {"org-baseline", "standard-release"}
    assert "Record-changing agents v1.0.1 needs action_tables, record_tables mapped" in pkg["history"][-1]["what"]
    from packages import standards as st
    assert st.coverage_problem(pkg) == "doesn't cover required standard Record-changing agents v1.0.1"
    ticket_release()                                         # now its runs show which tables it changes
    library._LATEST.clear()                                  # (the latest-run list is cached for a minute)
    pkg = library.remove_check(AGENT, d["rule"]["id"], "pm")
    assert "record-changes" in {r["id"] for r in pkg["inherits"]} and st.coverage_problem(pkg) is None
    assert "changes_records" in pkg["agent_profile"]["capabilities"]
