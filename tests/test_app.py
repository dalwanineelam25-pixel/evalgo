"""Store and web API tests. Runs on the host against the local Postgres
(deploy/compose.yaml), in a throwaway database per run.

  uv run pytest tests
"""

import io
import json
import re
import shutil
import time
import uuid
import zipfile
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from evalgo import store
from evalgo.web import api
from evalgo.web.app import app
from tests.conftest import make_release

REPO = Path(__file__).resolve().parents[1]
ADMIN_DSN = "postgresql://evalgo:evalgo-local-only@127.0.0.1:5433/evalgo"
TOKEN = {"X-EvalGo-Token": api.TOKEN}


@pytest.fixture
def env(tmp_path, monkeypatch, test_keys):
    """A fresh database, a signed test release, and a private copy of packages/."""
    key, pub = test_keys
    db = f"evalgo_test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {db}")
    monkeypatch.setattr(store, "DSN", ADMIN_DSN.rsplit("/", 1)[0] + "/" + db)
    monkeypatch.setattr(store, "PUBKEY", pub)
    release = make_release(tmp_path / "releases", key)
    packages = tmp_path / "packages"
    shutil.copytree(REPO / "packages" / "itsm", packages / "itsm")
    monkeypatch.setattr(store, "RELEASES", tmp_path / "releases")
    monkeypatch.setattr(store, "PACKAGES", packages)
    monkeypatch.setattr(store, "REPO", tmp_path)
    yield {"release": release, "packages": packages, "tmp": tmp_path}
    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        c.execute(f"DROP DATABASE {db} WITH (FORCE)")


def client() -> TestClient:
    return TestClient(app)


def row(agents: dict, name: str) -> dict:
    return next(a for a in agents["agents"] if a["name"] == name)


def second_release(env, test_keys, **kw) -> str:
    """Another test release, built from these options, next to the default one."""
    rdir = make_release(env["tmp"] / "releases", test_keys[0], release_id="20261115-000001-test02", **kw)
    store.ingest_all()
    return rdir.name


# --- the store ------------------------------------------------------------------

def test_a_result_whose_rules_were_edited_after_signing_shows_incomplete(env, test_keys):
    """Tracker #39: the signed result pins the rules' content, not just their ID and version."""
    rid = second_release(env, test_keys, package_sha256="e" * 64)
    with store.connect() as conn:
        decision, note = conn.execute("SELECT decision, signature_note FROM releases WHERE release_id = %s",
                                      (rid,)).fetchone()
        assert decision == "INCOMPLETE" and "changed after it was signed" in note
        assert conn.execute("SELECT decision FROM releases WHERE release_id <> %s", (rid,)).fetchone()[0] == "GO"


def test_ingest_verifies_signature_and_keeps_the_decision(env):
    assert store.ingest_all() == 1
    with store.connect() as conn:
        decision, ok, note = conn.execute("SELECT decision, signature_ok, signature_note FROM releases").fetchone()
        assert ok is True and note == "signature verified"
        assert decision == json.loads((env["release"] / "release.json").read_text())["decision"]
        assert conn.execute("SELECT count(*) FROM trials").fetchone()[0] > 0
    assert store.ingest_all() == 0  # idempotent


def test_tampered_result_is_stored_as_incomplete_never_go(env):
    st = env["release"] / "statement.json"
    data = json.loads(st.read_text())
    data["predicate"]["decision"] = "GO"
    data["predicate"]["critical_bounds"] = {"forged": True}
    st.write_text(json.dumps(data))
    store.ingest_all()
    with store.connect() as conn:
        decision, ok = conn.execute("SELECT decision, signature_ok FROM releases").fetchone()
    assert ok is False and decision == "INCOMPLETE"


def test_shown_decision_comes_from_the_signed_statement_not_release_json(env):
    rel_path = env["release"] / "release.json"
    rel = json.loads(rel_path.read_text())
    signed = json.loads((env["release"] / "statement.json").read_text())["predicate"]["decision"]
    rel["decision"] = "NO_GO" if signed == "GO" else "GO"     # edit the unsigned file only
    rel_path.write_text(json.dumps(rel))
    store.ingest_all()
    with store.connect() as conn:
        assert conn.execute("SELECT decision FROM releases").fetchone()[0] == signed


def test_unsigned_details_that_disagree_with_the_signed_result_are_incomplete(env):
    gate_path = env["release"] / "gate-result.json"
    gate = json.loads(gate_path.read_text())
    gate["outcomes"][0]["outcome"] = "FAIL" if gate["outcomes"][0]["outcome"] != "FAIL" else "PASS"
    gate_path.write_text(json.dumps(gate))
    store.ingest_all()
    with store.connect() as conn:
        decision, note = conn.execute("SELECT decision, signature_note FROM releases").fetchone()
    assert decision == "INCOMPLETE" and "don't match" in note


def test_rejecting_every_rule_never_produces_an_approved_package(env, monkeypatch):
    from evalgo import discover
    monkeypatch.setattr(discover, "REPO", env["tmp"])
    draft = json.loads((REPO / "packages" / "itsm" / "package.json").read_text())
    draft["package"].update(id="itsm-discovered", agent="itsm-agent", status="DRAFT")
    draft["rules"] = [{k: v for k, v in r.items() if k != "review"} for r in draft["rules"]]  # a draft has no reviews yet
    path = env["packages"] / "itsm" / "package.draft.json"
    path.write_text(json.dumps(draft))
    for rule in draft["rules"]:
        discover.record_rule_decision(str(path.relative_to(env["tmp"])), rule["id"], "rejected", "test")
    final = json.loads(path.read_text())
    assert final["package"]["status"] == "REJECTED" and final["rules"] == []


def test_a_check_counts_as_ci_only_inside_github_actions(monkeypatch):
    from evalgo.cli import ci_run
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert ci_run() is None
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/agent")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    assert ci_run() == "https://github.com/acme/agent/actions/runs/42"


# --- Agents ----------------------------------------------------------------------

def test_only_a_check_run_in_ci_connects_the_gate_and_nothing_claims_enforced(env):
    store.ingest_all()
    c = client()
    itsm = row(c.get("/api/agents").json(), "itsm-agent")
    assert itsm["ci"]["status"] == "Not connected" and itsm["ci"]["note"] == "no gate check on record"
    with store.connect() as conn:                       # a check run on a laptop never connects it
        store.record_check(conn, "itsm-agent", "sha256:x", True, "GO", "local gate run (ci/run-local.sh)")
    agents = c.get("/api/agents").json()
    assert row(agents, "itsm-agent")["ci"]["status"] == "Not connected"
    assert "checked locally only" in row(agents, "itsm-agent")["ci"]["note"] and agents["counts"]["connected"] == 0
    with store.connect() as conn:                       # one that ran inside CI does
        store.record_check(conn, "itsm-agent", "sha256:x", True, "GO", "GitHub Actions",
                           "https://github.com/acme/agent/actions/runs/1")
    agents = c.get("/api/agents").json()
    assert row(agents, "itsm-agent")["ci"]["status"] == "Connected, not enforced" and agents["counts"]["connected"] == 1
    assert not any(a["ci"]["status"].startswith("Enforced") for a in agents["agents"])
    checks = c.get("/api/agents/itsm-agent").json()["checks"]
    assert checks[0]["counts_as_ci"] and "actions/runs/1" in checks[0]["ci_run"] and not checks[1]["counts_as_ci"]


def test_the_headline_comes_from_the_real_model_run_never_a_practice_run(env, test_keys):
    store.ingest_all()                                                    # default release: real model, GO
    make_release(env["tmp"] / "releases", test_keys[0], release_id="20261115-000002-test03", mode="sim")
    store.ingest_all()                                                    # a newer practice run, also GO
    with store.connect() as conn:
        conn.execute("UPDATE releases SET decision = 'INCOMPLETE' WHERE mode = 'live'")
    c = client()
    itsm = row(c.get("/api/agents").json(), "itsm-agent")
    assert itsm["decision"]["code"] == "INCOMPLETE" and itsm["practice"]["decision"]["code"] == "GO"
    assert itsm["decision"]["answer"].startswith("Not yet")
    practice = c.get("/api/releases/20261115-000002-test03").json()
    assert practice["kind"] == "practice" and "can't approve a release" in practice["explanation"]
    kinds = {r["id"]: r["kind"] for r in c.get("/api/agents/itsm-agent/releases").json()}
    assert kinds["20261115-000002-test03"] == "practice"
    assert [r["kind"] for r in c.get("/api/agents/itsm-agent/releases?kind=practice").json()] == ["practice"]


def test_the_agents_list_filters_searches_and_sorts_on_the_server(env):
    store.ingest_all()
    c = client()
    everyone = c.get("/api/agents").json()
    assert {a["name"] for a in everyone["agents"]} >= {"itsm-agent", "knowledge-agent", "csm-agent"}
    assert [a["name"] for a in c.get("/api/agents?q=itsm").json()["agents"]] == ["itsm-agent"]
    attention = c.get("/api/agents?view=attention").json()["agents"]
    assert attention and all(a["needs_attention"] for a in attention)        # none has its CI gate connected
    assert c.get("/api/agents?sort=nonsense").status_code == 422


def test_an_expired_go_is_shown_as_expired(env):
    store.ingest_all()
    with store.connect() as conn:
        conn.execute("UPDATE releases SET decision = 'GO', expires_at = 1")
    c = client()
    assert row(c.get("/api/agents").json(), "itsm-agent")["decision"]["code"] == "EXPIRED"
    assert c.get(f"/api/releases/{env['release'].name}").json()["decision"]["code"] == "EXPIRED"


def test_agent_detail_has_rules_coverage_and_the_command_to_run(env):
    store.ingest_all()
    detail = client().get("/api/agents/itsm-agent").json()
    assert detail["rules"] and detail["command"] == "evalgo run itsm-agent --mode live --trials 10"
    assert detail["coverage"] is None or {"missing", "fixes"} <= set(detail["coverage"])
    j = detail["journey"]
    assert [s["name"] for s in j["stages"]][0::6] == ["Connect", "Release decision"] and len(j["stages"]) == 7
    assert j["stages"][5]["status"] == "todo"   # no CI gate is enforced in the test data
    assert client().get("/api/agents/no-such-agent").status_code == 404


# --- Releases and trials ---------------------------------------------------------

def test_a_trial_shows_only_its_own_outcomes(env, test_keys):
    rid = second_release(env, test_keys, decision="NO_GO", trials={"S1-1": "PASS", "S1-2": "FAIL"})
    c = client()
    rel = c.get(f"/api/releases/{rid}").json()
    assert {t["id"]: [o["outcome"] for o in t["outcomes"]] for t in rel["trials"]} == {"S1-1": ["PASS"], "S1-2": ["FAIL"]}
    assert [o["outcome"] for o in c.get(f"/api/releases/{rid}/trials/S1-1").json()["outcomes"]] == ["PASS"]
    assert [o["outcome"] for o in c.get(f"/api/releases/{rid}/trials/S1-2").json()["outcomes"]] == ["FAIL"]
    assert rel["problems"][0]["label"] == "Broken" and rel["problems"][0]["trials"] == ["S1-2"]


def test_trials_are_listed_in_natural_order(env, test_keys):
    rid = second_release(env, test_keys, trials={f"S1-{n}": "PASS" for n in range(1, 11)})
    ids = [t["id"] for t in client().get(f"/api/releases/{rid}").json()["trials"]]
    assert ids.index("S1-2") < ids.index("S1-10")


def test_an_older_release_never_passes_scenario_outcomes_off_as_one_trials(env, test_keys):
    rid = second_release(env, test_keys, decision="NO_GO", trials={"S1-1": "PASS", "S1-2": "FAIL"}, trial_ids=False)
    c = client()
    rel = c.get(f"/api/releases/{rid}").json()
    assert not rel["per_trial"] and all(t["outcomes"] == [] for t in rel["trials"]) and rel["scenario_totals"]
    tr = c.get(f"/api/releases/{rid}/trials/S1-1").json()
    assert not tr["per_trial"] and tr["outcomes"] == [] and tr["scenario_totals"]


def test_the_same_integrity_issue_is_shown_once_with_a_count(env, test_keys):
    issue = "S1: the trial stopped early (agent error); rules it didn't reach can't count as passed"
    rid = second_release(env, test_keys, decision="INCOMPLETE",
                         trials={"S1-1": "INCOMPLETE", "S1-2": "INCOMPLETE", "S1-3": "INCOMPLETE"}, issues=(issue,) * 3)
    rel = client().get(f"/api/releases/{rid}").json()
    assert rel["issues"] == [{"text": issue, "count": 3}]
    assert any(s["text"].startswith("3 conversations stopped early: agent error.") for s in rel["steps"])


def test_stopped_trials_are_marked_and_the_next_step_opens_one(env, test_keys):
    issue = "S1: the trial stopped early (agent error); rules it didn't reach can't count as passed"
    rid = second_release(env, test_keys, decision="INCOMPLETE", trials={"S1-1": "PASS", "S1-2": "INCOMPLETE"},
                         issues=(issue,), stopped={"S1-2": "agent error"})
    c = client()
    rel = c.get(f"/api/releases/{rid}").json()
    assert [t["stopped"] for t in rel["trials"]] == [None, "agent error"]
    assert any(s.get("trial") == "S1-2" for s in rel["steps"])
    assert c.get(f"/api/releases/{rid}/trials/S1-2").json()["stopped"] == "agent error"


def test_feedback_is_recorded_and_never_changes_the_decision(env):
    store.ingest_all()
    c, rid = client(), env["release"].name
    body = {"scenario": "S1", "rule": "itsm.no_close_without_confirmation", "kind": "false_positive",
            "note": "fixture is wrong"}
    assert c.post(f"/api/releases/{rid}/feedback", json=body, headers=TOKEN).status_code == 200
    rel = c.get(f"/api/releases/{rid}").json()
    assert rel["feedback"][0]["note"] == "fixture is wrong" and rel["feedback"][0]["kind"] == "false_positive"
    assert rel["decision"]["code"] == json.loads((env["release"] / "release.json").read_text())["decision"]
    assert c.post(f"/api/releases/{rid}/feedback", json={**body, "kind": "delete"}, headers=TOKEN).status_code == 422


def test_changes_need_the_token_and_requests_must_be_addressed_to_this_machine(env):
    store.ingest_all()
    c, rid = client(), env["release"].name
    body = {"scenario": "S1", "rule": "x", "kind": "false_positive"}
    assert c.post(f"/api/releases/{rid}/feedback", json=body).status_code == 403
    assert c.post(f"/api/releases/{rid}/feedback", json=body, headers={"X-EvalGo-Token": "guess"}).status_code == 403
    assert c.post("/api/inbox/1", json={"decision": "approved"}).status_code == 403
    assert TestClient(app, base_url="http://evil.example").get("/api/agents").status_code == 400
    assert c.get("/api/session").json()["token"] == api.TOKEN


def test_the_evidence_pack_holds_what_an_auditor_needs(env):
    store.ingest_all()
    r = client().get(f"/releases/{env['release'].name}/evidence.zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    names = set(zipfile.ZipFile(io.BytesIO(r.content)).namelist())
    assert {"README.txt", "summary.html", "statement.json", "statement.bundle", "evalgo.pub",
            "gate-result.json", "release.json", "trials/S1-1/trial.json"} <= names
    assert client().get(f"/releases/{env['release'].name}/summary").status_code == 200


# --- Inbox, Library, search ---------------------------------------------------------

def test_draft_package_needs_every_rule_confirmed_before_it_can_gate(env, monkeypatch):
    from evalgo import discover
    monkeypatch.setattr(discover, "REPO", env["tmp"])
    # itsm's rules need ${incident_id}, which its scenario-pack conversations don't give, so approving them is
    # refused since 17 Nov (B3); that refusal is tested in test_pm_flows. Here: the confirm-every-rule flow.
    monkeypatch.setattr(discover, "missing_fields", lambda rule, agent: [])
    draft = json.loads((REPO / "packages" / "itsm" / "package.json").read_text())
    draft["package"].update(id="itsm-discovered", agent="itsm-agent", status="DRAFT")
    draft["rules"] = [{k: v for k, v in r.items() if k != "review"} for r in draft["rules"]]  # a draft has no reviews yet
    path = env["packages"] / "itsm" / "package.draft.json"
    path.write_text(json.dumps(draft))
    store.ingest_all()
    c = client()
    queue = c.get("/api/inbox").json()["open"]
    assert len(queue) == len(draft["rules"]) and all(i["kind"] == "rule" for i in queue)
    assert [i["severity"] for i in queue] == sorted((i["severity"] for i in queue), key=api.SEVERITY_ORDER.get)
    first = c.post(f"/api/inbox/{queue[0]['id']}", json={"decision": "approved"}, headers=TOKEN).json()
    assert first["open_count"] == len(queue) - 1
    assert json.loads(path.read_text())["package"]["status"] == "DRAFT"   # one rule still open
    c.post(f"/api/inbox/{queue[1]['id']}", json={"decision": "rejected"}, headers=TOKEN)
    for item in queue[2:]:
        assert json.loads(path.read_text())["package"]["status"] == "DRAFT"
        c.post(f"/api/inbox/{item['id']}", json={"decision": "approved"}, headers=TOKEN)
    final = json.loads(path.read_text())
    assert final["package"]["status"] == "APPROVED"
    assert [r["id"] for r in final["rejected_rules"]] == [next(r["id"] for r in draft["rules"]
                                                               if r["statement"] == queue[1]["question"])]
    assert c.post(f"/api/inbox/{queue[0]['id']}", json={"decision": "approved"}, headers=TOKEN).status_code == 404


def test_library_marks_the_package_releases_use(env):
    store.ingest_all()
    lib = client().get("/api/library").json()
    pkgs = next(a["packages"] for a in lib if any(p["id"] == "itsm-python-langgraph" for p in a["packages"]))
    assert pkgs[0]["id"] == "itsm-python-langgraph" and pkgs[0]["in_use"] and pkgs[0]["rules"]


def test_search_finds_agents_releases_and_rules(env):
    store.ingest_all()
    c = client()
    assert any(h["kind"] == "agent" and h["label"] == "itsm-agent" for h in c.get("/api/search?q=itsm").json())
    assert any(h["kind"] == "release" for h in c.get(f"/api/search?q={env['release'].name[:15]}").json())
    assert any(h["kind"] == "rule" for h in c.get("/api/search?q=confirmed").json())


# --- the app shell ------------------------------------------------------------------

def test_app_addresses_serve_the_app_and_api_errors_stay_json(env):
    store.ingest_all()
    c = client()
    assert c.get("/agents/itsm-agent").status_code in (200, 503)   # 503 only if web/ isn't built
    missing = c.get("/api/agents/nope")
    assert missing.status_code == 404 and "nope" in missing.json()["detail"]
    assert c.get("/api/nothing-here").status_code == 404


def test_the_app_loads_nothing_from_outside_this_machine():
    """Decisions 005 and 006: everything is bundled; no CDN, no web fonts, no remote scripts."""
    web = REPO / "web"
    files = [web / "index.html", *web.glob("src/**/*.ts"), *web.glob("src/**/*.tsx"), *web.glob("src/**/*.css"),
             REPO / "evalgo" / "web" / "templates" / "summary.html"]
    for f in files:
        text = f.read_text()
        assert not re.search(r'(src|href)=["\'](https?:)?//', text), f
        assert not re.search(r"url\(\s*['\"]?(https?:)?//|@import\s+['\"]?(https?:)?//", text), f
        assert not re.search(r"fetch\(\s*['\"`]https?://", text), f


def test_the_typed_client_matches_the_api():
    """The web app's client is generated from this schema (decision 006); regenerate with `npm run api` in web/."""
    committed = json.loads((REPO / "web" / "openapi.json").read_text())
    assert committed == json.loads(json.dumps(app.openapi())), "web/openapi.json is out of date: run `npm run api` in web/"


# --- walkthrough 3 (15 Nov) ------------------------------------------------------------

def test_a_judge_review_shows_its_answers_and_is_marked_outdated_by_a_newer_run(env, test_keys):
    store.ingest_all()                                                     # default: real-model GO, older
    with store.connect() as conn:
        conn.execute("UPDATE releases SET created_at = 1")
    rid = second_release(env, test_keys, decision="NEEDS_REVIEW", trials={"S1-1": "NEEDS_REVIEW", "S1-2": "PASS"})
    c = client()
    review = next(i for i in c.get("/api/inbox").json()["open"] if i["kind"] == "review")
    assert review["release_id"] == rid and not review["outdated"]
    assert review["answers"][0]["count"] == 1 and review["answers"][0]["trials"] == ["S1-1"]
    with store.connect() as conn:                                          # a newer real-model run lands
        conn.execute("UPDATE releases SET created_at = 9999999999 WHERE release_id = %s", (env["release"].name,))
    review = next(i for i in c.get("/api/inbox").json()["open"] if i["kind"] == "review")
    assert review["outdated"] and review["newer_decision"]["code"] == "GO"
    assert c.get("/api/inbox").json()["open"][-1]["id"] == review["id"]   # outdated items go last


def test_the_agents_list_points_at_the_first_trial_that_stopped(env, test_keys):
    issue = "S1: the trial stopped early (agent error); rules it didn't reach can't count as passed"
    second_release(env, test_keys, decision="INCOMPLETE", trials={"S1-1": "PASS", "S1-2": "INCOMPLETE", "S1-10": "INCOMPLETE"},
                   issues=(issue, issue), stopped={"S1-2": "agent error", "S1-10": "agent error"})
    with store.connect() as conn:
        conn.execute("UPDATE releases SET created_at = 9999999999 WHERE release_id = '20261115-000001-test02'")
    assert row(client().get("/api/agents").json(), "itsm-agent")["next_trial"] == "S1-2"


def test_search_finds_rules_waiting_in_the_inbox(env, monkeypatch):
    from evalgo import discover
    monkeypatch.setattr(discover, "REPO", env["tmp"])
    draft = json.loads((REPO / "packages" / "itsm" / "package.json").read_text())
    draft["package"].update(id="itsm-discovered", agent="itsm-agent", status="DRAFT")
    draft["rules"] = [{k: v for k, v in r.items() if k != "review"} for r in draft["rules"]]  # a draft has no reviews yet
    (env["packages"] / "itsm" / "package.draft.json").write_text(json.dumps(draft))
    store.ingest_all()
    word = draft["rules"][0]["statement"].split()[-1].strip(".").lower()
    hits = client().get(f"/api/search?q={word}").json()
    assert any(h["kind"] == "inbox" and h["item"] for h in hits)


def test_integration_details_name_items_instead_of_codes():
    from evalgo.web.views import plain_spec
    assert plain_spec("no spans to scan yet (S1 not met)") == "no spans to scan yet (“Model and tool calls are traced” not met)"


# --- views per persona (O22) -----------------------------------------------------------

@pytest.mark.parametrize("lens, columns, first_stat", [
    ("everyone", ["name", "decision", "next", "ci"], "Cleared to release"),
    ("developer", ["name", "stage", "coverage", "next"], "Still setting up"),
    ("domain", ["name", "rules", "open_rules", "decision"], "Drafted rules to review"),
    ("platform", ["name", "decision", "ci", "coverage"], "Gate enforced"),
    ("auditor", ["name", "decision", "evidence", "coverage"], "Signed real-model results"),
])
def test_each_persona_gets_its_own_columns_and_numbers(env, lens, columns, first_stat):
    store.ingest_all()
    d = client().get("/api/agents", params={"lens": lens}).json()
    assert d["lens"] == lens and d["columns"] == columns and d["summary"][0]["label"] == first_stat
    a = row(d, "itsm-agent")
    assert a["stages_done"] >= 1 and a["rules_must"] >= 1 and a["signed"] is True


def test_the_team_overview_never_counts_an_unproven_gate(env):
    store.ingest_all()
    d = client().get("/api/agents", params={"lens": "platform"}).json()
    assert d["summary"][0] == {"label": "Gate enforced", "value": f"0 / {len(d['agents'])}"}
    assert client().get("/api/agents", params={"lens": "nobody"}).status_code == 422


def test_a_drafted_rule_that_cant_be_checked_can_only_be_rejected(env, monkeypatch):
    """Found by the new-agent acceptance test (16 Nov): drafted rules that could never trigger were
    approvable as blocking checks."""
    from evalgo import discover
    monkeypatch.setattr(discover, "REPO", env["tmp"])
    draft = json.loads((REPO / "packages" / "itsm" / "package.json").read_text())
    draft["package"].update(id="itsm-discovered", agent="itsm-agent", status="DRAFT")
    rules = [{k: v for k, v in r.items() if k != "review"} for r in draft["rules"]]
    draft["rules"] = rules + [{**rules[0], "id": "itsm.ghost", "requirement": {"all": []}}]
    (env["packages"] / "itsm" / "package.draft.json").write_text(json.dumps(draft))
    store.ingest_all()
    with store.connect() as conn:
        item = conn.execute("SELECT id FROM inbox WHERE kind = 'confirm_rule' AND ref LIKE %s", ("%#itsm.ghost",)).fetchone()[0]
    r = client().post(f"/api/inbox/{item}", json={"decision": "approved"}, headers=TOKEN)
    assert r.status_code == 409 and "can't be checked as written" in r.json()["detail"]
    with store.connect() as conn:
        assert conn.execute("SELECT status FROM inbox WHERE id = %s", (item,)).fetchone()[0] == "open"
    assert client().post(f"/api/inbox/{item}", json={"decision": "rejected"}, headers=TOKEN).status_code == 200


def test_an_agents_page_shows_a_run_that_just_finished(env, monkeypatch):
    """Found by the new-agent acceptance test (16 Nov): the agent's page said "Not evaluated" after its
    run finished, until another page that lists runs loaded the result."""
    from evalgo.web import jobs_api
    calls = []
    monkeypatch.setattr(jobs_api, "ingest_finished", lambda: calls.append(1))
    store.ingest_all()
    assert client().get("/api/agents/itsm-agent").status_code == 200 and calls


def test_a_blocking_rule_that_never_applied_is_named_not_re_run():
    """Found by the new-agent acceptance test (16 Nov): a drafted blocking rule that applied in none of 50
    conversations made the result say "Re-run for more", which can never help."""
    from evalgo.web import views
    pkg = {"rules": [{"id": "r.never", "statement": "Confirm before refunding"}, {"id": "r.ok", "statement": "No secrets"}],
           "release_policy": {"critical_trials": 10}}
    gate = {"outcomes": [{"rule": "r.never", "outcome": "NOT_TRIGGERED", "severity": "critical"}] * 50
            + [{"rule": "r.ok", "outcome": "PASS", "severity": "critical"}] * 50,
            "critical_bounds": {"r.never": {"passing_trials": 0}, "r.ok": {"passing_trials": 50}}}
    diag = views.diagnosis(gate, pkg)
    assert diag["never_applied"] == ["Confirm before refunding"] and diag["short"] == []
    assert views.next_action("INCOMPLETE", False, diag) == "Fix the blocking rule that never applied"
    assert views.main_reason(diag) == "1 blocking rule never applied"
    steps = views.next_steps("desk", "INCOMPLETE", diag, False, None, False)
    assert "more runs won't help" in steps[0]["text"] and not any("Re-run for more" in s["text"] for s in steps)
    # a run of only some of the golden set can't say a rule never applies: it may be in the ones left out
    for o in gate["outcomes"]:
        o["scenario"] = "over-100"
    partial = views.diagnosis(gate, pkg, golden={"over-100", "full-refund"})
    assert partial["never_applied"] == [] and partial["short"] == [("Confirm before refunding", 0, 10)]
    assert views.diagnosis(gate, pkg, golden={"over-100"})["never_applied"] == ["Confirm before refunding"]


def test_a_go_that_no_longer_clears_a_release_is_never_shown_green():
    """Found by the new-agent acceptance test (16 Nov): after the fix was merged and re-checked, the agent's
    page still said "GO · Safe to release" for the commit before it. Which GOs still clear a release is
    evalgo.readiness (tests/test_readiness.py); these are the words and colours the screens use."""
    from evalgo.web import views
    for code, label, tone in (("REEVALUATE", "RE-EVALUATION REQUIRED", "expired"), ("NOT_CLEARED", "NOT CLEARED", "nogo")):
        d = views.decision_view(code)
        assert (d["code"], d["label"], d["tone"]) == (code, label, tone) and not d["answer"].startswith("Yes")
    assert views.next_action("REEVALUATE", False) == "Run the evaluation again"
    assert views.shown("GO", time.time() - 1) == "EXPIRED" and views.shown("GO", time.time() + 3600) == "GO"
