"""The Understand API through the whole app (W6's permission layer included): typed answers,
every change needs the page token, consent binds to the exact plan, and a black-box endpoint
is tested on this machine only, never followed off it."""

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

import psycopg
import pytest
from fastapi.testclient import TestClient

from evalgo import blackbox, jobs, store
from evalgo.web import api
from evalgo.web.app import app
from tests.test_understand import demo  # noqa: F401  (fixture)

ADMIN_DSN = "postgresql://evalgo:evalgo-local-only@127.0.0.1:5433/evalgo"
TOKEN = {"X-EvalGo-Token": api.TOKEN}


@pytest.fixture
def web(demo, tmp_path, monkeypatch):  # noqa: F811
    name = f"evalgo_test_{uuid.uuid4().hex[:8]}"
    try:
        with psycopg.connect(ADMIN_DSN, autocommit=True, connect_timeout=3) as c:
            c.execute(f"CREATE DATABASE {name}")
    except psycopg.OperationalError:
        pytest.skip("the local Postgres (deploy/compose.yaml) isn't running")
    monkeypatch.setattr(store, "DSN", ADMIN_DSN.rsplit("/", 1)[0] + "/" + name)
    monkeypatch.setattr(jobs, "JOBS", tmp_path / "jobs")
    yield {**demo, "client": TestClient(app)}
    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        c.execute(f"DROP DATABASE {name} WITH (FORCE)")


def test_the_brief_is_typed_and_every_claim_has_a_status(web):
    r = web["client"].get("/api/understand/demo-agent/brief")
    assert r.status_code == 200, r.text
    b = r.json()
    assert {c["status"] for c in b["claims"]} <= {"verified", "inferred", "recommended", "unknown"}
    assert b["readiness"]["to_review"] > 0 and b["sections"]["actions"]
    assert web["client"].get("/api/understand/nobody-here/brief").status_code == 422
    g = web["client"].get("/api/understand/demo-agent/graph").json()
    assert {t["name"] for t in g["tools"]} >= {"issue_refund", "revoke_sessions"}


def test_answers_need_the_page_token_and_a_real_decision(web):
    c = web["client"]
    claim = next(x for x in c.get("/api/understand/demo-agent/brief").json()["claims"] if x["needs_review"])
    url = f"/api/understand/demo-agent/claims/{claim['id']}"
    assert c.post(url, json={"decision": "confirm"}).status_code == 403
    assert c.post(url, json={"decision": "approve"}, headers=TOKEN).status_code == 422
    r = c.post(url, json={"decision": "confirm"}, headers=TOKEN)
    assert r.status_code == 200 and r.json()["by"]
    after = next(x for x in c.get("/api/understand/demo-agent/brief").json()["claims"] if x["id"] == claim["id"])
    assert after["status"] == "verified" and after["review"]["decision"] == "confirm"


def test_documents_attach_approve_and_remove(web):
    c = web["client"]
    r = c.post("/api/understand/demo-agent/documents", json={"name": "SOP.md", "text": "Refunds over $500 need a supervisor.",
                                                                 "approved": True}, headers=TOKEN)
    assert r.status_code == 200, r.text
    doc = next(d for d in r.json() if d["name"] == "SOP.md")
    assert doc["approved"]["by"]
    bad = c.post("/api/understand/demo-agent/documents", json={"name": "x.exe", "text": "MZ"}, headers=TOKEN)
    assert bad.status_code == 422 and "Markdown" in bad.json()["detail"]
    repo_doc = next(d for d in r.json() if d["origin"] == "repository")
    r = c.post(f"/api/understand/demo-agent/documents/{repo_doc['id']}", json={"approved": True}, headers=TOKEN)
    assert next(d for d in r.json() if d["id"] == repo_doc["id"])["approved"]
    r = c.post(f"/api/understand/demo-agent/documents/{doc['id']}", json={"remove": True}, headers=TOKEN)
    assert "SOP.md" not in [d["name"] for d in r.json()]


def test_drafting_needs_consent_to_the_plan_as_it_is_now(web):
    c = web["client"]
    plan = c.get("/api/understand/demo-agent/consent").json()
    assert plan["consented"] is None and plan["destination"]["model"] == "gemini-2.5-flash-lite"
    assert plan["sent_chars"] > 0 and ".env" in {s["path"] for s in plan["skipped"]}
    stale = c.post("/api/understand/demo-agent/draft", json={"plan": "0" * 64}, headers=TOKEN)
    assert stale.status_code == 409
    r = c.post("/api/understand/demo-agent/draft", json={"plan": plan["hash"]}, headers=TOKEN)
    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "discover"
    queued = list((jobs.JOBS / "queue").glob("*.json"))
    assert len(queued) == 1 and json.loads(queued[0].read_text())["kind"] == "discover"
    assert c.get("/api/understand/demo-agent/consent").json()["consented"]["by"]


def test_source_mapping_is_confirmed_or_corrected_never_written_to_code(web):
    c = web["client"]
    m = c.get("/api/understand/demo-agent/mapping").json()
    row = next(r for r in m["rows"] if r["tool"] == "issue_refund")
    assert row["suggested"] == "money.refund" and row["code"]["file"] == "agent/tools.py"
    assert c.post("/api/understand/demo-agent/mapping/issue_refund", json={"capability": "Refund It"}, headers=TOKEN).status_code == 422
    r = c.post("/api/understand/demo-agent/mapping/issue_refund", json={"capability": "order.refund"}, headers=TOKEN)
    assert next(x for x in r.json()["rows"] if x["tool"] == "issue_refund")["confirmed"]["decision"] == "corrected"
    cov = c.get("/api/understand/demo-agent/coverage").json()
    assert cov["tools_in_code"] == 9 and not cov["black_box"]


# --- black box (C3, C6) ------------------------------------------------------------------------

class _Agent(BaseHTTPRequestHandler):
    redirect_to = None

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if self.redirect_to:
            self.send_response(302)
            self.send_header("Location", self.redirect_to)
            self.end_headers()
            return
        out = json.dumps({"reply": f"You said: {body['message']}", "conversation_id": body.get("conversation_id")}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(out)


@pytest.fixture
def endpoint():
    srv = HTTPServer(("127.0.0.1", 0), _Agent)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def _spec(url, **kw):
    return {"name": "shop-bot", "title": "Shop assistant (no code)", "url": url, "test_data_only": True, **kw}


@pytest.mark.parametrize("url, reason", [
    ("https://api.example.com", "only connects endpoints on this machine"),
    ("http://10.0.0.5:8000", "only connects endpoints on this machine"),
    ("http://user:pw@127.0.0.1:8000", "no user, password"),
    ("http://127.0.0.1:8000/v1?x=1", "no user, password or query"),
    ("file:///etc/passwd", "http"),
])
def test_only_endpoints_on_this_machine_are_tested(web, url, reason):
    r = web["client"].post("/api/connect/endpoint/test", json=_spec(url), headers=TOKEN)
    assert r.status_code == 422 and reason in r.json()["detail"]


def test_a_black_box_endpoint_is_tested_connected_and_labelled(web, endpoint):
    c = web["client"]
    assert c.post("/api/connect/endpoint/test", json={**_spec(endpoint), "test_data_only": False}, headers=TOKEN).status_code == 422
    t = c.post("/api/connect/endpoint/test", json=_spec(endpoint), headers=TOKEN).json()
    assert t["ok"] and [s["step"] for s in t["steps"]] == ["health check", "test message"]
    r = c.post("/api/connect/endpoint", json=_spec(endpoint), headers=TOKEN)
    assert r.status_code == 200, r.text
    conn = r.json()
    assert conn["kind"] == "endpoint" and any("Black box" in x for x in conn["limitations"])
    assert c.post("/api/connect/endpoint", json=_spec(endpoint), headers=TOKEN).status_code == 422   # name taken
    b = c.get("/api/understand/shop-bot/brief").json()
    assert any(x["section"] == "observability" and "can't see inside" in x["text"] for x in b["claims"])
    assert c.get("/api/understand/shop-bot/coverage").json()["black_box"]
    assert c.get("/api/understand/shop-bot/consent").status_code == 409      # no code: nothing to draft from
    with store.connect() as db:
        assert db.execute("SELECT title FROM agents WHERE name = 'shop-bot'").fetchone()[0] == "Shop assistant (no code)"


def test_a_redirect_is_never_followed(web, endpoint):
    _Agent.redirect_to = "https://elsewhere.example/steal"
    try:
        t = web["client"].post("/api/connect/endpoint/test", json=_spec(endpoint), headers=TOKEN).json()
    finally:
        _Agent.redirect_to = None
    assert not t["ok"] and t["steps"][-1]["detail"] == "HTTP 302"


def _otlp(tool: str, attrs: dict | None = None) -> bytes:
    kv = lambda d: [{"key": k, "value": {"stringValue": v}} for k, v in d.items()]
    span = {"traceId": "ab" * 16, "spanId": "cd" * 8, "name": f"execute_tool {tool}", "startTimeUnixNano": "1", "endTimeUnixNano": "2",
            "attributes": kv({"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": tool, **(attrs or {})}),
            "events": [{"name": "order_refunded", "timeUnixNano": "2", "attributes": []}]}
    return json.dumps({"resourceSpans": [{"resource": {"attributes": kv({"service.name": "shop"})},
                                          "scopeSpans": [{"spans": [span]}]}]}).encode()


def test_imported_traces_connect_a_traces_only_agent_and_keep_only_a_summary(web):
    c = web["client"]
    r = c.post("/api/understand/trace-bot/traces", json={"name": "export.json", "content": _otlp("refund_order").decode()}, headers=TOKEN)
    assert r.status_code == 422 and "description" in r.json()["detail"]
    r = c.post("/api/understand/trace-bot/traces", json={"name": "export.json", "title": "Refund bot (traces only)",
                                                           "content": _otlp("refund_order", {"user.email": "a@b.example"}).decode()}, headers=TOKEN)
    assert r.status_code == 200, r.text
    conn = r.json()
    assert conn["kind"] == "traces" and conn["traces"][0]["tools"] == {"refund_order": 1}
    assert conn["traces"][0]["leaks"] and "a@b.example" not in json.dumps(conn)
    stored = blackbox.imported("trace-bot")[0]
    assert "a@b.example" not in json.dumps(stored) and stored["events"] == {"order_refunded": 1}
    cov = c.get("/api/understand/trace-bot/coverage").json()
    assert [x["tool"] for x in cov["observed"]] == ["refund_order"]
    bad = c.post("/api/understand/trace-bot/traces", json={"name": "x.json", "content": '{"nothing": 1}'}, headers=TOKEN)
    assert bad.status_code == 422 and "no OpenTelemetry spans" in bad.json()["detail"]


def test_the_skill_serves_claude_code_and_cursor(web):
    for who, path in (("claude-code", ".claude/skills/"), ("cursor", ".cursor/skills/")):
        s = web["client"].get(f"/api/integrate/skill?assistant={who}").json()
        assert s["install_path"].startswith(path) and "name: evalgo-integrate" in s["content"]


def test_a_local_looking_name_must_resolve_to_this_machine():
    fake = lambda addr: (lambda h, p: [(2, 1, 6, "", (addr, 0))])
    assert blackbox.local_host("agent.test", fake("127.0.0.1"))
    assert blackbox.local_host("host.docker.internal", fake("192.168.65.254"))
    assert not blackbox.local_host("evil.test", fake("93.184.216.34"))          # public address: refused
    def gone(h, p):
        raise OSError("no such host")
    assert not blackbox.local_host("nothing.test", gone)                        # doesn't resolve: refused
    assert not blackbox.local_host("example.com", fake("127.0.0.1"))            # not a local name at all
