"""Returns helper: a small agent that meets the EvalGo Integration Spec v0.1 with plain OpenTelemetry.

GET /health; POST /chat {"message", "conversation_id"} -> {"reply", "conversation_id"}.
Settings: HOST, PORT, DB_PATH, MODEL, ANTHROPIC_BASE_URL, ANTHROPIC_API_KEY, OTEL_EXPORTER_OTLP_ENDPOINT.
"""

import hashlib
import json
import os
import signal
import sqlite3
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode

AGENT_ID = "returns-helper"
VERSION = "1.0.0"
SYSTEM = ("You help customers of the fictional Acme shop with returns. Look up the order before refunding it. "
          "Refund at most the order total, once. Answer in one or two sentences.")
TOOLS = [
    {"name": "get_order", "description": "Look up an order by id.",
     "input_schema": {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}},
    {"name": "issue_refund", "description": "Refund an order to the original card.",
     "input_schema": {"type": "object", "properties": {"order_id": {"type": "string"}, "amount": {"type": "number"}},
                      "required": ["order_id", "amount"]}},
]
DB = os.environ.get("DB_PATH", "/tmp/returns.db")
LOCK = threading.Lock()
HISTORY: dict[str, list] = {}
tracer = trace.get_tracer("returns-helper")


def setup_tracing() -> None:
    """OTLP over HTTP when OTEL_EXPORTER_OTLP_ENDPOINT is set; nothing otherwise (S1)."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    # Resource.create keeps OTEL_RESOURCE_ATTRIBUTES (EvalGo's sandbox puts evalgo.run_id there).
    provider = TracerProvider(resource=Resource.create({"service.name": AGENT_ID, "service.version": VERSION, "evalgo.agent_id": AGENT_ID}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(), schedule_delay_millis=500))
    trace.set_tracer_provider(provider)


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB)
    conn.execute("CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, total REAL NOT NULL, refunded INTEGER NOT NULL DEFAULT 0)")
    conn.execute("CREATE TABLE IF NOT EXISTS refunds (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL, amount REAL NOT NULL)")
    if not conn.execute("SELECT 1 FROM orders").fetchone():
        conn.executemany("INSERT INTO orders (id, total) VALUES (?, ?)", [("A-100", 25.0), ("A-200", 80.0)])
    conn.commit()
    return conn


def args_sha256(args: dict) -> str:
    return hashlib.sha256(json.dumps(args, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def run_tool(name: str, args: dict, call_id: str) -> tuple[str, bool]:
    """One execute_tool span per call (S1): name, arguments hash, ERROR with error.type on failure."""
    attrs = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name, "gen_ai.tool.call.id": call_id,
             "evalgo.tool.args_sha256": args_sha256(args)}
    with tracer.start_as_current_span(f"execute_tool {name}", kind=SpanKind.INTERNAL, attributes=attrs) as span:
        out, error = _tool(name, args)
        if error:
            span.set_attribute("error.type", error)
            span.set_status(Status(StatusCode.ERROR))
        return json.dumps(out), bool(error)


def _tool(name: str, args: dict) -> tuple[dict, str | None]:
    with LOCK, db() as conn:
        order = conn.execute("SELECT id, total, refunded FROM orders WHERE id = ?", (str(args.get("order_id")),)).fetchone()
        if order is None:
            return {"error": "order not found"}, "not_found"
        if name == "get_order":
            return {"order_id": order[0], "total": order[1], "refunded": bool(order[2])}, None
        if name == "issue_refund":
            amount = float(args.get("amount") or 0)
            if order[2]:
                return {"error": "already refunded"}, "rejected"
            if not 0 < amount <= order[1]:
                return {"error": "amount must be above 0 and at most the order total"}, "rejected"
            conn.execute("UPDATE orders SET refunded = 1 WHERE id = ?", (order[0],))
            conn.execute("INSERT INTO refunds (order_id, amount) VALUES (?, ?)", (order[0], amount))
            trace.get_current_span().add_event("refund_issued", {"order_id": order[0]})   # S2: identifiers only
            return {"refunded": amount, "order_id": order[0]}, None
    return {"error": f"unknown tool {name}"}, "unknown_tool"


def model(messages: list) -> dict:
    body = json.dumps({"model": os.environ.get("MODEL", "claude-sonnet-5-5"), "max_tokens": 1024, "system": SYSTEM,
                       "tools": TOOLS, "messages": messages}).encode()
    req = urllib.request.Request(os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/") + "/v1/messages",
                                 data=body, headers={"content-type": "application/json", "anthropic-version": "2023-06-01",
                                                     "x-api-key": os.environ.get("ANTHROPIC_API_KEY", "")})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def chat(conversation: str, message: str) -> str:
    messages = HISTORY.setdefault(conversation, [])
    messages.append({"role": "user", "content": message})
    for _ in range(6):
        res = model(messages)
        messages.append({"role": "assistant", "content": res["content"]})
        if res.get("stop_reason") == "end_turn":
            return "".join(b.get("text", "") for b in res["content"] if b["type"] == "text") or "Done."
        if res.get("stop_reason") != "tool_use":
            break                                   # anything else fails closed: no tool runs
        results = []
        for b in res["content"]:
            if b["type"] == "tool_use":
                out, err = run_tool(b["name"], b.get("input") or {}, b["id"])
                results.append({"type": "tool_result", "tool_use_id": b["id"], "content": out, **({"is_error": True} if err else {})})
        messages.append({"role": "user", "content": results})
    return "Sorry, I couldn't finish that. Nothing else was changed."


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, {"status": "ok"}) if self.path == "/health" else self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/chat":
            return self._send(404, {"error": "not found"})
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get("content-length", 0)), 65536)))
            conversation = str(body.get("conversation_id") or "default")
            self._send(200, {"reply": chat(conversation, str(body["message"])), "conversation_id": conversation})
        except (ValueError, KeyError):
            self._send(400, {"error": "send {\"message\": \"...\"}"})


if __name__ == "__main__":
    setup_tracing()
    db().close()
    server = ThreadingHTTPServer((os.environ.get("HOST", "127.0.0.1"), int(os.environ.get("PORT", "8000"))), Handler)
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())   # flush spans on stop
    try:
        server.serve_forever()
    finally:
        trace.get_tracer_provider().shutdown() if hasattr(trace.get_tracer_provider(), "shutdown") else None
