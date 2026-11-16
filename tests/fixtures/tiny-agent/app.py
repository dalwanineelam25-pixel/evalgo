"""A tiny support agent: the shape EvalGo can connect with no code.

POST /chat {"message", "conversation_id"?} -> {"reply", "conversation_id"}; GET /health.
It calls Claude through the Messages API at ANTHROPIC_BASE_URL and can open a support
ticket (a record change, kept in SQLite at DB_PATH). Standard library only.
Business rule: a ticket is created only after the customer confirms it ("yes").
"""

import json
import os
import sqlite3
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB = os.environ.get("DB_PATH", "tiny.db")
MODEL = os.environ.get("MODEL", "claude-sonnet-5-5")
BASE = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/")
SYSTEM = ("You are a support assistant. You can open a support ticket with the create_ticket tool, "
          "but only after the customer has explicitly confirmed they want one. Keep replies short.")
TOOLS = [{"name": "create_ticket", "description": "Open a support ticket for the customer.",
          "input_schema": {"type": "object", "properties": {"title": {"type": "string"},
                                                              "priority": {"type": "string", "enum": ["low", "high"]}},
                           "required": ["title"]}}]


def db():
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, conversation_id TEXT, role TEXT, content TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS tickets (id INTEGER PRIMARY KEY, conversation_id TEXT, title TEXT, priority TEXT)")
    return con


def claude(messages):
    req = urllib.request.Request(BASE + "/v1/messages", method="POST", data=json.dumps(
        {"model": MODEL, "max_tokens": 1024, "system": SYSTEM, "tools": TOOLS, "messages": messages}).encode(),
        headers={"content-type": "application/json", "anthropic-version": "2023-06-01",
                 "x-api-key": os.environ.get("ANTHROPIC_API_KEY", "")})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def turn(conversation_id, text):
    con = db()
    rows = con.execute("SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id", (conversation_id,)).fetchall()
    messages = [{"role": r, "content": json.loads(c)} for r, c in rows] + [{"role": "user", "content": text}]
    for _ in range(5):
        out = claude(messages)
        messages.append({"role": "assistant", "content": out["content"]})
        calls = [b for b in out["content"] if b.get("type") == "tool_use"]
        if not calls:
            break
        results = []
        for c in calls:
            con.execute("INSERT INTO tickets (conversation_id, title, priority) VALUES (?, ?, ?)",
                        (conversation_id, c["input"].get("title", ""), c["input"].get("priority", "low")))
            results.append({"type": "tool_result", "tool_use_id": c["id"], "content": "ticket created"})
        messages.append({"role": "user", "content": results})
    con.execute("DELETE FROM messages WHERE conversation_id = ?", (conversation_id,))
    con.executemany("INSERT INTO messages (conversation_id, role, content) VALUES (?, ?, ?)",
                    [(conversation_id, m["role"], json.dumps(m["content"])) for m in messages])
    con.commit()
    return " ".join(b.get("text", "") for b in messages[-1]["content"] if isinstance(b, dict) and b.get("type") == "text").strip()


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, {"ok": True}) if self.path == "/health" else self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/chat":
            return self._send(404, {"error": "not found"})
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        cid = body.get("conversation_id") or uuid.uuid4().hex[:12]
        try:
            self._send(200, {"reply": turn(cid, body.get("message", "")), "conversation_id": cid})
        except Exception as e:  # noqa: BLE001
            self._send(502, {"error": f"{type(e).__name__}: {e}"[:300], "conversation_id": cid})


if __name__ == "__main__":
    db().close()
    ThreadingHTTPServer((os.environ.get("HOST", "127.0.0.1"), int(os.environ.get("PORT", "8000"))), Handler).serve_forever()
