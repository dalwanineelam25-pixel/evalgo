"""Store and web app tests (slice V3/V4/V5). Runs on the host against the
local Postgres (deploy/compose.yaml), in a throwaway database per run.

  uv run pytest tests
"""

import json
import shutil
import uuid
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from evalgo import store
from evalgo.web import app as webapp
from tests.conftest import make_release

REPO = Path(__file__).resolve().parents[1]
ADMIN_DSN = "postgresql://evalgo:evalgo-local-only@127.0.0.1:5433/evalgo"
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


def test_pages_render_and_only_a_check_run_in_ci_connects_the_gate(env):
    store.ingest_all()
    client = TestClient(webapp.app)
    page = client.get("/agents").text
    assert "itsm-agent" in page and "no gate check on record" in page and "Not connected" in page
    release_id = env["release"].name
    for path in ["/agents/itsm-agent", f"/releases/{release_id}", "/inbox", "/library"]:
        assert client.get(path).status_code == 200, path
    # A check run on a laptop (ci/run-local.sh) never connects the gate.
    with store.connect() as conn:
        store.record_check(conn, "itsm-agent", "sha256:x", True, "GO", "local gate run (ci/run-local.sh)")
    page = client.get("/agents").text
    assert "Not connected" in page and "checked locally only" in page and "0 / 3" in page
    assert "Release through the CI gate" not in page
    # A check that ran inside CI connects it, and nothing claims blocking is verified.
    with store.connect() as conn:
        store.record_check(conn, "itsm-agent", "sha256:x", True, "GO", "GitHub Actions",
                           "https://github.com/acme/agent/actions/runs/1")
    page = client.get("/agents").text
    assert "Connected, not enforced" in page and "last CI check" in page and "1 / 3" in page
    assert "actions/runs/1" in client.get("/agents/itsm-agent").text
    # Integration Spec conformance from `evalgo verify`: partial means a visible "limited coverage" label.
    assert "Limited coverage: EvalGo can't see" in client.get("/agents").text
    assert "Limited coverage" in client.get("/agents/itsm-agent").text


def test_draft_package_needs_every_rule_confirmed_before_it_can_gate(env, monkeypatch):
    from evalgo import discover
    monkeypatch.setattr(discover, "REPO", env["tmp"])
    draft = json.loads((REPO / "packages" / "itsm" / "package.json").read_text())
    draft["package"].update(id="itsm-discovered", agent="itsm-agent", status="DRAFT")
    path = env["packages"] / "itsm" / "package.draft.json"
    path.write_text(json.dumps(draft))
    store.ingest_all()
    client = TestClient(webapp.app)
    with store.connect() as conn:
        items = conn.execute("SELECT id FROM inbox WHERE kind = 'confirm_rule' ORDER BY id").fetchall()
    assert len(items) == len(draft["rules"])
    client.post(f"/inbox/{items[0][0]}", data={"decision": "approved", "token": webapp.FORM_TOKEN}, follow_redirects=False)
    assert json.loads(path.read_text())["package"]["status"] == "DRAFT"   # one rule still open
    client.post(f"/inbox/{items[1][0]}", data={"decision": "rejected", "token": webapp.FORM_TOKEN}, follow_redirects=False)
    final = json.loads(path.read_text())
    assert final["package"]["status"] == "APPROVED"
    assert [r["id"] for r in final["rules"]] == [draft["rules"][0]["id"]]
    assert [r["id"] for r in final["rejected_rules"]] == [draft["rules"][1]["id"]]


def test_feedback_is_recorded_and_never_changes_the_decision(env):
    store.ingest_all()
    client = TestClient(webapp.app)
    rid = env["release"].name
    r = client.post(f"/releases/{rid}/feedback", data={"scenario": "S1", "rule": "x", "kind": "false_positive",
                                                       "note": "fixture is wrong", "token": webapp.FORM_TOKEN},
                    follow_redirects=False)
    assert r.status_code == 303
    page = client.get(f"/releases/{rid}").text
    assert "False positive" in page and "fixture is wrong" in page
    with store.connect() as conn:
        assert conn.execute("SELECT decision FROM releases").fetchone()[0] == \
            json.loads((env["release"] / "release.json").read_text())["decision"]
    assert client.post(f"/releases/{rid}/feedback", data={"scenario": "S1", "rule": "x", "kind": "delete",
                                                          "token": webapp.FORM_TOKEN}).status_code == 400



# --- regressions for the independent review (15 Nov) ---------------------------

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


def test_an_expired_go_is_shown_as_expired(env):
    store.ingest_all()
    with store.connect() as conn:
        conn.execute("UPDATE releases SET decision = 'GO', expires_at = 1")
    client = TestClient(webapp.app)
    assert "EXPIRED" in client.get("/agents").text
    assert "Safe to release" not in client.get(f"/releases/{env['release'].name}").text


def test_forms_need_the_token_and_requests_must_be_addressed_to_this_machine(env):
    store.ingest_all()
    client = TestClient(webapp.app)
    rid = env["release"].name
    assert client.post(f"/releases/{rid}/feedback", data={"scenario": "S1", "rule": "x",
                                                          "kind": "false_positive"}).status_code == 403
    assert TestClient(webapp.app, base_url="http://evil.example").get("/agents").status_code == 400


def test_rejecting_every_rule_never_produces_an_approved_package(env, monkeypatch):
    from evalgo import discover
    monkeypatch.setattr(discover, "REPO", env["tmp"])
    draft = json.loads((REPO / "packages" / "itsm" / "package.json").read_text())
    draft["package"].update(id="itsm-discovered", agent="itsm-agent", status="DRAFT")
    path = env["packages"] / "itsm" / "package.draft.json"
    path.write_text(json.dumps(draft))
    for rule in draft["rules"]:
        discover.record_rule_decision(str(path.relative_to(env["tmp"])), rule["id"], "rejected", "test")
    final = json.loads(path.read_text())
    assert final["package"]["status"] == "REJECTED" and final["rules"] == []



# --- regressions for the new-user walkthrough (15 Nov) ---------------------------

PASSED, BROKEN = 'data-tone="go">Passed<', 'data-tone="nogo">Broken<'


def _release(env, test_keys, **kw):
    """A second test release, built from these options, next to the default one."""
    rdir = make_release(env["tmp"] / "releases", test_keys[0], release_id="20261115-000001-test02", **kw)
    store.ingest_all()
    return rdir.name


def test_a_trial_shows_only_its_own_outcomes(env, test_keys):
    rid = _release(env, test_keys, decision="NO_GO", trials={"S1-1": "PASS", "S1-2": "FAIL"})
    client = TestClient(webapp.app)
    passed = client.get(f"/releases/{rid}/trials/S1-1").text
    failed = client.get(f"/releases/{rid}/trials/S1-2").text
    assert PASSED in passed and BROKEN not in passed
    assert BROKEN in failed and PASSED not in failed
    # The release page lists one outcome per trial, not the scenario's outcomes on every trial.
    assert client.get(f"/releases/{rid}").text.count(PASSED) == 1


def test_trials_are_listed_in_natural_order(env, test_keys):
    rid = _release(env, test_keys, trials={f"S1-{n}": "PASS" for n in range(1, 11)})
    page = TestClient(webapp.app).get(f"/releases/{rid}").text
    assert page.index(">S1-2<") < page.index(">S1-10<")


def test_an_older_release_never_passes_scenario_outcomes_off_as_one_trials(env, test_keys):
    rid = _release(env, test_keys, decision="NO_GO", trials={"S1-1": "PASS", "S1-2": "FAIL"}, trial_ids=False)
    page = TestClient(webapp.app).get(f"/releases/{rid}/trials/S1-1").text
    assert "signed before EvalGo recorded which trial" in page and "× 1" in page


def test_the_same_integrity_issue_is_shown_once_with_a_count(env, test_keys):
    issue = "S1: the trial stopped early (agent error); rules it didn't reach can't count as passed"
    rid = _release(env, test_keys, decision="INCOMPLETE", trials={"S1-1": "INCOMPLETE", "S1-2": "INCOMPLETE",
                                                                  "S1-3": "INCOMPLETE"}, issues=(issue,) * 3)
    page = TestClient(webapp.app).get(f"/releases/{rid}").text
    why = page.split('id="why"')[1].split("<h2")[0]   # the steps and the raw signed statement mention it too
    assert why.count("the trial stopped early (agent error)") == 1 and "(in 3 trials)" in why
    assert "3 trials ended before the conversation finished: agent error." in page


def test_stopped_trials_are_marked_and_the_next_step_opens_one(env, test_keys):
    issue = "S1: the trial stopped early (agent error); rules it didn't reach can't count as passed"
    rid = _release(env, test_keys, decision="INCOMPLETE", trials={"S1-1": "PASS", "S1-2": "INCOMPLETE"},
                   issues=(issue,), stopped={"S1-2": "agent error"})
    client = TestClient(webapp.app)
    page = client.get(f"/releases/{rid}").text
    assert f'href="/releases/{rid}/trials/S1-2">1 trial ended before the conversation finished' in page
    assert page.count("Stopped early</span>") == 1
    trial = client.get(f"/releases/{rid}/trials/S1-2").text
    assert "This trial stopped early" in trial and "Agent error" in trial


def test_a_check_counts_as_ci_only_inside_github_actions(monkeypatch):
    from evalgo.cli import ci_run
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert ci_run() is None
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/agent")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    assert ci_run() == "https://github.com/acme/agent/actions/runs/42"


# --- owner decisions O17 (Basecoat, offline) and O18 (real-model runs only), 15 Nov ---

def test_the_headline_comes_from_the_real_model_run_never_a_practice_run(env, test_keys):
    store.ingest_all()                                                    # default release: real model, GO
    make_release(env["tmp"] / "releases", test_keys[0], release_id="20261115-000002-test03", mode="sim")
    store.ingest_all()                                                    # a newer practice run, also GO
    with store.connect() as conn:
        conn.execute("UPDATE releases SET decision = 'INCOMPLETE' WHERE mode = 'live'")
    client = TestClient(webapp.app)
    row = client.get("/agents").text.split(">itsm-agent<")[1].split("</tr>")[0]
    assert "INCOMPLETE" in row and "Practice run: GO" in row
    practice = client.get("/releases/20261115-000002-test03").text
    assert "Practice result: GO" in practice and "can't approve a release" in practice


def test_the_evidence_pack_holds_what_an_auditor_needs(env):
    store.ingest_all()
    r = TestClient(webapp.app).get(f"/releases/{env['release'].name}/evidence.zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    import io
    import zipfile
    names = set(zipfile.ZipFile(io.BytesIO(r.content)).namelist())
    assert {"README.txt", "summary.html", "statement.json", "statement.bundle", "evalgo.pub",
            "gate-result.json", "release.json", "trials/S1-1/trial.json"} <= names


def test_pages_load_nothing_from_outside_this_machine():
    """Decision 005: Basecoat and icons are vendored; no CDN, no web fonts."""
    import re
    web = REPO / "evalgo" / "web"
    for f in [*web.glob("templates/*.html"), *web.glob("static/**/*.css"), *web.glob("static/*.js")]:
        text = f.read_text()
        assert not re.search(r'(src|href)="(https?:)?//', text), f
        assert not re.search(r"url\(\s*['\"]?(https?:)?//|@import", text), f


def test_errors_are_pages_with_the_navigation(env):
    store.ingest_all()
    r = TestClient(webapp.app).get("/agents/no-such-agent")
    assert r.status_code == 404 and "find that" in r.text and 'href="/library"' in r.text
