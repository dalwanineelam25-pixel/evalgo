"""The activity log: every change anyone makes, append-only and tamper-evident
(UX §12; Arch §12.5, §14.2; OWASP ASVS 5.0 V16). Trust-critical: fails closed.

(evalgo/audit.py is W4's audit evidence pack; this is the log it can draw on.)

- Every change through the API is written here *before* it runs (auth.enforce calls
  requested()); if the log can't be written, the change doesn't run. Its outcome
  (done, failed) is added when the response is sent (Outcomes middleware). Refused
  attempts are recorded as denied (ASVS 16.3.2).
- Other code records events with record(): sign-ins, deletions, reminders.
- Rows can't be changed or deleted: a database trigger refuses UPDATE, DELETE and
  TRUNCATE (ASVS 16.4.2). Each row also carries the SHA-256 of the previous row plus its
  own content, so verify() finds any row edited or removed behind the database's back.
- Each row is also appended to results/activity/activity.jsonl, a copy outside the
  database (ASVS 16.4.3, as far as one machine allows).
- Nothing secret is stored (ASVS 16.2.5): request summaries hide fields named like
  passwords, tokens or keys, and pass the rest through privacy.redact().
"""

import hashlib
import json
import re
import secrets
import time

from evalgo import db, privacy, store

COPY = store.REPO / "results" / "activity" / "activity.jsonl"
GENESIS = "0" * 64

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_events (
  seq BIGSERIAL PRIMARY KEY, at DOUBLE PRECISION NOT NULL, actor TEXT NOT NULL, actor_kind TEXT NOT NULL,
  action TEXT NOT NULL, outcome TEXT NOT NULL, agent TEXT, object_kind TEXT, object_id TEXT,
  request_id TEXT, method TEXT, path TEXT, status INTEGER, detail TEXT NOT NULL,
  prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS audit_events_request ON audit_events (request_id);
CREATE INDEX IF NOT EXISTS audit_events_agent ON audit_events (agent, seq);
CREATE OR REPLACE FUNCTION audit_events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'the activity log is append-only'; END $$;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'audit_events_no_change') THEN
    CREATE TRIGGER audit_events_no_change BEFORE UPDATE OR DELETE ON audit_events
      FOR EACH ROW EXECUTE FUNCTION audit_events_append_only();
    CREATE TRIGGER audit_events_no_truncate BEFORE TRUNCATE ON audit_events
      FOR EACH STATEMENT EXECUTE FUNCTION audit_events_append_only();
  END IF;
END $$;
"""
db.register(SCHEMA)

FIELDS = ("at", "actor", "actor_kind", "action", "outcome", "agent", "object_kind", "object_id", "request_id",
          "method", "path", "status", "detail")
OUTCOMES = ("requested", "done", "failed", "denied", "recorded")

# Readable names for the changes people make (route template -> what it means).
LABELS = {
    ("POST", "/api/jobs"): ("run.started", "Started a job"),
    ("POST", "/api/jobs/{job_id}/cancel"): ("run.canceled", "Canceled a job"),
    ("PUT", "/api/agents/{name}/ci/github"): ("ci.connected", "Connected the CI gate"),
    ("DELETE", "/api/agents/{name}/ci"): ("ci.disconnected", "Disconnected the CI gate"),
    ("POST", "/api/connect"): ("agent.connected", "Connected an agent"),
    ("POST", "/api/releases/{release_id}/exceptions"): ("waiver.requested", "Asked for a waiver"),
    ("POST", "/api/exceptions/{exc_id}"): ("waiver.decided", "Decided a waiver"),
    ("POST", "/api/releases/{release_id}/review"): ("review.decided", "Decided a review"),
    ("POST", "/api/releases/{release_id}/feedback"): ("feedback.given", "Gave feedback on a verdict"),
    ("PUT", "/api/agents/{name}/scenarios/{scenario_id}"): ("scenario.edited", "Edited a test conversation"),
    ("POST", "/api/inbox/{item_id}"): ("inbox.decided", "Decided an Inbox item"),
    ("POST", "/api/inbox/items/{item_id}/decision"): ("inbox.decided", "Decided an Inbox item"),
    ("POST", "/api/inbox/items/{item_id}/comments"): ("inbox.commented", "Commented"),
    ("PUT", "/api/inbox/items/{item_id}/owner"): ("inbox.assigned", "Assigned an item"),
    ("POST", "/api/inbox/items/{item_id}/delegate"): ("inbox.delegated", "Handed an item over"),
    ("POST", "/api/agents/{name}/brief/confirm"): ("brief.confirmed", "Confirmed the brief looks right"),
    ("POST", "/api/agents/{name}/setup/{step}/skip"): ("setup.skipped", "Skipped a setup step"),
    ("DELETE", "/api/agents/{name}/setup/{step}/skip"): ("setup.unskipped", "Undid a skipped setup step"),
    ("POST", "/api/auth/login"): ("auth.sign_in", "Signed in"),
    ("POST", "/api/auth/logout"): ("auth.sign_out", "Signed out"),
    ("POST", "/api/auth/accounts"): ("access.account_added", "Added an account"),
    ("PUT", "/api/auth/accounts/{user}/roles"): ("access.roles_changed", "Changed roles"),
    ("PUT", "/api/auth/accounts/{user}/disabled"): ("access.account_disabled", "Turned an account on or off"),
    ("PUT", "/api/auth/independence"): ("policy.independence_changed", "Changed which approvals need a second person"),
    ("POST", "/api/auth/delegations"): ("access.delegated", "Delegated a right"),
}

_HIDDEN_KEYS = re.compile(r"(?i)pass(word)?|token|secret|key|credential|authorization|cookie")


def _canon(row: dict) -> str:
    return json.dumps([row[f] for f in FIELDS], separators=(",", ":"), sort_keys=True, default=str)


def _hash(prev: str, row: dict) -> str:
    return hashlib.sha256((prev + _canon(row)).encode()).hexdigest()


def _summary(obj, budget: int = 2000):
    """A body summary safe to keep: secret-looking fields hidden, values redacted, capped."""
    def walk(o, depth=0):
        if depth > 4:
            return "…"
        if isinstance(o, dict):
            return {k: "[hidden]" if _HIDDEN_KEYS.search(str(k)) else walk(v, depth + 1) for k, v in list(o.items())[:40]}
        if isinstance(o, list):
            return [walk(v, depth + 1) for v in o[:20]]
        if isinstance(o, str):
            return privacy.redact(o[:500])
        return o
    out = walk(obj)
    text = json.dumps(out, default=str)
    return out if len(text) <= budget else {"truncated": text[:budget]}


def _append(conn, row: dict) -> int:
    """Insert one row at the head of the chain. Serialized, so the chain never forks."""
    db.ensure(conn)
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(724113)")
        last = conn.execute("SELECT hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
        prev = last[0] if last else GENESIS
        h = _hash(prev, row)
        seq = conn.execute(
            f"INSERT INTO audit_events ({', '.join(FIELDS)}, prev_hash, hash) VALUES "
            f"({', '.join(['%s'] * len(FIELDS))}, %s, %s) RETURNING seq", (*[row[f] for f in FIELDS], prev, h)).fetchone()[0]
    try:
        COPY.parent.mkdir(parents=True, exist_ok=True)
        with COPY.open("a") as f:
            f.write(json.dumps({"seq": seq, **row, "prev_hash": prev, "hash": h}, default=str) + "\n")
    except OSError:
        pass        # the database row is the record; the file copy is a convenience for auditors
    return seq


def record(conn, actor: str, action: str, *, outcome: str = "recorded", actor_kind: str = "account",
           agent: str | None = None, object_kind: str | None = None, object_id: str | None = None,
           detail: dict | None = None, request_id: str | None = None, method: str | None = None,
           path: str | None = None, status: int | None = None) -> int:
    if outcome not in OUTCOMES:
        raise ValueError(f"unknown outcome {outcome}")
    if conn is None:
        with db.connect() as c:
            return record(c, actor, action, outcome=outcome, actor_kind=actor_kind, agent=agent,
                          object_kind=object_kind, object_id=object_id, detail=detail, request_id=request_id,
                          method=method, path=path, status=status)
    row = {"at": time.time(), "actor": actor, "actor_kind": actor_kind, "action": action, "outcome": outcome,
           "agent": agent, "object_kind": object_kind, "object_id": object_id, "request_id": request_id,
           "method": method, "path": path, "status": status,
           "detail": json.dumps(_summary(detail or {}), sort_keys=True, default=str)}
    return _append(conn, row)


def _label(method: str, path: str) -> str:
    return LABELS.get((method, path), (f"{method.lower()} {path}", ""))[0]


def requested(request, principal) -> None:
    """Called by auth.enforce before a change runs. Raises (so the change doesn't run) if
    the log can't be written."""
    from evalgo.auth import Denied
    route = request.scope.get("route")
    path = getattr(route, "path", request.url.path)
    rid = "req_" + secrets.token_hex(8)
    try:
        body = json.loads(request._body) if getattr(request, "_body", b"") else {}
    except ValueError:
        body = {"unparsed": True}
    detail = {"params": dict(request.path_params), "query": dict(request.query_params), "body": body}
    who, kind = (principal.name, principal.kind) if principal else ("anonymous", "anonymous")
    try:
        with db.connect() as conn:
            record(conn, who, _label(request.method, path), outcome="requested", actor_kind=kind,
                   agent=request.state._state.get("agent") or request.path_params.get("name"),
                   object_kind=path.split("/")[2] if path.startswith("/api/") else None,
                   object_id=next(iter(request.path_params.values()), None),
                   detail=detail, request_id=rid, method=request.method, path=path)
    except Exception as e:  # noqa: BLE001 - no record, no change (fail closed)
        raise Denied("The activity log can't be written right now, so this change wasn't made.", 503) from e
    request.state.audit_request = (rid, who, kind, path)


def denied(request, principal, status: int, why: str) -> None:
    """A refused attempt (ASVS 16.3.2). Best effort: the refusal stands either way."""
    route = request.scope.get("route")
    path = getattr(route, "path", request.url.path)
    try:
        with db.connect() as conn:
            record(conn, principal.name if principal else "anonymous", _label(request.method, path), outcome="denied",
                   actor_kind=principal.kind if principal else "anonymous", agent=request.path_params.get("name"),
                   detail={"why": why}, method=request.method, path=path, status=status)
    except Exception:  # noqa: BLE001
        pass


class Outcomes:
    """ASGI middleware: after a logged change, record how it ended (status code). Also counts
    API requests and server errors for the availability measure (ops.slo)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        status = {"code": 500}

        async def capture(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)
        try:
            await self.app(scope, receive, capture)
        finally:
            code = status["code"]
            if scope.get("path", "").startswith("/api/"):
                from evalgo import ops
                ops.REQUESTS["total"] += 1
                ops.REQUESTS["server_errors"] += code >= 500
            req = (scope.get("state") or {}).get("audit_request") if scope["method"] not in ("GET", "HEAD", "OPTIONS") else None
            if req:
                from starlette.concurrency import run_in_threadpool
                rid, actor, kind, path = req
                try:
                    await run_in_threadpool(record, None, actor, _label(scope["method"], path),
                                            outcome="done" if code < 400 else "failed", actor_kind=kind,
                                            request_id=rid, method=scope["method"], path=path, status=code)
                except Exception:  # noqa: BLE001 - the "requested" row already holds the attempt
                    pass


# --- reading ----------------------------------------------------------------------

def events(conn, limit: int = 100, before: int | None = None, actor: str | None = None, agent: str | None = None,
           action: str | None = None) -> list[dict]:
    """One line per thing that happened: a change with its outcome, or a recorded event."""
    db.ensure(conn)
    where, args = ["e.outcome NOT IN ('done', 'failed')"], []
    if before:
        where.append("e.seq < %s")
        args.append(before)
    for col, val in (("e.actor", actor), ("e.agent", agent)):
        if val:
            where.append(f"{col} = %s")
            args.append(val)
    if action:
        where.append("e.action LIKE %s")
        args.append(action.rstrip("*") + "%")
    rows = conn.execute(
        "SELECT e.seq, e.at, e.actor, e.actor_kind, e.action, e.outcome, e.agent, e.object_kind, e.object_id, "
        "e.method, e.path, e.status, e.detail, o.outcome, o.status, e.hash FROM audit_events e "
        "LEFT JOIN audit_events o ON o.request_id = e.request_id AND o.outcome IN ('done', 'failed') "
        f"WHERE {' AND '.join(where)} ORDER BY e.seq DESC LIMIT %s", (*args, limit)).fetchall()
    labels = {a: lab for (a, lab) in LABELS.values()}

    def fallback(act: str) -> str:
        """A readable name for a route without a label: its area and its last fixed part."""
        method, _, path = act.partition(" ")
        if not path.startswith("/api/"):
            return act
        parts = [x for x in path.split("/")[2:] if x and not x.startswith("{")]
        verb = {"post": "Changed", "put": "Updated", "delete": "Removed", "patch": "Updated"}.get(method, method)
        return f"{verb} {parts[-1].replace('-', ' ').replace('_', ' ')} ({parts[0]})" if parts else act
    out = []
    for seq, at, who, kind, act, outcome, ag, okind, oid, method, path, status, detail, o_out, o_status, h in rows:
        result = o_out or ("no result recorded" if outcome == "requested" else outcome)
        out.append({"seq": seq, "at": at, "actor": who, "actor_kind": kind, "action": act, "label": labels.get(act) or fallback(act),
                    "outcome": result, "status": o_status or status, "agent": ag, "object_kind": okind,
                    "object_id": oid, "method": method, "path": path, "detail": json.loads(detail), "hash": h})
    return out


def verify(conn) -> dict:
    """Walk the chain from the start. Any edited, removed or reordered row breaks it."""
    db.ensure(conn)
    prev, n = GENESIS, 0
    cur = conn.execute(f"SELECT seq, {', '.join(FIELDS)}, prev_hash, hash FROM audit_events ORDER BY seq")
    for r in cur:
        row = dict(zip(FIELDS, r[1:1 + len(FIELDS)]))
        if r[-2] != prev or _hash(prev, row) != r[-1]:
            return {"intact": False, "events": n, "broken_at": r[0], "head": prev}
        prev, n = r[-1], n + 1
    return {"intact": True, "events": n, "broken_at": None, "head": prev}
