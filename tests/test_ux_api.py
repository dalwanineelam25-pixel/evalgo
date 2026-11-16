"""The persona homes, the Add agent setup state, and the Traces list (W1; UX picks 1A, 2A, 3A).

Every status and number comes from evidence; a person's "looks right" is recorded, never
a decision; nothing is shown as enforced without proof (AGENTS.md rules 7 and 13).
"""

import shutil
import time

import pytest
from psycopg.types.json import Jsonb

from evalgo import store
from evalgo.web import setup_api, traces_api
from tests.test_app import TOKEN, client, env, second_release  # noqa: F401  (fixtures)

CRITICAL_OPEN = setup_api.critical_open
PERSONAS = ["engineer", "pm", "eval", "release", "head_product", "head_eng", "ciso"]


@pytest.fixture(autouse=True)
def fresh_summaries(monkeypatch):
    """Test releases reuse IDs with new content; real ones never change, so the cache is per process.
    And no real jobs: the shared jobs folder has other people's runs in it."""
    from evalgo.web import recent_jobs
    traces_api._SUMMARY.clear()
    monkeypatch.setattr(recent_jobs, "recent", lambda: [])


def draft(conn, version="0.1.0", purpose="Resolves IT incidents", questions=("Who may close an incident?",)):
    """A brief and rules as `evalgo discover` drafts them."""
    conn.execute("INSERT INTO packages (id, version, agent, status, body, updated_at) VALUES (%s,%s,%s,%s,%s,%s) "
                 "ON CONFLICT (id, version) DO UPDATE SET body = EXCLUDED.body, updated_at = EXCLUDED.updated_at",
                 ("itsm-discovered", version, "itsm-agent", "DRAFT", Jsonb({
                     "package": {"id": "itsm-discovered", "version": version, "status": "DRAFT"},
                     "agent_profile": {"purpose": purpose, "tools": []}, "review_questions": list(questions),
                     "missing_signals": [], "rules": [{"id": "r1"}], "scenarios": [{"id": "D1"}]}), time.time()))


def step(state, key):
    return next(s for s in state["steps"] if s["key"] == key)


# --- homes ------------------------------------------------------------------------------

@pytest.mark.parametrize("persona", PERSONAS)
def test_every_person_gets_numbers_work_and_their_columns(env, persona):
    store.ingest_all()
    d = client().get("/api/home", params={"as": persona}).json()
    assert d["persona"] == persona and len(d["cards"]) == 4 and d["columns"][0] == "name"
    assert d["total"] == len(d["agents"]) >= 1
    itsm = next(a for a in d["agents"] if a["name"] == "itsm-agent")
    # The shared fixture's GO was signed before GOs named their code, so it needs re-evaluation (evalgo.readiness).
    assert itsm["decision"]["code"] == "REEVALUATE" and itsm["setup_total"] == 9


def test_no_home_counts_an_unproven_gate_as_enforced(env):
    store.ingest_all()
    for persona in ("head_eng", "ciso"):
        cards = {c["label"]: c for c in client().get("/api/home", params={"as": persona}).json()["cards"]}
        assert cards["Gate enforced"]["value"].startswith("0 / ") and cards["Gate enforced"]["tone"] == "wait"
    # Step 2f (risk and org): the card counts unconnected gates; "Needs you" holds only gates that broke or went silent
    work = client().get("/api/home", params={"as": "head_eng"}).json()["work"]
    assert not any(w["title"] == "Not connected" for w in work)


def test_a_card_filters_the_agents_on_the_server(env, test_keys):
    second_release(env, test_keys, decision="NO_GO", agent="itsm-agent")
    c = client()
    blocked = c.get("/api/home", params={"as": "release", "filter": "nogo"}).json()
    assert blocked["filter"] == "nogo" and [a["name"] for a in blocked["agents"]] == ["itsm-agent"]
    assert c.get("/api/home", params={"as": "release", "filter": "go"}).json()["agents"] == []
    assert c.get("/api/home", params={"as": "release", "filter": "bogus"}).json()["filter"] is None
    assert c.get("/api/home", params={"as": "nobody"}).status_code == 422
    work = c.get("/api/home", params={"as": "release"}).json()["work"]
    assert work[0]["tone"] == "nogo" and work[0]["action"]["to"] == "agent" and work[0]["action"]["release"]


# --- setup ------------------------------------------------------------------------------

def test_setup_has_ten_steps_from_evidence(env):
    store.ingest_all()
    s = client().get("/api/agents/itsm-agent/setup").json()
    assert [x["key"] for x in s["steps"]] == ["source", "read", "brief", "tracing", "conversations", "rules",
                                               "first_run", "result", "gate", "done"]
    assert step(s, "source")["status"] == "done" and step(s, "first_run")["status"] == "done"
    assert step(s, "result") == {**step(s, "result"), "status": "done", "detail": "GO"}
    assert step(s, "gate")["status"] == "todo" and step(s, "gate")["detail"] == "Not enforced"
    assert not s["complete"] and step(s, "done")["status"] == "waiting"
    assert client().get("/api/agents/nobody/setup").status_code == 404


def test_a_practice_run_alone_never_completes_the_result_step(env, test_keys):
    shutil.rmtree(env["release"])          # only a practice run on record
    second_release(env, test_keys, mode="sim")
    s = client().get("/api/agents/itsm-agent/setup").json()
    assert step(s, "result")["status"] == "partial" and "can't approve" in step(s, "result")["detail"]


def test_brief_confirmation_is_recorded_against_that_draft(env, monkeypatch):
    monkeypatch.setattr(setup_api, "critical_open", lambda name: 0)
    store.ingest_all()
    c = client()
    assert c.post("/api/agents/itsm-agent/brief/confirm", json={}, headers=TOKEN).status_code == 409   # nothing drafted
    with store.connect() as conn:
        draft(conn)
    assert step(c.get("/api/agents/itsm-agent/setup").json(), "brief")["status"] == "todo"
    assert c.post("/api/agents/itsm-agent/brief/confirm", json={}).status_code == 403                  # no token
    s = c.post("/api/agents/itsm-agent/brief/confirm", json={"note": "ok"}, headers=TOKEN).json()
    b = step(s, "brief")
    assert b["status"] == "done" and b["recorded"]["by"].startswith("local operator") and not b["recorded"]["outdated"]
    with store.connect() as conn:
        draft(conn, purpose="Resolves IT incidents and closes them")      # a new draft
    b = step(c.get("/api/agents/itsm-agent/setup").json(), "brief")
    assert b["status"] == "todo" and b["recorded"]["outdated"] is True
    history = c.get("/api/agents/itsm-agent/setup/history").json()
    assert [(h["step"], h["decision"], h["note"]) for h in history] == [("brief", "confirmed", "ok")]


def test_the_brief_cant_be_confirmed_with_critical_questions_open_or_unchecked(env, monkeypatch):
    store.ingest_all()
    with store.connect() as conn:
        draft(conn)
    c = client()
    monkeypatch.setattr(setup_api, "critical_open", lambda name: 2)
    r = c.post("/api/agents/itsm-agent/brief/confirm", json={}, headers=TOKEN)
    assert r.status_code == 409 and "2 critical questions" in r.json()["detail"]

    monkeypatch.setattr(setup_api, "critical_open", CRITICAL_OPEN)
    from evalgo import brief
    monkeypatch.setattr(brief, "build", lambda name: (_ for _ in ()).throw(RuntimeError("unreadable")))
    r = c.post("/api/agents/itsm-agent/brief/confirm", json={}, headers=TOKEN)
    assert r.status_code == 409 and "couldn't check" in r.json()["detail"]
    assert step(c.get("/api/agents/itsm-agent/setup").json(), "brief")["status"] == "todo"


def test_limited_coverage_needs_a_check_that_found_gaps(env):
    store.ingest_all()
    c = client()
    with store.connect() as conn:
        conn.execute("DELETE FROM verifications")
    assert c.post("/api/agents/itsm-agent/setup/tracing/skip", headers=TOKEN).status_code == 409    # not checked yet
    with store.connect() as conn:
        conn.execute("INSERT INTO verifications (agent, conformance, report, brief, updated_at) VALUES (%s,%s,%s,%s,%s)",
                     ("itsm-agent", "partial (limited coverage)", Jsonb({"requirements": {
                         "S1": {"status": "met", "detail": ""}, "S2": {"status": "not met", "detail": ""}}}),
                      Jsonb({"gaps": []}), time.time()))
    t = step(c.post("/api/agents/itsm-agent/setup/tracing/skip", headers=TOKEN).json(), "tracing")
    assert t["status"] == "partial" and t["recorded"]["decision"] == "limited" and "Limited coverage" in t["detail"]
    assert step(c.delete("/api/agents/itsm-agent/setup/tracing/skip", headers=TOKEN).json(), "tracing")["status"] == "todo"


def test_wiring_the_gate_later_is_never_shown_as_enforced(env):
    store.ingest_all()
    c = client()
    assert c.post("/api/agents/itsm-agent/setup/gate/skip").status_code == 403
    g = step(c.post("/api/agents/itsm-agent/setup/gate/skip", headers=TOKEN).json(), "gate")
    assert g["status"] == "skipped" and g["detail"] == "Not enforced"
    assert c.post("/api/agents/itsm-agent/setup/source/skip", headers=TOKEN).status_code == 422
    home = c.get("/api/home", params={"as": "ciso"}).json()
    assert next(x for x in home["cards"] if x["label"] == "Gate enforced")["value"].startswith("0 / ")


# --- traces -----------------------------------------------------------------------------

def test_traces_list_every_conversation_with_its_worst_outcome(env, test_keys):
    second_release(env, test_keys, decision="NO_GO", trials={"S1-1": "FAIL", "S1-2": "PASS"},
                   stopped={"S1-2": "the agent didn't answer"})
    c = client()
    d = c.get("/api/agents/itsm-agent/traces").json()
    assert d["releases"] == 2 and d["total"] == 3
    newest = [r for r in d["rows"] if r["release_id"] == "20261115-000001-test02"]
    assert [r["trial_id"] for r in newest] == ["S1-1", "S1-2"]
    assert newest[0]["outcome"]["outcome"] == "FAIL" and newest[0]["failed"] == 1 and newest[0]["kind"] == "real"
    assert [r["trial_id"] for r in c.get("/api/agents/itsm-agent/traces", params={"show": "failed"}).json()["rows"]] == ["S1-1"]
    assert [r["stopped"] for r in c.get("/api/agents/itsm-agent/traces", params={"show": "stopped"}).json()["rows"]] == [
        "the agent didn't answer"]
    assert c.get("/api/agents/itsm-agent/traces", params={"kind": "practice"}).json()["rows"] == []
    assert c.get("/api/agents/nobody/traces").status_code == 404


def test_search_finds_a_trace_by_its_trial_id(env):
    store.ingest_all()
    hits = client().get("/api/search", params={"q": "S1-1"}).json()
    t = next(h for h in hits if h["kind"] == "trace")
    assert t["trial_id"] == "S1-1" and t["release_id"] == "20261115-000000-test01" and t["agent"] == "itsm-agent"


def test_holdout_conversations_never_show_and_an_unknown_answer_hides_them(env, monkeypatch):
    from evalgo import golden
    from evalgo.web import api
    store.ingest_all()
    shown = {g.id for g in api._golden("itsm-agent")}
    monkeypatch.setattr(golden, "is_holdout", lambda agent, sid: sid == "S1")
    assert {g.id for g in api._golden("itsm-agent")} == shown - {"S1"}
    monkeypatch.setattr(golden, "is_holdout", lambda agent, sid: 1 / 0)
    assert api._golden("itsm-agent") == []          # fails closed


def test_search_lists_library_standards_when_the_library_has_them(env, monkeypatch):
    from evalgo import library
    store.ingest_all()
    monkeypatch.setattr(library, "search", lambda n: [{"kind": "standard", "label": "No secrets in logs",
                                                      "detail": "Enterprise baseline v3", "agent": "", "link": "/library?tab=standards"}])
    hit = next(h for h in client().get("/api/search", params={"q": "secrets"}).json() if h["kind"] == "standard")
    assert hit["link"] == "/library?tab=standards" and hit["label"] == "No secrets in logs"
    monkeypatch.setattr(library, "search", lambda n: 1 / 0)
    assert client().get("/api/search", params={"q": "secrets"}).status_code == 200


def test_an_agent_evalgo_cant_run_is_never_offered_a_run_or_a_check(env, monkeypatch):
    """A black-box endpoint (W2, C3) has no code and no image: rule 13."""
    from evalgo import blackbox
    from evalgo.web import api
    store.ingest_all()
    with store.connect() as conn:
        conn.execute("INSERT INTO agents (name, title, created_at) VALUES ('orders-bot', 'Orders (endpoint)', 0)")
    monkeypatch.setattr(blackbox, "connection", lambda name: {"kind": "endpoint"} if name == "orders-bot" else None)
    d = client().get("/api/agents/orders-bot").json()
    assert d["row"]["runnable"] is False and d["row"]["connection"] == "endpoint"
    assert d["row"]["next_step"] == api.BLACK_BOX_NEXT
    assert not any(st["action"] and (st["action"]["run"] or st["action"]["start"]) for st in d["journey"]["stages"])
    s = client().get("/api/agents/orders-bot/setup").json()
    statuses = {x["key"]: x["status"] for x in s["steps"]}
    assert (statuses["source"], statuses["read"], statuses["first_run"]) == ("done", "skipped", "skipped")
    assert step(s, "tracing")["detail"] == "Can't see inside"
    work = client().get("/api/home", params={"as": "release"}).json()["work"]
    assert all(w["action"]["label"] != "Run evaluation" for w in work if w["agent"] == "orders-bot")
    assert client().get("/api/agents/itsm-agent").json()["row"]["runnable"] is True


def test_the_sidebar_list_agrees_with_the_full_rows(env, test_keys):
    second_release(env, test_keys, decision="NO_GO", agent="itsm-agent")
    c = client()
    dots = {d["name"]: d["decision"]["code"] for d in c.get("/api/agents-summary").json()}
    rows = {a["name"]: a["decision"]["code"] for a in c.get("/api/agents").json()["agents"]}
    assert dots == rows and dots["itsm-agent"] == "NO_GO"


def test_lists_show_only_agents_the_persons_team_may_see_and_hide_all_if_the_check_fails(env, monkeypatch):
    """W6 tenancy (trust-critical): homes, the sidebar, the agents list and search never list another team's agent."""
    from evalgo import auth
    store.ingest_all()
    c = client()
    monkeypatch.setattr(auth, "can_see_agent", lambda p, agent: agent != "itsm-agent")
    assert "itsm-agent" not in [a["name"] for a in c.get("/api/home", params={"as": "head_eng"}).json()["agents"]]
    assert "itsm-agent" not in [a["name"] for a in c.get("/api/agents-summary").json()]
    assert "itsm-agent" not in [a["name"] for a in c.get("/api/agents").json()["agents"]]
    assert all(h["agent"] != "itsm-agent" for h in c.get("/api/search", params={"q": "itsm"}).json())

    def broken(p, agent):
        raise RuntimeError("team lookup failed")
    monkeypatch.setattr(auth, "can_see_agent", broken)
    assert c.get("/api/home", params={"as": "ciso"}).json()["agents"] == []
    assert c.get("/api/agents-summary").json() == []


def test_a_holdout_conversation_shows_its_outcome_but_not_its_content_without_holdout_access(env, monkeypatch):
    """W3's D4 (trust-critical): no tuning access to holdout conversations through traces."""
    from evalgo import auth, golden
    store.ingest_all()
    url = "/api/releases/20261115-000000-test01/trials/S1-1"
    assert client().get(url).json()["hidden"] is False
    monkeypatch.setattr(golden, "is_holdout", lambda agent, sid: sid == "S1")
    monkeypatch.setattr(auth, "allowed", lambda p, action, agent=None: action != "holdout.read")
    t = client().get(url).json()
    assert t["hidden"] is True and t["transcript"] == [] and t["trace"]["spans"] == [] and t["evidence"]["records"] == []
    assert [o["outcome"] for o in t["outcomes"]] == ["PASS"]                      # the outcome still shows
    monkeypatch.setattr(auth, "allowed", lambda p, action, agent=None: 1 / 0 if action == "holdout.read" else True)
    assert client().get(url).json()["hidden"] is True                             # can't tell: hidden


def test_a_high_pass_rate_is_shown_next_to_a_no_go_never_instead_of_it(env, test_keys):
    """R15: 'most checks passed' is evidence beside the decision; the decision is the signed one."""
    second_release(env, test_keys, decision="NO_GO", trials={"S1-1": "FAIL", "S1-2": "PASS", "S1-3": "PASS", "S1-4": "PASS"})
    r = client().get("/api/agents/itsm-agent").json()["row"]
    assert r["decision"]["code"] == "NO_GO" and (r["checks_passed"], r["checks_run"]) == (3, 4)


def test_a_new_run_in_progress_never_undoes_a_finished_first_run(env, monkeypatch):
    from evalgo.web import recent_jobs
    store.ingest_all()
    monkeypatch.setattr(recent_jobs, "recent", lambda: [{"id": "job-20261116-000000-aaaaaa", "request": {"agent": "itsm-agent", "kind": "release"},
                                                         "status": {"state": "running", "done": 1, "total": 4}}])
    s = client().get("/api/agents/itsm-agent/setup").json()
    assert step(s, "first_run")["status"] == "done" and "another running" in step(s, "first_run")["detail"]


def test_the_ciso_sees_critical_findings_and_a_question_mark_when_they_cant_be_read(env, monkeypatch):
    from types import SimpleNamespace
    from evalgo.web import production_api
    store.ingest_all()
    leak = SimpleNamespace(id=7, agent="itsm-agent", title="No secrets or personal data in telemetry", blocking=True,
                           source="production", simulated=True)
    monkeypatch.setattr(production_api, "open_findings", lambda severity=None, limit=50: [leak])
    d = client().get("/api/home", params={"as": "ciso"}).json()
    card = next(c for c in d["cards"] if c["label"] == "Critical findings")
    assert card["value"] == "1" and card["tone"] == "nogo"
    item = next(w for w in d["work"] if w["title"] == leak.title)
    assert item["action"] == {**item["action"], "tab": "live", "finding": "7"} and item["detail"].startswith("Simulated")
    monkeypatch.setattr(production_api, "open_findings", lambda severity=None, limit=50: 1 / 0)
    card = next(c for c in client().get("/api/home", params={"as": "ciso"}).json()["cards"] if c["label"] == "Critical findings")
    assert card["value"] == "?"                                      # never a reassuring 0 it couldn't check


def test_only_judges_w3_trusts_count_as_calibrated(env, monkeypatch):
    from evalgo import judges
    store.ingest_all()
    monkeypatch.setattr(judges, "plan_judges", lambda agent: {"j1": {"trusted": True}, "j2": {"trusted": False}})
    a = next(x for x in client().get("/api/home", params={"as": "eval"}).json()["agents"] if x["name"] == "itsm-agent")
    assert (a["judges"], a["judges_calibrated"]) == (2, 1)
    monkeypatch.setattr(judges, "plan_judges", lambda agent: 1 / 0)
    a = next(x for x in client().get("/api/home", params={"as": "eval"}).json()["agents"] if x["name"] == "itsm-agent")
    assert a["judges_calibrated"] == 0                               # can't tell: none trusted


def test_a_quick_check_never_becomes_the_headline(env, test_keys):
    """W4: a quick check (suite fast) never approves; the headline, homes and sidebar use the newest full run."""
    rid = second_release(env, test_keys, decision="NO_GO")
    with store.connect() as conn:
        conn.execute("UPDATE releases SET statement = jsonb_set(statement, '{predicate,suite}', to_jsonb('fast'::text)) "
                     "WHERE release_id = %s", (rid,))
    c = client()
    assert c.get("/api/agents/itsm-agent").json()["row"]["release_id"] == "20261115-000000-test01"
    # The sidebar shows the full run (its GO names no code, so: re-evaluation required), never the quick check's NO-GO.
    assert {d["name"]: d["decision"]["code"] for d in c.get("/api/agents-summary").json()}["itsm-agent"] == "REEVALUATE"


def test_runs_say_which_are_quick_checks_and_which_carry_peoples_decisions(env, test_keys):
    rid = second_release(env, test_keys, decision="GO")
    with store.connect() as conn:
        conn.execute("UPDATE releases SET statement = jsonb_set(statement, '{predicate,amends}', to_jsonb(%s::text)), "
                     "gate_result = gate_result || %s WHERE release_id = %s",
                     ("20261115-000000-test01", Jsonb({"decisions": [{"id": "w1", "kind": "waiver", "rule": "r"}]}), rid))
        conn.execute("UPDATE releases SET statement = jsonb_set(statement, '{predicate,suite}', to_jsonb('fast'::text)) "
                     "WHERE release_id = '20261115-000000-test01'")
    runs = {r["id"]: r for r in client().get("/api/agents/itsm-agent/releases").json()}
    assert (runs[rid]["amends"], runs[rid]["exceptions"], runs[rid]["suite"]) == ("20261115-000000-test01", 1, "full")
    assert runs["20261115-000000-test01"]["suite"] == "fast"


def test_a_go_the_gate_refuses_is_never_presented_as_cleared(env, monkeypatch):
    """Decision 012: a GO that doesn't cover a required org standard is refused at the gate; screens show
    NOT CLEARED, never the GO (evalgo.readiness)."""
    from evalgo import agents
    store.ingest_all()
    monkeypatch.setattr(agents, "standards_problem", lambda a: "This GO isn't clean: the plan doesn't cover required standard X v1.")
    r = client().get("/api/agents/itsm-agent").json()["row"]
    assert r["decision"]["code"] == "NOT_CLEARED" and r["gate_refuses"].startswith("This GO isn't clean")
    assert r["next_step"] == "Adopt the required standards, then re-run" and r["needs_attention"] is True
    home = client().get("/api/home", params={"as": "release"}).json()
    assert next(c for c in home["cards"] if c["label"] == "GO")["value"] == "0"
    w = next(x for x in home["work"] if x["agent"] == "itsm-agent")
    assert w["title"] == "Not cleared for release" and w["tone"] == "nogo" and w["action"]["tab"] == "evaluation"
    monkeypatch.setattr(agents, "standards_problem", lambda a: 1 / 0)                 # can't check: refuses
    assert client().get("/api/agents/itsm-agent").json()["row"]["gate_refuses"]


def test_read_asks_for_a_new_draft_when_a_connected_agents_code_moved_on():
    from types import SimpleNamespace
    drafted = {"package": {"commit": "76949e31228409cbc04c4e7abb2bc0e901af8aa7"}}
    moved = SimpleNamespace(extra={"connected": {"name": "desk"}}, ref="dad3a2008da13f9439af454b1a1522b69ba55e91")
    same = SimpleNamespace(extra={"connected": {"name": "desk"}}, ref="76949e31228409cbc04c4e7abb2bc0e901af8aa7")
    lab = SimpleNamespace(extra={}, ref="baseline/itsm-python-langgraph")
    assert setup_api.stale_draft(drafted, moved) == "The code changed since the draft (76949e3 → dad3a20)"
    assert setup_api.stale_draft(drafted, same) is None and setup_api.stale_draft(drafted, lab) is None
    assert setup_api.stale_draft({"package": {}}, moved) is None


def test_the_brief_is_confirmed_against_the_draft_not_the_plan_built_from_it(tmp_path, monkeypatch):
    """Found by the new-agent acceptance test (16 Nov): a connected agent's plan keeps the draft's id, so
    adopting a standard or adding a check made "the newest *-discovered package" the plan, and the
    brief's "Looks right" went stale."""
    import json
    monkeypatch.setattr(store, "PACKAGES", tmp_path)
    (tmp_path / "desk").mkdir()
    (tmp_path / "desk" / "package.draft.json").write_text(json.dumps({"package": {"id": "desk-discovered", "version": "0.1.1"}}))

    class Conn:
        def execute(self, *_):
            return type("Rows", (), {"fetchone": lambda _: ({"package": {"id": "desk-discovered", "version": "0.5.0"}},)})()
    assert store.drafted_package(Conn(), "desk")["package"]["version"] == "0.1.1"
    assert store.drafted_package(Conn(), "other")["package"]["version"] == "0.5.0"     # no draft file: the newest in the store
    assert store.drafted_package(Conn(), "../etc")["package"]["version"] == "0.5.0"    # never a path outside packages/


def test_the_pm_home_shows_what_production_taught_us(env, monkeypatch):
    """Found by the new-agent acceptance test (16 Nov): production issues were only on the agent's Improve tab,
    while the lens has the PM see "what production taught us" at a glance."""
    from types import SimpleNamespace
    from evalgo.web import home_api
    store.ingest_all()
    issue = SimpleNamespace(id=19, title="Says it escalated without opening a ticket", blocking=False, source="production")
    monkeypatch.setattr(home_api, "_critical_findings", lambda severity="critical": {"itsm-agent": [issue]})
    work = client().get("/api/home", params={"as": "pm"}).json()["work"]
    item = next(w for w in work if w["agent"] == "itsm-agent" and "production issue" in w["title"])
    assert item["action"] == {**item["action"], "to": "agent", "tab": "improve"} and item["detail"] == issue.title
