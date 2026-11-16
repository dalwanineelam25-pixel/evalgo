"""Production trace intake over OTLP/HTTP (P1; Arch §5.5 "collector/ingest -> redact/validate ->
append metadata -> store").

A deployment points its exporter at EvalGo, the standard way:
    OTEL_EXPORTER_OTLP_ENDPOINT=http://<evalgo>/otlp
    OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer <ingest key>
so spans arrive at POST /otlp/v1/traces and log events at POST /otlp/v1/logs, as binary
protobuf or JSON, optionally gzip (OTLP 1.x, https://opentelemetry.io/docs/specs/otlp/).

The simulated deployments run in the isolated VM, which can't open a connection to this app.
Their exporter writes each OTLP/HTTP request (path, content type, authorization, body) into
results/production/spool/ instead, and drain_spool() hands every one to the same handle()
as a direct POST. Same bytes, same checks.

Fails closed:
  - no key, an unknown key or a revoked key: 401, nothing stored;
  - a key belongs to one agent and one environment; a span whose resource names another agent
    (evalgo.agent) is rejected, and traffic sent with a simulated key is always labelled simulated;
  - over MAX_BYTES (also after gunzip): 413; unreadable: 400; anything else: 415;
  - malformed spans are rejected one by one and reported as a partial success, never guessed at.
Secrets and personal data (Integration Spec S8 patterns) are redacted before anything is stored;
what was found is kept as (where, kind), never the value.
"""

import base64
import binascii
import gzip
import hashlib
import io
import json
import re
import secrets
import time
from pathlib import Path

from evalgo.production import db
from evidence import otlp

MAX_BYTES = 4 * 1024 * 1024
MAX_SPAN_BYTES = 256 * 1024
HEX = {"trace_id": re.compile(r"^[0-9a-f]{32}$"), "span_id": re.compile(r"^[0-9a-f]{16}$")}
KEY_RE = re.compile(r"^egk_[A-Za-z0-9_-]{32}$")
SIGNALS = {"/v1/traces", "/v1/logs"}
CONVERSATION_KEYS = ("gen_ai.conversation.id", "session.id")


class IntakeError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


# --- ingest keys --------------------------------------------------------------------------

def _sha(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def create_key(conn, agent: str, environment: str, label: str, by: str) -> tuple[str, str]:
    """A new write-only ingest key. Returns (key id, secret); only the hash is stored."""
    if environment not in ("simulated", "production"):
        raise ValueError("environment must be simulated or production")
    secret = "egk_" + secrets.token_urlsafe(24)
    key_id = "key-" + secrets.token_hex(4)
    conn.execute("INSERT INTO prod_keys (id, agent, environment, key_sha256, label, created_by, created_at) "
                 "VALUES (%s,%s,%s,%s,%s,%s,%s)", (key_id, agent, environment, _sha(secret), label[:80], by, time.time()))
    return key_id, secret


def revoke_key(conn, key_id: str) -> bool:
    return conn.execute("UPDATE prod_keys SET revoked_at = %s WHERE id = %s AND revoked_at IS NULL",
                        (time.time(), key_id)).rowcount == 1


def authenticate(conn, authorization: str | None) -> dict:
    m = re.fullmatch(r"Bearer (\S+)", (authorization or "").strip())
    if not m or not KEY_RE.fullmatch(m.group(1)):
        raise IntakeError(401, "an ingest key is required (Authorization: Bearer egk_...)")
    row = conn.execute("SELECT id, agent, environment, revoked_at FROM prod_keys WHERE key_sha256 = %s",
                       (_sha(m.group(1)),)).fetchone()
    if not row or row[3] is not None:
        raise IntakeError(401, "this ingest key isn't valid")
    conn.execute("UPDATE prod_keys SET last_used_at = %s WHERE id = %s", (time.time(), row[0]))
    return {"id": row[0], "agent": row[1], "environment": row[2]}


# --- decoding -----------------------------------------------------------------------------

def _hexify(obj):
    """Protobuf's JSON mapping writes bytes as base64; OTLP JSON wants trace and span ids in hex."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in ("traceId", "spanId", "parentSpanId") and isinstance(v, str):
                try:
                    out[k] = base64.b64decode(v).hex()
                except (binascii.Error, ValueError):
                    out[k] = v
            else:
                out[k] = _hexify(v)
        return out
    if isinstance(obj, list):
        return [_hexify(x) for x in obj]
    return obj


def decode(signal: str, body: bytes, content_type: str, content_encoding: str | None) -> dict:
    if len(body) > MAX_BYTES:
        raise IntakeError(413, f"the request is over {MAX_BYTES // 1024 // 1024} MB")
    if (content_encoding or "").lower() == "gzip":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as f:
                body = f.read(MAX_BYTES + 1)
        except (OSError, EOFError):
            raise IntakeError(400, "the gzip body couldn't be read") from None
        if len(body) > MAX_BYTES:
            raise IntakeError(413, f"the request is over {MAX_BYTES // 1024 // 1024} MB unpacked")
    kind = (content_type or "").split(";")[0].strip().lower()
    if kind == "application/json":
        try:
            data = json.loads(body)
        except ValueError:
            raise IntakeError(400, "the JSON body couldn't be read") from None
        if not isinstance(data, dict):
            raise IntakeError(400, "the JSON body isn't an export request")
        return data
    if kind == "application/x-protobuf":
        from google.protobuf.json_format import MessageToDict
        from google.protobuf.message import DecodeError
        if signal == "/v1/traces":
            from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest as Req
        else:
            from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest as Req
        try:
            msg = Req.FromString(body)
        except DecodeError:
            raise IntakeError(400, "the protobuf body couldn't be read") from None
        return _hexify(MessageToDict(msg))
    raise IntakeError(415, "send application/x-protobuf or application/json")


def encode_response(content_type: str, rejected: int, message: str, signal: str) -> tuple[bytes, str]:
    """ExportTraceServiceResponse / ExportLogsServiceResponse, in the request's encoding.
    partial_success stays unset when everything was accepted (OTLP spec)."""
    if (content_type or "").split(";")[0].strip().lower() == "application/x-protobuf":
        if signal == "/v1/traces":
            from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse as Res
            res = Res()
            if rejected:
                res.partial_success.rejected_spans, res.partial_success.error_message = rejected, message
        else:
            from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceResponse as Res
            res = Res()
            if rejected:
                res.partial_success.rejected_log_records, res.partial_success.error_message = rejected, message
        return res.SerializeToString(), "application/x-protobuf"
    field = "rejectedSpans" if signal == "/v1/traces" else "rejectedLogRecords"
    body = {"partialSuccess": {field: rejected, "errorMessage": message}} if rejected else {}
    return json.dumps(body).encode(), "application/json"


# --- redaction ----------------------------------------------------------------------------

def _redact_text(text: str) -> tuple[str, int]:
    count = 0
    for label, rx in otlp._PATTERNS.items():
        text, n = rx.subn(f"[redacted: {label}]", text)
        count += n

    def card(m):
        nonlocal count
        if otlp._luhn(re.sub(r"\D", "", m.group(0))):
            count += 1
            return "[redacted: card-like number]"
        return m.group(0)
    return otlp._CARD.sub(card, text), count


def redact(obj) -> tuple[object, int]:
    if isinstance(obj, str):
        return _redact_text(obj)
    if isinstance(obj, dict):
        total, out = 0, {}
        for k, v in obj.items():
            out[k], n = redact(v)
            total += n
        return out, total
    if isinstance(obj, list):
        total, out = 0, []
        for v in obj:
            r, n = redact(v)
            out.append(r)
            total += n
        return out, total
    return obj, 0


# --- storing --------------------------------------------------------------------------------

def conversation_of(item: dict) -> str | None:
    for where in ("attributes", "resource"):
        for k in CONVERSATION_KEYS:
            v = (item.get(where) or {}).get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()[:120]
    return None


def _span_problem(sp: dict) -> str | None:
    if not isinstance(sp.get("trace_id"), str) or not HEX["trace_id"].fullmatch(sp["trace_id"]):
        return "a span has no valid trace id"
    if not isinstance(sp.get("span_id"), str) or not HEX["span_id"].fullmatch(sp["span_id"]):
        return "a span has no valid span id"
    if not sp["start_ns"] or sp["end_ns"] < sp["start_ns"]:
        return "a span's times are missing or end before they start"
    if not isinstance(sp.get("name"), str) or not 0 < len(sp["name"]) <= 512:
        return "a span has no name"
    if len(json.dumps(sp, default=str)) > MAX_SPAN_BYTES:
        return "a span is over 256 KB"
    return None


def _store_spans(conn, key: dict, spans: list[dict], now: float) -> tuple[int, list[str]]:
    accepted, problems = 0, []
    for sp in spans:
        problem = _span_problem(sp)
        named = sp["resource"].get("evalgo.agent")
        if problem is None and named not in (None, key["agent"]):
            problem = f"a span names another agent ({str(named)[:40]}); this key is for {key['agent']}"
        if problem:
            problems.append(problem)
            continue
        leaks = otlp.leaks({"spans": [sp], "logs": []})
        clean, redactions = redact(sp)
        clean["leaks"] = leaks
        clean["redactions"] = redactions
        conv = conversation_of(sp) or sp["trace_id"]
        source = "model" if sp["attributes"].get("gen_ai.operation.name") in ("chat", "generate_content", "text_completion") \
            else "agent"
        version = str(sp["resource"].get("service.version") or "unknown")[:80]
        inserted = conn.execute(
            "INSERT INTO prod_spans (agent, trace_id, span_id, conversation, source, body, start_ns, end_ns, received_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (key["agent"], sp["trace_id"], sp["span_id"], conv, source, json.dumps(clean, default=str),
             sp["start_ns"], sp["end_ns"], now)).rowcount
        if not inserted:
            continue  # a retried export: the same span once
        accepted += 1
        conn.execute(
            "INSERT INTO prod_conversations (agent, id, environment, version, first_ns, last_ns, last_received, redactions) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (agent, id) DO UPDATE SET "
            "first_ns = LEAST(prod_conversations.first_ns, EXCLUDED.first_ns), "
            "last_ns = GREATEST(prod_conversations.last_ns, EXCLUDED.last_ns), last_received = EXCLUDED.last_received, "
            "redactions = prod_conversations.redactions + EXCLUDED.redactions, state = 'open', "
            # A version seen on any span wins over 'unknown'; the environment comes from the key, never the span.
            "version = CASE WHEN prod_conversations.version = 'unknown' THEN EXCLUDED.version ELSE prod_conversations.version END",
            (key["agent"], conv, key["environment"], version, sp["start_ns"], sp["end_ns"], now, redactions))
    return accepted, problems


def _store_logs(conn, key: dict, logs: list[dict], now: float) -> tuple[int, list[str]]:
    accepted, problems = 0, []
    for rec in logs:
        named = (rec.get("resource") or {}).get("evalgo.agent")
        if named not in (None, key["agent"]):
            problems.append(f"a log record names another agent; this key is for {key['agent']}")
            continue
        conv = conversation_of(rec)
        if conv is None and rec.get("trace_id"):
            row = conn.execute("SELECT conversation FROM prod_spans WHERE agent = %s AND trace_id = %s LIMIT 1",
                               (key["agent"], rec["trace_id"])).fetchone()
            conv = row[0] if row else rec["trace_id"]
        if conv is None:
            problems.append("a log record has no conversation or trace to belong to")
            continue
        clean, redactions = redact(rec)
        clean["redactions"] = redactions
        conn.execute("INSERT INTO prod_logs (agent, conversation, body, time_ns, received_at) VALUES (%s,%s,%s,%s,%s)",
                     (key["agent"], conv, json.dumps(clean, default=str), rec["time_ns"] or 0, now))
        conn.execute("UPDATE prod_conversations SET last_received = %s, state = 'open', redactions = redactions + %s "
                     "WHERE agent = %s AND id = %s", (now, redactions, key["agent"], conv))
        accepted += 1
    return accepted, problems


def handle(path: str, authorization: str | None, content_type: str, body: bytes,
           content_encoding: str | None = None, via: str = "http") -> tuple[int, bytes, str]:
    """One OTLP/HTTP export request: (status, response body, response content type)."""
    signal = path.removeprefix("/otlp")
    now = time.time()
    with db.connect() as conn:
        key = None
        try:
            if signal not in SIGNALS:
                raise IntakeError(404, "only /v1/traces and /v1/logs are accepted")
            key = authenticate(conn, authorization)
            data = decode(signal, body, content_type, content_encoding)
            parsed = otlp.parse([json.dumps(data)])
            if signal == "/v1/traces":
                accepted, problems = _store_spans(conn, key, parsed["spans"], now)
            else:
                accepted, problems = _store_logs(conn, key, parsed["logs"], now)
        except IntakeError as e:
            conn.execute("INSERT INTO prod_intake (agent, key_id, signal, accepted, rejected, status, note, via, at) "
                         "VALUES (%s,%s,%s,0,0,%s,%s,%s,%s)", (key and key["agent"], key and key["id"], signal,
                                                               e.status, e.message, via, now))
            return e.status, json.dumps({"code": e.status, "message": e.message}).encode(), "application/json"
        note = "; ".join(sorted(set(problems)))[:500]
        conn.execute("INSERT INTO prod_intake (agent, key_id, signal, accepted, rejected, status, note, via, at) "
                     "VALUES (%s,%s,%s,%s,%s,200,%s,%s,%s)",
                     (key["agent"], key["id"], signal, accepted, len(problems), note, via, now))
    payload, kind = encode_response(content_type, len(problems), note, signal)
    return 200, payload, kind


# --- the spool: OTLP/HTTP requests carried across the shared folder ---------------------------

def spool_dir() -> Path:
    return db.root() / "spool"


def drain_spool(limit: int = 500) -> dict:
    """Reader side (this app): feed every spooled request through handle(), oldest first."""
    done = {"requests": 0, "refused": 0}
    folder = spool_dir()
    files = sorted(f for f in folder.glob("*/*.json")) if folder.is_dir() else []
    for f in files[:limit]:
        try:
            req = json.loads(f.read_text())
            status, _, _ = handle(req["path"], req.get("authorization"), req.get("content_type", ""),
                                  base64.b64decode(req["body_b64"]), via="spool")
        except (OSError, ValueError, KeyError, binascii.Error):
            status = 400
        done["requests"] += 1
        done["refused"] += status != 200
        f.unlink(missing_ok=True)
    return done
