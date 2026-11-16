"""W6: sign-in, roles, per-action permissions, independence, tenancy, delegation, the
activity log and Inbox collaboration. Trust-critical code: most tests here are the
fail-closed cases (AGENTS.md rule 7).

  uv run pytest tests/test_w6_access.py
"""

import json
import sys
import time
import types

import psycopg
import pytest
from fastapi.testclient import TestClient

from evalgo import activity, auth, collab, db, notify, store
from evalgo.web import api
from evalgo.web.app import app
from tests.conftest import make_release
from tests.test_app import REPO, TOKEN, env  # noqa: F401  (the env fixture)

PW = "correct horse battery"


@pytest.fixture
def accounts(env, monkeypatch, tmp_path):  # noqa: F811
    """Accounts mode, with fast password hashing for tests and local sinks in tmp."""
    monkeypatch.setattr(auth, "MODE", "accounts")
    monkeypatch.setattr(auth, "SCRYPT", {"n": 2 ** 12, "r": 8, "p": 1})
    monkeypatch.setattr(auth, "_DUMMY", None)
    monkeypatch.setattr(notify, "OUT", tmp_path / "notifications")
    monkeypatch.setattr(activity, "COPY", tmp_path / "audit.jsonl")
    store.ingest_all()
    with db.connect() as conn:
        for name, roles in {"hana": [("platform_admin", "org")], "pat": [("domain_owner", "org")],
                            "dev": [("developer", "org")], "riley": [("risk", "org")], "aud": [("auditor", "org")],
                            "rel": [("release_owner", "org")]}.items():
            auth.create_user(conn, name, name.title(), roles, "test", password=PW)
    return env


def browser() -> TestClient:
    return TestClient(app, base_url="https://testserver")


def signed_in(name: str) -> TestClient:
    c = browser()
    r = c.post("/api/auth/login", json={"name": name, "password": PW}, headers=TOKEN)
    assert r.status_code == 200, r.text
    return c


def draft_rules(env, monkeypatch) -> list[dict]:  # noqa: F811
    from evalgo import discover
    monkeypatch.setattr(discover, "REPO", env["tmp"])
    # itsm's rules need ${incident_id}, which its scenario-pack conversations don't give, so approving them is
    # refused since 17 Nov (B3); that refusal is tested in test_pm_flows. Here: the confirm-every-rule flow.
    monkeypatch.setattr(discover, "missing_fields", lambda rule, agent: [])
    draft = json.loads((REPO / "packages" / "itsm" / "package.json").read_text())
    draft["package"].update(id="itsm-discovered", agent="itsm-agent", status="DRAFT")
    draft["rules"] = [{k: v for k, v in r.items() if k != "review"} for r in draft["rules"]]
    (env["packages"] / "itsm" / "package.draft.json").write_text(json.dumps(draft))
    store.ingest_all()
    with db.connect() as conn:
        return [{"id": i, "kind": k} for i, k in conn.execute("SELECT id, kind FROM inbox WHERE status = 'open' ORDER BY id")]


# --- local mode: nothing changes for existing flows ---------------------------------------

def test_local_mode_is_one_operator_with_every_role(env):  # noqa: F811
    assert auth.MODE == "local"
    me = TestClient(app).get("/api/auth/me").json()
    assert me["mode"] == "local" and me["signed_in"] and me["name"] == api.OPERATOR
    assert {r["id"] for r in me["roles"]} == set(auth.ROLES)


def test_a_change_without_the_page_token_is_refused_in_both_modes(env, monkeypatch):  # noqa: F811
    c = TestClient(app)
    assert c.post("/api/inbox/items/1/decision", json={"decision": "approved"}).status_code == 403
    monkeypatch.setattr(auth, "MODE", "accounts")
    assert c.post("/api/inbox/items/1/decision", json={"decision": "approved"}).status_code == 403


def test_local_operator_still_cannot_approve_their_own_request(env):  # noqa: F811
    with pytest.raises(auth.Denied):
        auth.require_independent(auth.LOCAL, auth.LOCAL_OPERATOR, "waiver.approve")


# --- accounts: sign-in ----------------------------------------------------------------------

def test_without_a_session_every_api_read_and_change_is_refused(accounts):
    c = browser()
    assert c.get("/api/agents").status_code == 401
    assert c.get("/api/inbox/items").status_code == 401
    assert c.post("/api/inbox/items/1/decision", json={"decision": "approved"}, headers=TOKEN).status_code == 401
    assert c.get(f"/releases/{accounts['release'].name}/evidence.zip").status_code == 401
    assert c.get("/api/session").status_code == 200          # the page token, so the sign-in form can post
    assert c.get("/api/auth/me").json()["signed_in"] is False
    assert c.get("/agents").status_code in (200, 503)         # the app's screens load; their data doesn't


def test_wrong_name_and_wrong_password_look_the_same_and_lock_after_five(accounts):
    c = browser()
    a = c.post("/api/auth/login", json={"name": "pat", "password": "wrong password!!"}, headers=TOKEN)
    b = c.post("/api/auth/login", json={"name": "nobody", "password": "wrong password!!"}, headers=TOKEN)
    assert a.status_code == b.status_code == 401 and a.json() == b.json()
    for _ in range(4):
        c.post("/api/auth/login", json={"name": "pat", "password": "wrong password!!"}, headers=TOKEN)
    r = c.post("/api/auth/login", json={"name": "pat", "password": PW}, headers=TOKEN)
    assert r.status_code == 429                               # even the right password, until the window passes


def test_session_cookie_is_host_only_secure_httponly_strict_and_ends_at_logout(accounts):
    c = browser()
    r = c.post("/api/auth/login", json={"name": "pat", "password": PW}, headers=TOKEN)
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(f"{auth.COOKIE}=") and auth.COOKIE.startswith("__Host-")
    for attr in ("Secure", "HttpOnly", "SameSite=strict", "Path=/"):
        assert attr.lower() in cookie.lower()
    assert "domain=" not in cookie.lower()
    with db.connect() as conn:
        stored = conn.execute("SELECT token_hash FROM auth_sessions WHERE name = 'pat'").fetchone()[0]
    assert stored not in cookie                               # only a hash is kept
    assert c.get("/api/agents").status_code == 200
    c.post("/api/auth/logout", headers=TOKEN)
    assert c.get("/api/agents").status_code == 401


def test_idle_and_absolute_timeouts_end_a_session(accounts, monkeypatch):
    c = signed_in("pat")
    with db.connect() as conn:
        conn.execute("UPDATE auth_sessions SET last_seen = last_seen - %s", (auth.IDLE_S + 1,))
    assert c.get("/api/agents").status_code == 401
    c = signed_in("pat")
    with db.connect() as conn:
        conn.execute("UPDATE auth_sessions SET created_at = created_at - %s", (auth.ABSOLUTE_S + 1,))
    assert c.get("/api/agents").status_code == 401


def test_disabling_an_account_ends_its_sessions_at_once(accounts):
    c = signed_in("dev")
    admin = signed_in("hana")
    assert admin.put("/api/auth/accounts/dev/disabled", json={"disabled": True}, headers=TOKEN).status_code == 200
    assert c.get("/api/agents").status_code == 401


def test_first_admin_only_while_there_are_no_accounts(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(auth, "MODE", "accounts")
    monkeypatch.setattr(auth, "SCRYPT", {"n": 2 ** 12, "r": 8, "p": 1})
    c = browser()
    assert c.get("/api/auth/me").json()["needs_first_admin"] is True
    r = c.post("/api/auth/first-admin", json={"name": "hana", "display": "Hana", "password": PW}, headers=TOKEN)
    assert r.status_code == 200 and "platform_admin" in [x["id"] for x in r.json()["roles"]]
    again = browser().post("/api/auth/first-admin", json={"name": "eve", "display": "Eve", "password": PW}, headers=TOKEN)
    assert again.status_code == 409


def test_passwords_are_hashed_with_scrypt_and_short_ones_refused(accounts):
    with db.connect() as conn:
        assert conn.execute("SELECT password FROM auth_users WHERE name = 'pat'").fetchone()[0].startswith("scrypt$")
        with pytest.raises(ValueError):
            auth.create_user(conn, "shorty", "Shorty", [], "test", password="short")


# --- accounts: per-action permissions --------------------------------------------------------

def test_a_product_manager_approves_rules_and_an_engineer_cannot(accounts, monkeypatch):
    items = draft_rules(accounts, monkeypatch)
    rule = next(i for i in items if i["kind"] == "confirm_rule")
    r = signed_in("dev").post(f"/api/inbox/items/{rule['id']}/decision", json={"decision": "approved"}, headers=TOKEN)
    assert r.status_code == 403
    r = signed_in("dev").post(f"/api/inbox/{rule['id']}", json={"decision": "approved"}, headers=TOKEN)
    assert r.status_code == 403                               # the older route is checked the same way
    r = signed_in("pat").post(f"/api/inbox/items/{rule['id']}/decision", json={"decision": "approved", "note": "per SOP"},
                              headers=TOKEN)
    assert r.status_code == 200 and r.json()["status"] == "approved"
    with db.connect() as conn:
        assert conn.execute("SELECT decided_by FROM inbox WHERE id = %s", (rule["id"],)).fetchone()[0] == "pat"


def test_inbox_shows_what_each_person_may_decide(accounts, monkeypatch):
    draft_rules(accounts, monkeypatch)
    dev = signed_in("dev").get("/api/inbox/items").json()["open"]
    pat = signed_in("pat").get("/api/inbox/items").json()["open"]
    assert dev and not any(i["can_decide"] for i in dev)
    assert all(i["can_decide"] for i in pat if i["item_kind"] == "confirm_rule")
    assert all(i["due_at"] for i in pat) and all(i["owner"] is None for i in pat)   # no agent owner yet: unassigned
    with db.connect() as conn:
        from evalgo import org
        org.set_agent(conn, "itsm-agent", "hana", owner="pat")
        new = collab.add_item("confirm_scenario", "itsm-agent", "test#scenario:s1", "Add test conversation",
                              {"agent": "itsm-agent", "scenario": {"goal": "g", "user_turns": ["hi"]}}, conn=conn)
    row = next(i for i in signed_in("pat").get("/api/inbox/items").json()["open"] if i["id"] == new)
    assert row["owner"] == "pat" and row["mine"] and row["due_at"]


def test_only_auditors_risk_and_admins_read_the_activity_log(accounts):
    assert signed_in("pat").get("/api/audit/events").status_code == 403
    for who in ("aud", "riley", "hana"):
        assert signed_in(who).get("/api/audit/events").status_code == 200


def test_a_change_with_no_permission_set_is_refused_in_accounts_mode(accounts):
    @app.post("/api/test-w6-unmapped")
    def unmapped():
        return {"changed": True}
    try:
        assert signed_in("hana").post("/api/test-w6-unmapped", headers=TOKEN).status_code == 403
    finally:
        app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", "") != "/api/test-w6-unmapped"]


def test_an_unknown_action_is_a_programming_error_not_an_open_door():
    with pytest.raises(RuntimeError):
        auth.require("anything.goes")
    assert auth.allowed(auth.LOCAL, "anything.goes") is False


def test_a_read_only_api_token_reads_but_never_changes(accounts):
    c = signed_in("pat")
    token = c.post("/api/auth/me/tokens", json={"label": "script"}, headers=TOKEN).json()["token"]
    script = TestClient(app, base_url="https://testserver")
    bearer = {"Authorization": f"Bearer {token}"}
    assert script.get("/api/agents", headers=bearer).status_code == 200
    assert script.post("/api/inbox/items/1/decision", json={"decision": "approved"},
                       headers={**bearer, **TOKEN}).status_code == 403
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM auth_tokens WHERE token_hash = %s", (token,)).fetchone()[0] == 0


# --- independence, delegation, tenancy --------------------------------------------------------

@pytest.fixture
def library_kind(monkeypatch):
    """A stand-in for W3's library module: an exception request someone asked for."""
    decided = []
    mod = types.ModuleType("evalgo.test_library")
    mod.inbox_view = lambda kind, body: {"question": f"Allow an exception to {body['rule']}", "why": body["reason"],
                                         "source": "test", "link": None, "severity": "critical"}
    mod.decide_inbox = lambda kind, body, decision, by: decided.append((decision, by))
    monkeypatch.setitem(sys.modules, "evalgo.test_library", mod)
    monkeypatch.setitem(collab.HANDLERS, "library_", "evalgo.test_library")
    return decided


def test_independent_approval_refuses_the_requester_even_with_the_right_role(accounts, library_kind):
    with db.connect() as conn:
        conn.execute("UPDATE auth_bindings SET role = 'platform_admin' WHERE name = 'riley'")
        auth.set_roles(conn, "hana", [("platform_admin", "org")])
        item = collab.add_item("library_exception", "itsm-agent", "exc-1", "Exception", {
            "rule": "itsm.no_close_without_confirmation", "reason": "vendor outage", "requested_by": "hana"}, conn=conn)
    r = signed_in("hana").post(f"/api/inbox/items/{item}/decision", json={"decision": "approved"}, headers=TOKEN)
    assert r.status_code == 403 and "second person" in r.json()["detail"]
    r = signed_in("riley").post(f"/api/inbox/items/{item}/decision", json={"decision": "approved"}, headers=TOKEN)
    assert r.status_code == 200 and library_kind == [("approved", "riley")]


def test_an_approval_with_no_recorded_requester_fails_closed():
    p = auth.Principal("x", "X", "account", frozenset({("risk", "org")}))
    with pytest.raises(auth.Denied):
        auth.require_independent(p, None, "waiver.approve")


def test_delegation_lends_one_right_for_a_while_and_can_be_ended(accounts, monkeypatch):
    rule = next(i for i in draft_rules(accounts, monkeypatch) if i["kind"] == "confirm_rule")
    pat = signed_in("pat")
    r = pat.post("/api/auth/delegations", json={"to": "dev", "action": "policy.approve", "reason": "on leave", "days": 1},
                 headers=TOKEN)
    assert r.status_code == 200
    bad = pat.post("/api/auth/delegations", json={"to": "dev", "action": "access.manage", "reason": "x", "days": 1},
                   headers=TOKEN)
    assert bad.status_code == 403                                 # only a right you hold
    dev = signed_in("dev")
    assert "policy.approve" in dev.get("/api/auth/me").json()["can"]
    pat.delete(f"/api/auth/delegations/{r.json()[0]['id']}", headers=TOKEN)
    assert dev.post(f"/api/inbox/items/{rule['id']}/decision", json={"decision": "approved"}, headers=TOKEN).status_code == 403


def test_a_team_scoped_engineer_sees_only_their_teams_agents(accounts, test_keys):
    make_release(accounts["tmp"] / "releases", test_keys[0], release_id="20261115-000003-csm001", agent="csm-agent")
    store.ingest_all()
    with db.connect() as conn:
        from evalgo import org
        org.add_team(conn, "itops", "IT ops", "test")
        org.add_team(conn, "cx", "Customer", "test")
        org.set_agent(conn, "itsm-agent", "test", team="itops")
        org.set_agent(conn, "csm-agent", "test", team="cx")
        auth.set_roles(conn, "dev", [("developer", "team:itops")])
    c = signed_in("dev")
    assert c.get("/api/agents/itsm-agent").status_code == 200
    assert c.get("/api/agents/csm-agent").status_code == 403
    assert [a["agent"] for a in c.get("/api/org/map").json()["agents"]] == ["itsm-agent"]
    assert c.post("/api/jobs", json={"kind": "run", "agent": "csm-agent"}, headers=TOKEN).status_code == 403


# --- the activity log ------------------------------------------------------------------------

def test_every_change_is_logged_before_it_runs_with_its_outcome_and_no_secrets(accounts, monkeypatch):
    rule = next(i for i in draft_rules(accounts, monkeypatch) if i["kind"] == "confirm_rule")
    signed_in("pat").post(f"/api/inbox/items/{rule['id']}/decision", json={"decision": "approved", "note": "ok"},
                          headers=TOKEN)
    rows = signed_in("aud").get("/api/audit/events").json()
    decided = next(e for e in rows["events"] if e["action"] == "inbox.decided")
    assert decided["actor"] == "pat" and decided["outcome"] == "done" and decided["status"] == 200
    sign_ins = [e for e in rows["events"] if e["action"] == "auth.sign_in"]
    assert sign_ins and all(PW not in json.dumps(e) for e in rows["events"])
    assert rows["chain"]["intact"] is True


def test_denied_attempts_are_logged(accounts, monkeypatch):
    rule = next(i for i in draft_rules(accounts, monkeypatch) if i["kind"] == "confirm_rule")
    signed_in("dev").post(f"/api/inbox/items/{rule['id']}/decision", json={"decision": "approved"}, headers=TOKEN)
    events = signed_in("aud").get("/api/audit/events").json()["events"]
    assert any(e["actor"] == "dev" and e["outcome"] == "denied" for e in events)


def test_if_the_log_cannot_be_written_the_change_does_not_happen(accounts, monkeypatch):
    rule = next(i for i in draft_rules(accounts, monkeypatch) if i["kind"] == "confirm_rule")
    pat = signed_in("pat")

    def broken(*a, **k):
        raise psycopg.OperationalError("disk full")
    monkeypatch.setattr(activity, "record", broken)
    r = pat.post(f"/api/inbox/items/{rule['id']}/decision", json={"decision": "approved"}, headers=TOKEN)
    assert r.status_code == 503
    with db.connect() as conn:
        assert conn.execute("SELECT status FROM inbox WHERE id = %s", (rule["id"],)).fetchone()[0] == "open"


def test_the_log_refuses_edits_and_detects_tampering_behind_its_back(accounts):
    signed_in("pat")
    with db.connect() as conn:
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("UPDATE audit_events SET actor = 'someone else'")
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("DELETE FROM audit_events")
        assert activity.verify(conn)["intact"] is True
        conn.execute("ALTER TABLE audit_events DISABLE TRIGGER audit_events_no_change")  # what an attacker with DB rights does
        conn.execute("UPDATE audit_events SET actor = 'someone else' WHERE seq = (SELECT min(seq) FROM audit_events)")
        result = activity.verify(conn)
    assert result["intact"] is False and result["broken_at"] is not None


def test_brief_looks_right_is_recorded_with_who(env, monkeypatch):  # noqa: F811
    """U5's recording side: the brief confirmation lands in the activity log automatically."""
    from evalgo.web import setup_api
    monkeypatch.setattr(setup_api, "critical_open", lambda name: 0)   # W2's open-question rule isn't what this tests
    store.ingest_all()
    with store.connect() as conn:
        conn.execute("INSERT INTO packages VALUES ('itsm-discovered', '0.0.1', 'itsm-agent', 'DRAFT', %s, %s) "
                     "ON CONFLICT DO NOTHING", (psycopg.types.json.Jsonb({"package": {"id": "itsm-discovered"},
                                                                          "agent_profile": {"purpose": "x"}}), time.time()))
    r = TestClient(app).post("/api/agents/itsm-agent/brief/confirm", json={"note": "matches the SOP"}, headers=TOKEN)
    assert r.status_code == 200
    with db.connect() as conn:
        ev = activity.events(conn, action="brief.confirmed")
    assert ev and ev[0]["actor"] == api.OPERATOR and ev[0]["outcome"] == "done" and ev[0]["agent"] == "itsm-agent"


# --- Inbox collaboration ------------------------------------------------------------------------

def test_comment_mentions_assign_and_due_date(accounts, monkeypatch):
    rule = next(i for i in draft_rules(accounts, monkeypatch) if i["kind"] == "confirm_rule")
    dev = signed_in("dev")
    t = dev.post(f"/api/inbox/items/{rule['id']}/comments", json={"body": "@pat is this the SOP? cc @nobody"},
                 headers=TOKEN).json()
    assert t[-1]["mentions"] == ["pat"]
    assert dev.put(f"/api/inbox/items/{rule['id']}/owner", json={"owner": "pat", "note": "your call"},
                   headers=TOKEN).status_code == 200
    due = time.time() + 2 * 86400
    assert dev.put(f"/api/inbox/items/{rule['id']}/due", json={"due_at": due}, headers=TOKEN).status_code == 200
    item = next(i for i in signed_in("pat").get("/api/inbox/items").json()["open"] if i["id"] == rule["id"])
    assert item["owner"] == "pat" and item["mine"] and abs(item["due_at"] - due) < 1 and item["comments"] == 1
    assert signed_in("aud").post(f"/api/inbox/items/{rule['id']}/comments", json={"body": "hi"},
                                 headers=TOKEN).status_code == 403            # auditors read only
    with db.connect() as conn:
        notify.deliver_pending(conn, now=time.time() + 4000)
    mail = list((notify.OUT / "mail" / "pat").glob("*.eml"))
    assert mail and any("mentioned you" in m.read_text() for m in mail)


def test_an_outdated_item_cannot_be_approved(accounts, monkeypatch):
    rule = next(i for i in draft_rules(accounts, monkeypatch) if i["kind"] == "confirm_rule")
    with db.connect() as conn:
        kind, ref = conn.execute("SELECT kind, ref FROM inbox WHERE id = %s", (rule["id"],)).fetchone()
    collab.mark_outdated(kind, ref, "The rule was redrafted.")
    r = signed_in("pat").post(f"/api/inbox/items/{rule['id']}/decision", json={"decision": "approved"}, headers=TOKEN)
    assert r.status_code == 409 and "Outdated" in r.json()["detail"]


def test_reminders_go_once_a_day_for_items_due_soon(accounts, monkeypatch):
    rule = next(i for i in draft_rules(accounts, monkeypatch) if i["kind"] == "confirm_rule")
    with db.connect() as conn:
        collab.sync(conn)
        conn.execute("UPDATE collab_items SET due_at = %s, owner = 'pat' WHERE item_id = %s", (time.time() - 60, rule["id"]))
        assert collab.remind(conn) >= 1
        assert collab.remind(conn) == 0


def test_delegate_hands_an_item_over_with_the_right_to_decide_it(accounts, monkeypatch):
    rule = next(i for i in draft_rules(accounts, monkeypatch) if i["kind"] == "confirm_rule")
    pat = signed_in("pat")
    assert pat.post(f"/api/inbox/items/{rule['id']}/delegate", json={"to": "dev", "reason": "on leave"},
                    headers=TOKEN).status_code == 200
    r = signed_in("dev").post(f"/api/inbox/items/{rule['id']}/decision", json={"decision": "approved"}, headers=TOKEN)
    assert r.status_code == 200
