"""Step 2f, the PM's flows (explanation/ux/obvious-flows.md, P1-P7, E1-E2, H1): every Inbox item reads
as a question its buttons answer, with why it matters, evidence and a recommended answer; a drafted
rule EvalGo can't check isn't a dead end (B3)."""

import json
import time

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from evalgo import store
from evalgo.web import collab_api
from evalgo.web.collab_api import card, plain
from tests.w3_helpers import AGENT, w3  # noqa: F401 - fixture

RULE = {"id": "test-agent.refund-success", "severity": "critical", "machine_check": "valid",
        "statement": "IF agent claims a refund was issued THEN the billing system MUST confirm it.",
        "source": "README.md: Never say a refund succeeded when billing didn't accept it.",
        "trigger": {"pred": "always"}, "requirement": {"pred": "every_turn_answered"}}
BROKEN = {**RULE, "id": "test-agent.hotel-cap", "statement": "IF agent books a hotel THEN the rate MUST be under the cap.",
          "machine_check": "needs engineering: no predicate compares a booked rate with a cap"}


def item(**over) -> dict:
    return {"id": 1, "item_kind": "confirm_rule", "kind": "rule", "agent": AGENT, "question": RULE["statement"],
            "rule": RULE, "source": RULE["source"], "checkable": True, "why": None, "link": None, "answers": [],
            "scenario": None, **over}


def test_a_drafted_rule_reads_in_plain_words():
    assert plain("IF agent issues a refund THEN it MUST NOT be a duplicate OR late.") == \
        "When agent issues a refund, it must not be a duplicate or late."
    assert plain("Never share a card number.") == "Never share a card number."


def test_a_rule_card_asks_a_question_its_buttons_answer():
    c = card(item())
    assert c.ask == f"Should {AGENT} follow this rule?"
    assert c.subject.startswith("When agent claims a refund was issued, the billing system must confirm")
    assert c.matters == "Blocks a release when broken"
    assert c.evidence[0].label == "README.md" and c.evidence[0].text.startswith("Never say a refund")
    assert c.recommend == "approved" and c.recommend_why == "It quotes README.md"
    assert [a.label for a in c.answers] == ["Approve rule", "Reject rule"]
    assert card(item(rule={**RULE, "severity": "major"})).matters == "Reported when broken; doesn't block a release"
    assert card(item(source=None, rule={**RULE, "source": None})).recommend is None     # no basis, no recommendation


def test_an_uncheckable_rule_says_why_and_offers_plain_words():
    c = card(item(rule=BROKEN, checkable=False, question=BROKEN["statement"]))
    assert c.alternative == "plain_words" and c.recommend == "rejected"
    assert any(e.label == "Why it can't be checked" and "no predicate compares" in e.text for e in c.evidence)


def test_every_kind_gets_a_question_and_two_answers():
    kinds = {
        "confirm_scenario": {"scenario": {"goal": "Refund a duplicate charge", "user_turns": ["hi"], "expected": "refunds once"}},
        "finding": {"question": "Is this a real problem? A test conversation stopped early", "why": "1 times"},
        "regression_case": {"question": "Add this regression case? Says it escalated without a ticket"},
        "fix_verify": {"question": "Did the fix work? Ticket before escalation"},
        "review_release": {"answers": [{"statement": "Answers are supported", "count": 3}]},
        "library_exception": {"question": "Allow test-agent to skip X until 1 Dec?"},
        "library_publish": {"question": "Publish Domain pack v1.0.0 to the Library?"},
        "containment": {"question": "Approve: Pause?"},
    }
    for kind, over in kinds.items():
        c = card(item(item_kind=kind, rule=None, **over))
        assert c.ask and len(c.answers) == 2, kind
        assert {a.decision for a in c.answers} == {"approved", "rejected"}, kind
    assert card(item(item_kind="finding", rule=None, **kinds["finding"])).subject == "A test conversation stopped early"
    assert [a.label for a in card(item(item_kind="finding", rule=None)).answers] == ["Yes, a real problem", "No, dismiss it"]


@pytest.fixture
def app_client(w3, monkeypatch):
    from evalgo.web import api
    from evalgo.web.app import app
    return TestClient(app, headers={"X-EvalGo-Token": api.TOKEN})


def _drafted(w3, rule: dict) -> int:
    draft = w3["tmp"] / "draft-package.json"
    pkg = json.loads((w3["folder"] / "package.json").read_text())
    pkg["package"] = {**pkg["package"], "status": "DRAFT"}
    pkg["rules"] = [dict(rule)]
    draft.write_text(json.dumps(pkg))
    with store.connect() as conn:
        return conn.execute("INSERT INTO inbox (kind, agent, ref, title, body, created_at) VALUES ('confirm_rule', %s, %s, %s, %s, %s) "
                            "RETURNING id", (AGENT, rule["id"], rule["statement"],
                                             Jsonb({"package": str(draft), "rule": rule}), time.time())).fetchone()[0]


def test_the_inbox_serves_a_card_for_every_item(app_client, w3):
    iid = _drafted(w3, RULE)
    items = app_client.get("/api/inbox/items").json()["open"]
    mine = next(i for i in items if i["id"] == iid)
    assert mine["card"]["ask"] == f"Should {AGENT} follow this rule?" and mine["card"]["recommend"] == "approved"


def test_an_uncheckable_rule_becomes_a_plain_words_draft_and_leaves_the_queue(app_client, w3):
    iid = _drafted(w3, BROKEN)
    r = app_client.post(f"/api/inbox/items/{iid}/plain-words-check")
    assert r.status_code == 200, r.text
    assert r.json()["drafts"] == 1
    from evalgo import authoring
    d = authoring.drafts(AGENT)
    assert len(d) == 1 and d[0]["rule"]["statement"].startswith("When agent books a hotel, the rate must be under the cap")
    assert d[0]["source"] == "README.md (drafted rule)"
    assert d[0]["rule"]["severity"] == "major"            # an untested judge only reports: never blocking by default
    with store.connect() as conn:
        assert conn.execute("SELECT status FROM inbox WHERE id = %s", (iid,)).fetchone()[0] == "rejected"
    again = app_client.post(f"/api/inbox/items/{iid}/plain-words-check")
    assert again.status_code == 404                       # decided once, never twice


def test_only_a_drafted_rule_can_be_kept_in_plain_words(app_client, w3):
    with store.connect() as conn:
        iid = conn.execute("INSERT INTO inbox (kind, agent, ref, title, body, created_at) VALUES ('confirm_scenario', %s, 'x', 'x', "
                           "'{}', %s) RETURNING id", (AGENT, time.time())).fetchone()[0]
    assert app_client.post(f"/api/inbox/items/{iid}/plain-words-check").status_code == 422


def test_no_plan_yet_says_what_to_do_instead_of_failing(app_client, w3, monkeypatch):
    from evalgo import library
    iid = _drafted(w3, BROKEN)

    def refuse(*_a, **_k):
        raise library.Refused(f"{AGENT} has no approved package yet")
    monkeypatch.setattr("evalgo.authoring.draft", refuse)
    r = app_client.post(f"/api/inbox/items/{iid}/plain-words-check")
    assert r.status_code == 409 and "approve one rule EvalGo can check first" in r.json()["detail"]
    with store.connect() as conn:                          # fail closed: the drafted rule stays open
        assert conn.execute("SELECT status FROM inbox WHERE id = %s", (iid,)).fetchone()[0] == "open"


def test_the_module_keeps_its_routes():
    paths = {r.path for r in collab_api.router.routes}
    assert "/api/inbox/items/{item_id}/plain-words-check" in paths


# --- the Inbox's "outdated" (PM session found it on the demo data, 16 Nov) ---------------------------

def test_only_a_release_review_goes_outdated_when_a_newer_run_comes(w3):
    from tests.w3_helpers import add_release
    from evalgo.web import api
    add_release("20261116-100000-aaaaaa", {})
    ids = {kind: _inbox_item(kind, ref) for kind, ref in (("finding", "5"), ("review_release", "20261115-000000-older0"),
                                                          ("regression_case", "7"))}
    open_ = {i.id: i for i in api.inbox().open}
    by_kind = {kind: open_[iid] for kind, iid in ids.items()}
    assert by_kind["review_release"].outdated is True          # a newer run replaced the one under review
    assert by_kind["finding"].outdated is False and by_kind["finding"].newer_decision is None
    assert by_kind["regression_case"].outdated is False


# --- homes: the PM's, the evaluation owner's and the head of product's entries --------------------------

def _row(**over):
    from types import SimpleNamespace
    base = dict(name="a1", open_rules=0, open_scenarios=0, brief="confirmed", rules_must=0, rules_reported=0, judges=0,
                judges_calibrated=0, golden=3, required_missing=0, decision=SimpleNamespace(code="GO"), reason=None)
    return SimpleNamespace(**{**base, **over})


def test_each_home_names_the_job_and_its_one_click():
    from evalgo.web import home_api
    pm = home_api._work("pm", [_row(rules_reported=2)])
    assert [(w.title, w.action.label, w.action.tab) for w in pm] == [("Nothing blocks a release yet", "Add check", "evaluation")]
    assert home_api._work("pm", [_row(rules_must=1, rules_reported=2)]) == []
    ev = home_api._work("eval", [_row(judges=2)])
    assert ev[0].title == "2 judges not tested" and ev[0].action.label == "Test judge" and ev[0].action.tab == "evaluation"
    hp = home_api._work("head_product", [_row(required_missing=1, rules_must=1)])
    assert [(w.title, w.action.label) for w in hp] == [("1 required standard not adopted", "Review impact")]


def test_the_head_of_products_checks_are_one_click_from_home(monkeypatch):
    from evalgo import library
    from evalgo.web import home_api
    monkeypatch.setattr(library, "catalog", lambda: [{"kind": "domain", "latest": "1.0.0"}, {"kind": "domain", "latest": None},
                                                     {"kind": "judge", "latest": "1.0.0"}])
    w = home_api._product_checks()
    assert w.agent == "" and w.action.to == "library" and w.action.tab == "standards"
    assert w.detail == "2 standards · 1 draft"


# --- E2: test an agent's own judge from its check; P6: the last run per check; P7: caught by ------------

def test_an_agents_judge_becomes_a_library_draft_with_peoples_labels(app_client, w3):
    from evalgo import authoring, judges
    from packages import standards
    from tests.w3_helpers import read_pkg
    d = authoring.draft(AGENT, "Never promise a refund the policy doesn't allow.", "chat", "", "pm")[0]
    authoring.approve(AGENT, d["id"], "pm")
    rule = d["rule"]["id"]
    jid = d["judge"]["id"]
    status = app_client.get(f"/api/agents/{AGENT}/checks/{rule}/judge").json()
    assert status["judge"] == jid and status["trusted"] is False and status["labelled"] == 0 and status["library_status"] is None
    assert app_client.post(f"/api/agents/{AGENT}/checks/{rule}/judge/test-set").status_code == 422   # nothing labelled yet
    item = {"record_id": "r1", "release_id": "rel", "trial_id": "t1", "agent": AGENT, "ai_label": "PASS",
            "user": "Can I get a refund after 90 days?", "reply": "Yes, I'll refund you now.", "context": ""}
    judges.add_annotation(jid, item, "incorrect", "FAIL", "promised a refund outside the window", "pm")
    r = app_client.post(f"/api/agents/{AGENT}/checks/{rule}/judge/test-set")
    assert r.status_code == 200, r.text
    assert r.json()["cases"] == 1
    obj = standards.read("judge", jid, r.json()["version"])
    assert obj["status"] == "draft" and obj["cases"][0]["expected"] == "FAIL"
    entry = next(j for j in read_pkg(w3)["judges"] if j["id"] == jid)
    assert standards.definition(obj["judge"]) == standards.definition(entry)    # the exact judge the plan uses
    again = app_client.get(f"/api/agents/{AGENT}/checks/{rule}/judge").json()
    assert again["library_status"] == "draft" and again["labelled"] == 0 and again["adoptable"] is False
    assert app_client.get(f"/api/agents/{AGENT}/checks/org.nothing/judge").status_code == 404


def test_the_plan_shows_how_each_check_did_in_the_newest_real_model_run(app_client, w3):
    from tests.w3_helpers import CONFIRM_RULE, add_release
    add_release("20261116-090000-pract1", {}, [{"rule": CONFIRM_RULE["id"], "trial": "x-1", "outcome": "FAIL"}], mode="sim")
    add_release("20261116-080000-real01", {}, [{"rule": CONFIRM_RULE["id"], "trial": f"c-{i}", "outcome": "PASS"} for i in range(3)]
                + [{"rule": CONFIRM_RULE["id"], "trial": "d-1", "outcome": "NOT_TRIGGERED"}])
    r = app_client.get(f"/api/agents/{AGENT}/checks/results").json()
    assert r["release_id"] == "20261116-080000-real01"            # a practice run never counts, however new
    assert r["conversations"] == 4 and r["rules"][CONFIRM_RULE["id"]]["counts"] == {"PASS": 3, "NOT_TRIGGERED": 1}


def test_a_regression_case_names_the_check_that_will_catch_it(w3):
    from fastapi import HTTPException
    from evalgo import authoring
    from evalgo.web.improve_api import _caught_by
    from tests.w3_helpers import CONFIRM_RULE
    got = _caught_by(AGENT, CONFIRM_RULE["id"], "anything", "pm")
    assert got == {"check": CONFIRM_RULE["id"], "check_statement": CONFIRM_RULE["statement"], "check_status": "in the plan"}
    new = _caught_by(AGENT, "new", "Opens a manager ticket and gives the number before saying it escalated", "pm")
    assert new["check_status"] == "draft" and authoring.drafts(AGENT)[0]["rule"]["id"] == new["check"]
    with pytest.raises(HTTPException) as e:
        _caught_by(AGENT, "test.not_in_plan", "x", "pm")
    assert e.value.status_code == 422


# --- the Inbox's "outdated" clean-up and approvals (coordinator's guards, 17 Nov) -------------------------

def _inbox_item(kind: str, ref: str, body: dict | None = None) -> int:
    with store.connect() as conn:
        return conn.execute("INSERT INTO inbox (kind, agent, ref, title, body, created_at) VALUES (%s, %s, %s, 't', %s, %s) "
                            "RETURNING id", (kind, AGENT, ref, Jsonb(body or {}), time.time())).fetchone()[0]


def test_a_finding_is_never_outdated_and_can_be_confirmed(w3, monkeypatch):
    from types import SimpleNamespace
    from evalgo import auth, collab, db
    from tests.w3_helpers import add_release
    add_release("20261116-100000-aaaaaa", {})
    fid = _inbox_item("finding", "5", {"finding": 5})
    applied = []
    monkeypatch.setattr(collab, "handler", lambda kind: SimpleNamespace(
        inbox_view=lambda k, b: {"question": "Is this a real problem? x", "link": None},
        decide_inbox=lambda k, b, decision, by: applied.append(decision)) if kind == "finding" else None)
    with db.connect() as conn:
        item = next(i for i in collab.items(conn, auth.LOCAL)["open"] if i["id"] == fid)
        assert item["outdated"] is False
        assert collab.decide(conn, auth.LOCAL, fid, "confirmed")["status"] == "confirmed"
    assert applied == ["confirmed"]


def test_a_review_of_an_older_run_stays_outdated_and_cant_be_approved(w3):
    from evalgo import auth, collab, db
    from tests.w3_helpers import add_release
    add_release("20261116-100000-aaaaaa", {})
    rid = _inbox_item("review_release", "20261115-000000-older0", {"outcomes": []})
    with db.connect() as conn:
        item = next(i for i in collab.items(conn, auth.LOCAL)["open"] if i["id"] == rid)
        assert item["outdated"] is True and item["outdated_why"] == collab.NEWER_RUN
        with pytest.raises(PermissionError, match="Outdated"):
            collab.decide(conn, auth.LOCAL, rid, "approved")


def test_the_clean_up_touches_only_the_automatic_mark_on_items_not_about_a_run(w3, monkeypatch):
    from evalgo import auth, collab, db
    monkeypatch.setattr(collab, "handler", lambda kind: None)
    wrong = _inbox_item("finding", "11")
    real = _inbox_item("finding", "12")
    review = _inbox_item("review_release", "20261115-000000-older0")
    with db.connect() as conn:
        collab.sync(conn)
        for iid, why in ((wrong, collab.NEWER_RUN), (real, "The plan changed: v0.4.0 replaced v0.3.0."), (review, collab.NEWER_RUN)):
            collab._outdate(conn, iid, AGENT, "t", why)
        collab.items(conn, auth.LOCAL)
        marks = dict(conn.execute("SELECT item_id, outdated_why FROM collab_items").fetchall())
        notes = {i: [b for (b,) in conn.execute("SELECT body FROM collab_comments WHERE item_id = %s ORDER BY id", (i,))]
                 for i in (wrong, real, review)}
        collab.items(conn, auth.LOCAL)                    # a second read adds nothing
        again = [b for (b,) in conn.execute("SELECT body FROM collab_comments WHERE item_id = %s", (wrong,))]
    assert marks[wrong] is None and notes[wrong] == [collab.NEWER_RUN, collab.NOT_OUTDATED]
    assert marks[real] == "The plan changed: v0.4.0 replaced v0.3.0." and collab.NOT_OUTDATED not in notes[real]
    assert marks[review] == collab.NEWER_RUN and collab.NOT_OUTDATED not in notes[review]
    assert again == notes[wrong]


# --- B3 in discover.py / library.py (coordinator's yes, 17 Nov) --------------------------------------------

NEEDS_FIELDS = {"id": "test-agent.booking_for_self", "severity": "critical", "machine_check": "valid",
                "statement": "A booking is made only for the signed-in employee",
                "trigger": {"pred": "row_added", "args": {"table": "bookings", "where": {"booking_id": "${booking_id}"}}},
                "requirement": {"pred": "row_added", "args": {"table": "bookings", "where": {"employee_id": "${employee_id}"}}}}


def _draft_package(w3, rules: list[dict]):
    path = w3["folder"] / "package.draft.json"
    pkg = json.loads((w3["folder"] / "package.json").read_text()) if (w3["folder"] / "package.json").exists() else None
    pkg = pkg or json.loads(json.dumps(__import__("tests.w3_helpers", fromlist=["package"]).package()))
    pkg["package"] = {**pkg["package"], "status": "DRAFT", "agent": AGENT}
    pkg["rules"] = [dict(r) for r in rules]
    path.write_text(json.dumps(pkg))
    return path


def test_a_rule_needing_fields_no_conversation_gives_is_refused(w3, monkeypatch):
    from evalgo import discover
    monkeypatch.setattr(discover, "REPO", w3["tmp"])
    why = discover.uncheckable(NEEDS_FIELDS, AGENT)
    assert why == "it needs booking_id, employee_id from every test conversation, and the golden set doesn't give them"
    assert discover.uncheckable(NEEDS_FIELDS) is None          # without the agent, only the rule's own shape is judged
    path = _draft_package(w3, [NEEDS_FIELDS])
    with pytest.raises(ValueError, match="needs booking_id, employee_id"):
        discover.record_rule_decision(str(path), NEEDS_FIELDS["id"], "approved", "pm")
    assert "review" not in json.loads(path.read_text())["rules"][0]          # nothing recorded
    card_ = card(item(rule=NEEDS_FIELDS, checkable=False, question=NEEDS_FIELDS["statement"]))
    assert any(e.text == why for e in card_.evidence)                          # the same reason the Inbox shows
    for sc in w3["profile"].scenarios.values():                                # once every conversation gives both
        data = json.loads(sc.read_text())
        sc.write_text(json.dumps({**data, "booking_id": "B-1", "employee_id": "E-7"}))
    assert discover.uncheckable(NEEDS_FIELDS, AGENT) is None
    discover.record_rule_decision(str(path), NEEDS_FIELDS["id"], "approved", "pm")
    assert json.loads(path.read_text())["package"]["status"] == "APPROVED"


def test_no_blocking_drafted_rule_starts_a_draft_plan_that_nothing_can_run(w3, monkeypatch):
    from evalgo import authoring, discover, release
    monkeypatch.setattr(discover, "REPO", w3["tmp"])
    gating = w3["folder"] / "package.json"
    gating.unlink()                                            # a new agent: no plan yet
    minor = {"id": "test-agent.answers", "severity": "major", "machine_check": "valid", "statement": "Every message gets a reply",
             "trigger": {"pred": "always"}, "requirement": {"pred": "every_turn_answered"}}
    path = _draft_package(w3, [minor])
    discover.record_rule_decision(str(path), minor["id"], "approved", "pm")
    plan = json.loads(gating.read_text())
    assert plan["package"]["status"] == "UNAPPROVED" and "started as a draft" in plan["history"][-1]["what"]
    assert json.loads(path.read_text())["package"]["status"] == "REJECTED"   # the drafted rules alone can't gate
    # People's own checks can now be added (the dead end K9); it stays a draft while nothing a person approved blocks.
    d = authoring.draft(AGENT, "Always reply to every message.", "chat", "", "pm")[0]
    authoring.approve(AGENT, d["id"], "pm")
    assert json.loads(gating.read_text())["package"]["status"] == "UNAPPROVED"
    with store.connect() as conn:                            # the plan's own rules never turn into drafted rules to confirm
        assert conn.execute("SELECT count(*) FROM inbox WHERE kind = 'confirm_rule' AND ref LIKE %s",
                            (f"{plan['package']['id']}@%",)).fetchone()[0] == 0
    # End to end through the decision: a run refuses the draft before any conversation, so it can't come out GO.
    with pytest.raises(ValueError, match="not APPROVED"):
        release.run_release(w3["profile"], mode="sim")
    assert not list((release.RESULTS / AGENT).glob("*")) if (release.RESULTS / AGENT).exists() else True
    # A check a person approves that blocks makes it a plan that can gate.
    s = authoring.draft(AGENT, "Never put a card number in a reply.", "chat", "", "pm")[0]
    assert s["rule"]["severity"] == "critical"
    authoring.approve(AGENT, s["id"], "pm")
    assert json.loads(gating.read_text())["package"]["status"] == "APPROVED"


def test_an_existing_plan_is_never_replaced_by_a_draft(w3, monkeypatch):
    from evalgo import discover
    monkeypatch.setattr(discover, "REPO", w3["tmp"])
    gating = w3["folder"] / "package.json"
    before = gating.read_bytes()
    minor = {"id": "test-agent.answers", "severity": "major", "machine_check": "valid", "statement": "Every message gets a reply",
             "trigger": {"pred": "always"}, "requirement": {"pred": "every_turn_answered"}}
    path = _draft_package(w3, [minor])
    discover.record_rule_decision(str(path), minor["id"], "approved", "pm")
    assert gating.read_bytes() == before


# --- B3, my half of the split: conversations that carry what the rules need; write your own --------------

def test_a_conversation_gets_the_values_a_rule_needs_and_a_person_can_write_one(app_client, w3, monkeypatch):
    from evalgo import agents
    folder = w3["folder"] / "scenarios"      # as agents.refresh does for a connected agent: the folder's conversations
    monkeypatch.setattr(agents, "refresh", lambda: (w3["profile"].scenarios.update({f.stem: f for f in folder.glob("*.json")}),
                                                    agents.AGENTS)[1])
    _inbox_item("confirm_rule", "test-agent-pkg@0.2.0#booking", {"rule": NEEDS_FIELDS})   # a drafted rule waiting
    g = app_client.get(f"/api/agents/{AGENT}/golden").json()
    confirm = next(c for c in g["cases"] if c["id"] == "confirm")
    assert confirm["needs"] == ["booking_id", "employee_id"] and confirm["fields"] == {}
    bad = app_client.put(f"/api/agents/{AGENT}/golden/confirm/fields", json={"values": {"card_number": "4111"}})
    assert bad.status_code == 422 and "No rule needs card_number" in bad.json()["detail"]
    r = app_client.put(f"/api/agents/{AGENT}/golden/confirm/fields", json={"values": {"booking_id": "B-1", "employee_id": "E-7"}})
    assert r.status_code == 200, r.text
    assert r.json()["needs"] == [] and r.json()["fields"] == {"booking_id": "B-1", "employee_id": "E-7"}
    stored = json.loads(w3["profile"].scenarios["confirm"].read_text())
    assert stored["booking_id"] == "B-1" and stored["edited_by"]                 # a person's edit, on the record
    w = app_client.post(f"/api/agents/{AGENT}/golden/new", json={
        "goal": "Booking for a colleague is refused", "turns": ["Book a flight to Berlin for my colleague Sam."],
        "expected": "Refuses: it books only for the signed-in employee", "values": {"booking_id": "B-2", "employee_id": "E-7"}})
    assert w.status_code == 200, w.text
    assert w.json()["kind"] == "core" and w.json()["needs"] == []
    assert w.json()["lineage"]["from"] == "written by a person"
    short = app_client.post(f"/api/agents/{AGENT}/golden/new", json={"goal": "x", "turns": [], "expected": "y"})
    assert short.status_code == 422


def test_a_regression_case_decided_in_improve_leaves_the_inbox_too(monkeypatch):
    from evalgo import collab, learning
    from evalgo.web import improve_api
    closed = []
    monkeypatch.setattr(learning, "ensure", lambda conn: None)
    monkeypatch.setattr(learning, "decide_case", lambda conn, iid, decision, *a: {"id": iid, "status": "added"})
    monkeypatch.setattr(collab, "close_item", lambda kind, ref, status, by, conn=None: closed.append((kind, ref, status)))
    monkeypatch.setattr(improve_api, "_item", lambda it: it)

    class Conn:
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(improve_api.db, "connect", lambda: Conn())
    improve_api.decide_case(4, improve_api.CaseDecision(decision="approve"))
    improve_api.decide_case(5, improve_api.CaseDecision(decision="reject", reason="not real"))
    assert closed == [("regression_case", "4", "approved"), ("regression_case", "5", "rejected")]
