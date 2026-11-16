"""Step 2f, risk and org: the CISO, release owner and head of engineering homes show what needs
*them* (job cards R2, R3, R6, R7). Nothing here changes a decision: it only checks what the homes list."""

import time

import pytest
from psycopg.types.json import Jsonb

from evalgo import store, waivers
from evalgo.web import home_api, recent_jobs, traces_api
from tests.test_app import client, env  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    traces_api._SUMMARY.clear()
    monkeypatch.setattr(recent_jobs, "recent", lambda: [])


def home(persona: str) -> dict:
    return client().get("/api/home", params={"as": persona}).json()


def test_ciso_sees_who_misses_a_required_standard(env):
    store.ingest_all()
    d = home("ciso")
    assert [c["label"] for c in d["cards"]] == ["Gate enforced", "Missing a required standard", "Critical findings",
                                                "GO expiring in 3 days"]
    assert "standards" in d["columns"]
    missing = next(c for c in d["cards"] if c["label"] == "Missing a required standard")
    assert missing["value"] == str(sum(1 for a in d["agents"] if (a["required_missing"] or 0) > 0))
    filtered = client().get("/api/home", params={"as": "ciso", "filter": "required"}).json()
    assert all((a["required_missing"] or 0) > 0 for a in filtered["agents"])


def test_ciso_needs_you_lists_each_finding_once_and_no_unconnected_gates(env, monkeypatch):
    from types import SimpleNamespace

    from evalgo.web import production_api
    store.ingest_all()
    same = [SimpleNamespace(id=i, agent="itsm-agent", title="No secrets in telemetry", blocking=True, source="production",
                            simulated=True) for i in (1, 2)]
    monkeypatch.setattr(production_api, "open_findings", lambda severity=None, limit=50: same)
    work = home("ciso")["work"]
    assert sum(w["title"] == "No secrets in telemetry" for w in work) == 1
    assert not any(w["title"] == "Not connected" for w in work)      # the "Gate enforced" card counts those


def test_release_owner_queue_holds_their_decisions_only(env):
    store.ingest_all()
    with store.connect() as conn:
        waivers.ensure(conn)
        rid = conn.execute("SELECT release_id FROM releases WHERE agent = 'itsm-agent' LIMIT 1").fetchone()[0]
        conn.execute("INSERT INTO exceptions (kind, agent, release_id, rule, scenarios, reason, ticket, compensating_control, "
                     "expires_at, requested_by, requested_at) VALUES ('waiver','itsm-agent',%s,'r1',%s,'why','T-1','watch',%s,"
                     "'dev',%s)", (rid, Jsonb(["S1"]), time.time() + 86400, time.time()))
    work = home("release")["work"]
    asked = next(w for w in work if w["title"] == "Exception requested")
    assert asked["agent"] == "itsm-agent" and asked["action"]["release"] == rid and asked["tone"] == "review"
    assert not any(w["action"]["label"] == "Run evaluation" and w["title"] == "NOT EVALUATED" for w in work)


def test_head_of_engineering_sees_broken_or_silent_gates_not_every_unconnected_one(env, monkeypatch):
    store.ingest_all()
    real = home_api._extras

    def silent(conn, row):
        a = real(conn, row)
        if a.name == "itsm-agent":
            a.ci = a.ci.model_copy(update={"status": "Can't check", "plain": "EvalGo hasn't heard from GitHub", "tone": "wait"})
        return a
    monkeypatch.setattr(home_api, "_extras", silent)
    work = home("head_eng")["work"]
    assert [w["title"] for w in work if w["agent"] == "itsm-agent"][:1] == ["Can't check"]
    assert not any(w["title"] == "Not connected" for w in work)
