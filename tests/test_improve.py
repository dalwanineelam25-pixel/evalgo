"""Learning and feedback (L1–L8) and the production and Improve APIs."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from evalgo import findings, learning
from evalgo.production import db, exporter, intake, judging, policy, scoring
from evalgo.web import api
from evalgo.web.app import app
from tests.production_helpers import TICKET_RULE, new_key, pg, send, ticket_conversation, tiny_support  # noqa: F401

TOKEN = {"X-EvalGo-Token": api.TOKEN}
CHECK = "tiny-support.ticket_creation_requires_confirmation@production"


@pytest.fixture
def scored(pg, tiny_support, monkeypatch):
    """Two bad and one good production conversation on version v1, scored."""
    monkeypatch.setattr(scoring, "rules_for", lambda agent: [TICKET_RULE])
    monkeypatch.setattr(judging, "submit", lambda *a: (None, "no worker in tests"))
    key = new_key()
    send(key, "ok-1", ticket_conversation(confirm=True))
    send(key, "bad-1", ticket_conversation(confirm=False))
    send(key, "bad-2", ticket_conversation(confirm=False))
    scoring.tick(now=time.time() + 60)
    with db.connect() as conn:
        learning.ensure(conn)
        return next(f for f in findings.listing(conn, "tiny-support") if f["check_id"] == CHECK)


def test_one_finding_per_problem_with_its_examples_and_an_event_history(scored):
    assert scored["count"] == 2 and [e["conversation"] for e in scored["examples"]] == ["bad-1", "bad-2"]
    with db.connect() as conn:
        assert [e["action"] for e in findings.events(conn, scored["id"])] == ["created"]
        assert scored["notified"] and scored["notified"][0]["event"] == "finding.created"
        f = findings.act(conn, scored["id"], "acknowledge", "pat")
        assert f["status"] == "investigating"
        with pytest.raises(findings.Refused, match="Say why"):
            findings.act(conn, scored["id"], "dismiss", "pat", "")
        findings.act(conn, scored["id"], "resolve", "pat", "fixed")
        # The same problem again after it was resolved: reopened, never a second finding.
        f = findings.observe(conn, "tiny-support", "production", {"id": CHECK, "kind": "code", "title": "t",
                             "severity": "critical", "blocking": True}, "FAIL", "no user confirmation before create_ticket",
                             {"ref": "bad-3", "conversation": "bad-3"}, "v2")
        assert f["id"] == scored["id"] and f["status"] == "new" and f["versions"] == ["v1", "v2"]
        assert [e["action"] for e in findings.events(conn, f["id"])][-1] == "reopened"


def test_marking_a_verdict_wrong_keeps_the_old_one_and_versions_the_mark(scored):
    with db.connect() as conn:
        with pytest.raises(learning.Refused, match="Say why"):
            learning.mark_verdict(conn, "tiny-support", "production", "bad-1", CHECK, "false_positive", "", "pat")
        a = learning.mark_verdict(conn, "tiny-support", "production", "bad-1", CHECK, "false_positive", "the user said yes by email", "pat")
        b = learning.mark_verdict(conn, "tiny-support", "production", "bad-1", CHECK, "correct", "", "sam")
        assert b["supersedes"] == a["id"]
        m = learning.marks(conn, "tiny-support", "production", "bad-1")
        assert [(x["label"], x["current"]) for x in m] == [("correct", True), ("false_positive", False)]
        out = conn.execute("SELECT outcome FROM prod_results WHERE conversation = 'bad-1' AND check_id = %s", (CHECK,)).fetchone()
        assert out[0] == "FAIL"                                  # the verdict itself is never rewritten
        assert [e["kind"] for e in learning.history(conn, "tiny-support")] == ["verdict_marked", "verdict_marked"]


def test_a_regression_case_is_drafted_from_production_and_added_only_after_approval(scored, monkeypatch):
    added = []

    class Golden:
        Refused = ValueError

        @staticmethod
        def add_case(agent, scenario, kind, lineage, by):
            added.append((agent, kind, lineage, by, scenario["user_turns"]))
            return "prod-case-1"

        @staticmethod
        def is_holdout(agent, sid):
            return False
    import evalgo
    monkeypatch.setattr(evalgo, "golden", Golden, raising=False)
    monkeypatch.setitem(__import__("sys").modules, "evalgo.golden", Golden)
    with db.connect() as conn:
        it = learning.propose_case(conn, scored["id"], "pat")
        assert it["status"] == "proposed" and it["body"]["user_turns"] == ["I need help with my account.", "My login fails."]
        assert learning.propose_case(conn, scored["id"], "pat")["id"] == it["id"]       # one open proposal
        assert not added
        done = learning.decide_case(conn, it["id"], "approve", "domain owner")
        assert done["status"] == "added" and done["outcome_data"] == {"golden_id": "prod-case-1"}
        assert added[0][1] == "regression" and added[0][2]["from"] == "production" and added[0][2]["finding"] == scored["id"]


def test_a_rejected_suggestion_stays_rejected_until_a_new_version_shows_it(scored):
    with db.connect() as conn:
        it = learning.propose_case(conn, scored["id"], "pat")
        with pytest.raises(learning.Refused, match="Say why"):
            learning.decide_case(conn, it["id"], "reject", "domain owner")
        learning.decide_case(conn, it["id"], "reject", "domain owner", "expected behaviour for this channel")
        with pytest.raises(learning.Refused, match="stays rejected"):
            learning.propose_case(conn, scored["id"], "pat")
        findings.observe(conn, "tiny-support", "production", {"id": CHECK, "kind": "code", "title": "t",
                         "severity": "critical", "blocking": True}, "FAIL", "no user confirmation before create_ticket",
                         {"ref": "bad-9", "conversation": "bad-2"}, "v2")
        assert learning.propose_case(conn, scored["id"], "pat")["status"] == "proposed"    # new evidence: v2


def test_a_fix_brief_holds_constraints_and_never_a_holdout_conversation(scored, monkeypatch):
    with db.connect() as conn:
        findings.act(conn, scored["id"], "hypothesis", "pat", "the prompt doesn't require a yes before create_ticket")
        it = learning.propose_fix(conn, scored["id"], "pat")
        text = it["body"]["text"]
        assert "release-policy thresholds" in text and "never writes to this repository" in text
        assert "a hypothesis, not a confirmed cause" in text and "My login fails." in text
        assert findings.get(conn, scored["id"])["status"] == "fix_proposed"
        # A release finding whose failing conversation is in the holdout keeps it out of the brief.
        f = findings.observe(conn, "tiny-support", "release", {"id": "r1", "kind": "release", "title": "rule",
                             "severity": "critical", "blocking": True}, "FAIL", "fail in a release run",
                             {"ref": "rel/H1-1", "release": "rel", "scenario": "H1"}, "v1")
        monkeypatch.setattr(learning, "_holdout", lambda agent, sc: sc == "H1")
        assert learning.propose_fix(conn, f["id"], "pat")["body"]["examples"] == []
        with pytest.raises(learning.Refused, match="pull request"):
            learning.link_pr(conn, it["id"], "please merge", "pat")
        linked = learning.link_pr(conn, it["id"], "https://github.com/acme/tiny-support/pull/7", "pat", "v2")
        assert linked["status"] == "pr_linked" and linked["outcome_data"]["fix_version"] == "v2"


def test_did_the_fix_work_needs_enough_traffic_on_the_fix_version(scored):
    key = new_key()
    with db.connect() as conn:
        it = learning.propose_fix(conn, scored["id"], "pat")
        learning.link_pr(conn, it["id"], "fix-branch@abc1234", "pat", "v2")
        assert learning.measure(conn, it["id"])["outcome"] == "Unmeasured"
    for i in range(learning.MIN_AFTER + 2):
        send(key, f"v2-{i}", ticket_conversation(confirm=True), version="v2")
    for i in range(20):
        send(key, f"v1-bad-{i}", ticket_conversation(confirm=False), version="v1")
    scoring.tick(now=time.time() + 60)
    with db.connect() as conn:
        out = learning.measure(conn, it["id"])
        assert out["outcome"] == "Improved", out["outcome_data"]
        assert out["outcome_data"]["after"]["k"] == 0 and out["outcome_data"]["before"]["k"] >= 20
        assert findings.get(conn, scored["id"])["status"] == "resolved"
        kinds = [e["kind"] for e in learning.history(conn, "tiny-support")]
        assert kinds[:4] == ["outcome", "outcome", "accepted", "suggested"]   # Unmeasured first, then Improved


def test_a_pattern_seen_in_two_agents_is_proposed_without_any_conversation(pg):
    with db.connect() as conn:
        learning.ensure(conn)
        for agent in ("a1", "a2"):
            findings.observe(conn, agent, "production", {"id": policy.FALSE_CLAIMS["id"], "kind": "judge", "title": "claims",
                             "severity": "major", "blocking": False}, "FAIL", "it claimed a ticket",
                             {"ref": f"{agent}-c1", "conversation": f"{agent}-c1"}, "v1")
        assert learning.detect_patterns(conn) == [policy.FALSE_CLAIMS["id"]]
        p = learning.patterns(conn)[0]
        assert p["agents"] == {"a1": 1, "a2": 1} and "c1" not in json.dumps(p)
        assert learning.decide_pattern(conn, p["id"], "approve", "platform lead")["status"] == "approved"
        with pytest.raises(learning.Refused):
            learning.decide_pattern(conn, p["id"], "reject", "platform lead", "x")


# --- the APIs ------------------------------------------------------------------------------

def test_the_otlp_endpoint_speaks_http(pg, monkeypatch):
    monkeypatch.setattr(scoring, "rules_for", lambda agent: [TICKET_RULE])
    c = TestClient(app)
    key = new_key()
    batch = exporter.gateway_batch(ticket_conversation(confirm=True), "h-1", "tiny-support", "v1", {})
    r = c.post("/otlp/v1/traces", content=json.dumps(batch), headers={"Content-Type": "application/json",
                                                                       "Authorization": f"Bearer {key}"})
    assert r.status_code == 200 and r.json() == {}
    assert c.post("/otlp/v1/traces", content=json.dumps(batch), headers={"Content-Type": "application/json"}).status_code == 401


def test_the_production_home_says_how_much_was_scored_and_labels_simulated_traffic(scored):
    c = TestClient(app)
    d = c.get("/api/agents/tiny-support/production").json()
    assert d["simulated"] and d["environments"] == ["simulated"]
    assert d["conversations"] == 3 and d["calls"] == 9 and d["share_judged"]["n"] == 3
    assert d["blocking_triggered"] == 2 and d["findings"]["blocking"] >= 1
    row = next(x for x in d["checks"] if x["id"] == CHECK)
    assert row["checked"] == 3 and row["triggered"] == 2 and row["blocking"]
    assert {j["id"] for j in d["judges"]} >= {policy.FALSE_CLAIMS["id"]}
    assert d["drift"]["enough"] is False and d["protection"]["guard"] == "Off"
    conv = c.get("/api/production/tiny-support/conversations/bad-1").json()
    assert conv["turns"][1]["user"] == "My login fails." and conv["turns"][1]["tools"] == ["create_ticket"]
    assert any(r["check_id"] == CHECK and r["outcome"] == "FAIL" for r in conv["results"])


def test_policy_changes_are_validated_and_versioned(scored):
    c = TestClient(app)
    p = c.get("/api/agents/tiny-support/production/policy").json()
    assert p["version"] == 1 and p["proposed"] and p["preview"]["conversations_per_day"] > 0
    bad = {**p["body"], "sampling": {**p["body"]["sampling"], "rate": 3}}
    assert c.put("/api/agents/tiny-support/production/policy", json={"body": bad}).status_code == 403   # no page token
    assert c.put("/api/agents/tiny-support/production/policy", json={"body": bad}, headers=TOKEN).status_code == 422
    good = {**p["body"], "sampling": {**p["body"]["sampling"], "rate": 0.05}}
    r = c.put("/api/agents/tiny-support/production/policy", json={"body": good, "note": "lower"}, headers=TOKEN).json()
    assert r["version"] == 2 and not r["proposed"] and [h["status"] for h in r["history"]] == ["active", "superseded"]


def test_findings_and_improve_through_the_api(scored):
    c = TestClient(app)
    q = c.get("/api/agents/tiny-support/improve").json()
    assert q["counts"]["open"] >= 1 and q["counts"]["blocking"] >= 1
    fid = scored["id"]
    r = c.post(f"/api/findings/{fid}/actions", json={"action": "dismiss", "note": "x", "dismissed_as": "false_positive"},
               headers=TOKEN).json()
    assert r["status"] == "dismissed" and r["events"][-1]["action"] == "dismissed"
    marks = c.get("/api/agents/tiny-support/verdicts").json()
    assert marks[0]["label"] == "false_positive"
    assert c.post(f"/api/findings/{fid}/actions", json={"action": "confirm"}, headers=TOKEN).status_code == 409
    assert c.post(f"/api/findings/{fid}/fix", headers=TOKEN).status_code == 200
    hist = c.get("/api/learning/history?agent=tiny-support").json()
    assert {h["kind"] for h in hist} >= {"verdict_marked", "suggested"}


def test_simulated_traffic_gets_a_fresh_write_only_key(scored, monkeypatch):
    from evalgo import jobs
    sent = []
    monkeypatch.setattr(jobs, "enqueue", lambda req, *a: sent.append(req))
    monkeypatch.setattr(jobs, "check", lambda req, reg: req)
    c = TestClient(app)
    r = c.post("/api/agents/tiny-support/production/traffic", json={"conversations": 5, "max_cost_usd": 0.01},
               headers=TOKEN)
    assert r.status_code == 200, r.text
    assert sent[0]["kind"] == "live" and sent[0]["trials"] == 5
    secret = (db.root() / "keys" / "tiny-support.key").read_text()
    with db.connect() as conn:
        assert intake.authenticate(conn, f"Bearer {secret}")["environment"] == "simulated"
    c.post("/api/agents/tiny-support/production/traffic", json={"conversations": 5}, headers=TOKEN)
    with db.connect() as conn:          # the previous deployment key is revoked
        with pytest.raises(intake.IntakeError):
            intake.authenticate(conn, f"Bearer {secret}")


def test_the_runtime_decision_api_fails_closed(pg):
    c = TestClient(app)
    body = {"agent_id": "tiny-support", "action": "create_ticket", "messages": [{"role": "user", "content": "yes"}]}
    assert c.post("/api/v1/runtime-decisions", json=body).status_code == 403
    d = c.post("/api/v1/runtime-decisions", json=body, headers=TOKEN).json()
    assert d["decision"] == "DENY" and d["reason_code"].startswith("policy_invalid")      # no policy at all


def test_a_release_failure_becomes_a_regression_case_but_never_from_the_holdout(scored, monkeypatch):
    with db.connect() as conn:
        conn.execute("INSERT INTO agents (name, title, created_at) VALUES ('tiny-support', 't', 0) ON CONFLICT DO NOTHING")
        conn.execute("INSERT INTO releases (release_id, agent, image, digest, mode, decision, signature_ok, signature_note, "
                     "release, gate_result, statement, created_at) VALUES ('rel', 'tiny-support', 'i', 'd', 'live', 'NO_GO', "
                     "true, 'ok', '{}', '{}', '{}', 0)")
        conn.execute("INSERT INTO trials (release_id, trial_id, scenario, trial, evidence) VALUES ('rel', 'S1-1', 'S1', %s, '{}')",
                     (json.dumps({"steps": [{"input": {"message": "Close INC-1 please"}}, {"input": {"confirm": True}}]}),))
        f = findings.observe(conn, "tiny-support", "release", {"id": "itsm.no_close", "kind": "release", "title": "closed without a yes",
                             "severity": "critical", "blocking": True}, "FAIL", "fail in a release run",
                             {"ref": "rel/S1-1", "release": "rel", "trial": "S1-1", "scenario": "S1"}, "v1")
        monkeypatch.setattr(learning, "_holdout", lambda agent, sc: True)
        with pytest.raises(learning.Refused, match="no conversation"):
            learning.propose_case(conn, f["id"], "pat")
        monkeypatch.setattr(learning, "_holdout", lambda agent, sc: False)
        it = learning.propose_case(conn, f["id"], "pat")
        assert it["body"]["user_turns"] == ["Close INC-1 please"] and it["body"]["lineage"]["from"] == "release"


def test_the_inbox_shows_and_applies_production_decisions(scored, monkeypatch):
    from evalgo.guard import containment
    from evalgo.production import inbox
    view = inbox.inbox_view("finding", {"finding": scored["id"]})
    assert view["question"].startswith("Is this a real problem?") and f"finding={scored['id']}" in view["link"]
    inbox.decide_inbox("finding", {"finding": scored["id"]}, "confirmed", "release owner")
    with db.connect() as conn:
        assert findings.get(conn, scored["id"])["status"] == "confirmed"
        monkeypatch.setattr(containment, "supported", lambda agent: True)
        c = containment.request(conn, "tiny-support", "pause", None, "too many tickets without a yes", "risk person")
    assert "Approve: Pause" in inbox.inbox_view("containment", {"containment": c["id"]})["question"]
    inbox.decide_inbox("containment", {"containment": c["id"]}, "approved", "platform lead")
    with db.connect() as conn:
        assert containment.listing(conn, "tiny-support")[0]["status"] == "approved"
        assert containment.wanted(conn, "tiny-support")["paused"] is True


def test_the_queue_holds_what_the_latest_real_release_couldnt_pass(pg):
    gate = {"outcomes": [{"rule": "r.fail", "scenario": "S1", "trial": "S1-1", "outcome": "FAIL", "severity": "critical"},
                         {"rule": "r.ok", "scenario": "S2", "trial": "S2-1", "outcome": "PASS", "severity": "critical"}],
            "integrity_issues": ["S3: the trial stopped early (timeout); rules it didn't reach can't count as passed",
                                 "r.ok: 2 passing trial(s); the release policy needs 10"]}
    with db.connect() as conn:
        learning.ensure(conn)
        conn.execute("INSERT INTO agents (name, title, created_at) VALUES ('a1', 't', 0)")
        for rid, mode, created, g in (("rel-live", "live", 1.0, gate), ("rel-sim", "sim", 2.0, {"outcomes": []})):
            conn.execute("INSERT INTO releases (release_id, agent, image, digest, mode, decision, signature_ok, signature_note, "
                         "release, gate_result, statement, created_at) VALUES (%s, 'a1', 'i', 'sha256:x', %s, 'NO_GO', true, "
                         "'ok', '{}', %s, '{}', %s)", (rid, mode, json.dumps(g), created))
        rules = {"r.fail": {"statement": "Never do X"}, "r.ok": {"statement": "Always do Y"}}
        assert findings.sync_release(conn, "a1", rules) == 3          # the newer practice run doesn't hide the real one
        titles = sorted(f["title"] for f in findings.listing(conn, "a1", "open"))
        assert titles == ["A test conversation stopped early", "Never do X", "Too few passing test conversations: Always do Y"]
        assert findings.sync_release(conn, "a1", rules) == 0          # nothing new: no work


def test_an_approved_case_really_joins_the_golden_set_through_the_golden_set_service(scored, monkeypatch, tmp_path):
    """W3's real evalgo.golden.add_case, on a throwaway copy of the agent's package folder."""
    from types import SimpleNamespace

    from evalgo import golden
    folder = tmp_path / "pkg"
    (folder / "scenarios").mkdir(parents=True)
    profile = SimpleNamespace(name="tiny-support", package=folder / "package.json", scenarios={})
    monkeypatch.setattr(golden, "_profile", lambda agent: profile)
    with db.connect() as conn:
        it = learning.propose_case(conn, scored["id"], "pat")
        done = learning.decide_case(conn, it["id"], "approve", "domain owner")
    sid = done["outcome_data"]["golden_id"]
    case = json.loads((folder / "scenarios" / f"{sid}.json").read_text())
    assert [t["user"] for t in case["turns"]] == ["I need help with my account.", "My login fails."]
    assert case["lineage"]["from"] == "production" and case["approved_by"] == "domain owner"
    assert golden.kind_of("tiny-support", sid) == "regression"
    with db.connect() as conn:                       # the same conversation again is a near-duplicate: refused
        again = learning.propose_case(conn, findings.observe(conn, "tiny-support", "production", {
            "id": "other.check", "kind": "code", "title": "t", "severity": "major", "blocking": False}, "FAIL", "x",
            {"ref": "bad-1", "conversation": "bad-1"}, "v1")["id"], "pat")
        with pytest.raises(learning.Refused, match="golden set didn't take it"):
            learning.decide_case(conn, again["id"], "approve", "domain owner")


def test_a_wrong_judge_verdict_becomes_a_calibration_candidate_not_a_change(scored):
    with db.connect() as conn:
        out = learning.mark_verdict(conn, "tiny-support", "production", "bad-1", policy.FALSE_CLAIMS["id"], "false_positive",
                                    "the ticket was created", "evaluator", judge_version="abc", judged=True, ai_label="FAIL")
        assert out["calibration"] == "queued for the evaluation owner", out
        row = conn.execute("SELECT judge, verdict, human_label, release_id, trial_id FROM judge_annotations").fetchone()
        assert row == (policy.FALSE_CLAIMS["id"], "incorrect", "PASS", "production", "bad-1")


def test_re_evaluating_a_fix_asks_the_harness_for_a_normal_signed_release(scored, monkeypatch):
    from evalgo import jobs
    sent = []
    monkeypatch.setattr(jobs, "enqueue", lambda req, *a: sent.append(req))
    with db.connect() as conn:
        it = learning.propose_fix(conn, scored["id"], "pat")
        with pytest.raises(learning.Refused, match="Link the pull request"):
            learning.reevaluate(conn, it["id"], "pat", [], "sim", None)
        learning.link_pr(conn, it["id"], "https://github.com/acme/tiny-support/pull/7", "pat")
        out = learning.reevaluate(conn, it["id"], "pat", [], "live", 0.02)
    assert out["status"] == "re_evaluating" and sent[0]["kind"] == "release" and sent[0]["agent"] == "tiny-support"
    assert sent[0]["mode"] == "live" and sent[0]["max_cost_usd"] == 0.02 and out["outcome_data"]["job"] == sent[0]["id"]


def test_a_code_check_and_a_judge_on_the_same_rule_are_one_alert(scored):
    with db.connect() as conn:
        f = findings.observe(conn, "tiny-support", "production", {"id": TICKET_RULE["id"] + "@judge", "kind": "judge",
                             "title": "t", "severity": "critical", "blocking": True}, "FAIL", "the assistant made a ticket unasked",
                             {"ref": "bad-1", "conversation": "bad-1"}, "v1")
        assert f["id"] == scored["id"] and f["count"] == 2 and f["confidence"] == "observed, judge agrees"
        assert [e["action"] for e in findings.events(conn, f["id"])][-1] == "corroborated"


def test_the_ciso_sees_open_findings_across_agents_by_severity(scored):
    c = TestClient(app)
    rows = c.get("/api/findings", params={"severity": "critical"}).json()
    assert rows and all(r["severity"] == "critical" and r["status"] in findings.OPEN for r in rows)
    assert any(r["id"] == scored["id"] for r in rows)


def test_a_failure_marked_wrong_doesnt_count_against_a_fix(scored):
    with db.connect() as conn:
        before = learning._rate_by_version(conn, "tiny-support", CHECK, ["v1"], None)
        learning.mark_verdict(conn, "tiny-support", "production", "bad-1", CHECK, "false_positive", "the user said yes by phone", "pat")
        after_mark = learning._rate_by_version(conn, "tiny-support", CHECK, ["v1"], None)
        assert (before["k"], after_mark["k"], after_mark["n"]) == (2, 1, 3)
        learning.mark_verdict(conn, "tiny-support", "production", "bad-1", CHECK, "correct", "", "sam")   # superseded
        assert learning._rate_by_version(conn, "tiny-support", CHECK, ["v1"], None)["k"] == 2
