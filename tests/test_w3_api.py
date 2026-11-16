"""W3's endpoints on their own app (the shared app is assembled by every workstream):
reads work, changes need the page token's app-wide check and a role, holdout stays hidden."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from evalgo import auth
from evalgo.web import golden_api, judges_api, library_api
from tests.w3_helpers import AGENT, ticket_release, w3  # noqa: F401 - fixture


@pytest.fixture
def client(w3):
    app = FastAPI()
    for r in (library_api, judges_api, golden_api):
        app.include_router(r.router)
    return TestClient(app)


def as_role(monkeypatch, *roles):
    p = auth.Principal(name="someone", display="Someone", kind="account", bindings=frozenset((r, "org") for r in roles))
    monkeypatch.setattr(auth, "current", lambda: p)


def test_reading_the_library_and_a_plan(client):
    ticket_release()
    cat = client.get("/api/library/catalog").json()
    assert {c["kind"] for c in cat} == {"baseline", "capability", "domain", "judge", "scenarios", "release_policy"}
    plan = client.get(f"/api/agents/{AGENT}/plan").json()
    assert plan["valid"] and plan["proposals"][0]["label"] == "New required standard"
    imp = client.get(f"/api/agents/{AGENT}/plan/impact", params={"kind": "baseline", "id": "org-baseline", "version": "1.1.0"})
    assert imp.status_code == 200 and len(imp.json()["diff"]["added"]) == 3
    assert client.get("/api/library/objects/baseline/org-baseline/9.0.0").status_code == 404
    judges = client.get("/api/judges").json()
    assert {j["id"]: j["status"]["trusted"] for j in judges}["refund-promise"] is True


def test_adopting_and_drafting_through_the_api(client):
    ticket_release()
    r = client.post(f"/api/agents/{AGENT}/plan/adopt", json={"kind": "baseline", "id": "org-baseline", "version": "1.1.0"})
    assert r.status_code == 200 and r.json()["version"] == "0.2.0"
    r = client.post(f"/api/agents/{AGENT}/plan/remove", json={"rule": "org.no_secrets_in_replies"})
    assert r.status_code == 422 and "Required by organization" in r.json()["detail"]
    r = client.post(f"/api/agents/{AGENT}/checks/draft", json={"text": "Never promise a refund.", "source_kind": "chat"})
    assert r.status_code == 200 and r.json()[0]["shadow"]["counts"] == {"NOT_EVALUATED": 2}
    did = r.json()[0]["id"]
    r = client.post(f"/api/agents/{AGENT}/checks/drafts/{did}", json={"decision": "approved", "severity": "critical"})
    assert r.status_code == 422 and "rests on judge" in r.json()["detail"]
    r = client.post(f"/api/agents/{AGENT}/checks/drafts/{did}", json={"decision": "approved", "severity": "major"})
    assert r.status_code == 200 and not r.json()["drafts"]


def test_changes_need_the_right_role(client, monkeypatch):
    as_role(monkeypatch, "auditor")
    r = client.post(f"/api/agents/{AGENT}/plan/adopt", json={"kind": "baseline", "id": "org-baseline", "version": "1.1.0"})
    assert r.status_code == 403
    r = client.post(f"/api/agents/{AGENT}/plan/exceptions", json={"rule": "x", "reason": "y", "days": 3})
    assert r.status_code == 403
    assert client.post("/api/judges/refund-promise/revise").status_code == 403


def test_the_holdout_is_hidden_from_people_who_tune_the_agent(client, monkeypatch):
    client.post(f"/api/agents/{AGENT}/golden/decline/kind", json={"kind": "holdout", "reason": "keep back"})
    view = client.get(f"/api/agents/{AGENT}/golden").json()
    decline = next(c for c in view["cases"] if c["id"] == "decline")
    assert decline["hidden"] and decline["turns"] == [] and view["can_see_holdout"]
    as_role(monkeypatch, "developer")
    assert client.get(f"/api/agents/{AGENT}/golden").json()["can_see_holdout"] is False
    assert client.get(f"/api/agents/{AGENT}/golden/holdout/decline").status_code == 403
    assert client.get(f"/api/agents/{AGENT}/golden/holdout").status_code == 403
    r = client.post(f"/api/agents/{AGENT}/golden/decline/kind", json={"kind": "core", "reason": "peek"})
    assert r.status_code == 403
    as_role(monkeypatch, "evaluator")
    shown = client.get(f"/api/agents/{AGENT}/golden/holdout/decline", params={"purpose": "rotation"}).json()
    assert shown["turns"] and client.get(f"/api/agents/{AGENT}/golden/holdout/log").json()[0]["purpose"] == "rotation"


def test_coverage_and_judge_views(client):
    ticket_release()
    cov = client.get(f"/api/agents/{AGENT}/golden/coverage").json()
    assert cov["summary"]["covered"] >= 1 and cov["size"] == 2
    j = client.get("/api/judges/reply-grounded", params={"agent": AGENT}).json()
    assert j["lifecycle"][0]["step"] == "draft" and not j["publishable"]
    assert {i["input"] for i in j["inputs"]} == {"user", "reply", "context"}
    r = client.post("/api/judges/refund-promise/1.0.0/test", json={"max_cost_usd": 0.05})
    assert r.status_code == 422 and "only a draft" in r.json()["detail"]
