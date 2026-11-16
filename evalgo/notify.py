"""Notifications: the one way any part of EvalGo tells a person or a system something
(UX §9.4, §12; Arch §13.1 webhooks, §13.6 events).

    from evalgo import notify
    notify.emit(notify.Event(type="finding.created", title="Refund promised without approval",
                             link="/agents/csm-agent?tab=live", agent="csm-agent", severity="high",
                             to=("pat",), object={"kind": "finding", "id": "F-12", "version": "1"},
                             dedupe_key="csm-agent:refund_promise"))

emit() only records the event and who should get it; delivery happens after, with
retries, so a slow or broken destination never slows or fails the caller.

Local sinks only (decision 009, AGENTS.md rule 10). Nothing here can reach the
internet: every URL must be on this machine, checked when it's saved and again
when it's sent.
  file     one JSON line per event in results/notifications/<name>.jsonl
  email    an .eml file per message in results/notifications/mail/<person>/ (no SMTP)
  slack    a Slack-shaped message (text + blocks) POSTed to a local URL
  webhook  the event POSTed to a local URL, signed per Standard Webhooks
           (https://www.standardwebhooks.com): webhook-id, webhook-timestamp,
           webhook-signature = "v1," + base64(HMAC-SHA256(secret, f"{id}.{ts}.{body}"))

People: urgent things (critical or high severity, an assignment, a mention) go at
once; everything else is bundled into one digest per person (UX §12: "reminders are
not spam"). The same dedupe_key within a day sends once.
"""

import base64
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb

from evalgo import db, privacy, store

OUT = store.REPO / "results" / "notifications"
PUBLIC_URL = "http://127.0.0.1:8080"

# Arch §13.1 webhooks and §13.6 essential events, plus the Inbox's own (UX §12).
EVENT_TYPES = {
    "eval_run.completed": "A run finished",
    "release_check.completed": "A release decision was signed",
    "attestation.issued": "A signed decision was issued",
    "attestation.revoked": "A signed decision was revoked",
    "finding.created": "A new finding or alert",
    "finding.adjudicated": "A finding was confirmed or dismissed",
    "evaluation.drift": "The evaluation itself drifted",
    "instrumentation.coverage_changed": "Tracing coverage changed",
    "profile.approved": "A check plan was approved",
    "judge.calibrated": "A judge was tested",
    "scenario.approved": "A test conversation was approved",
    "proposal.approved": "A proposed change was accepted",
    "pr.linked": "A pull request was linked",
    "fix_outcome.measured": "A fix was measured",
    "review.requested": "A review was requested",
    "review.decided": "A review was decided",
    "inbox.assigned": "Assigned to you",
    "inbox.mentioned": "You were mentioned",
    "inbox.reminder": "Due soon or overdue",
    "inbox.outdated": "A review went out of date",
    "gate.broken": "A release gate stopped being enforced",
    "budget.threshold": "Spend reached a budget threshold",
    "budget.near_cap": "Spend is near the cap",
    "finding.escalated": "A finding was escalated",
    "monitoring.degraded": "Monitoring is degraded",
    "containment.requested": "Containment was requested",
    "guard.denied": "A live guard blocked an action",
    "test.ping": "Test delivery",
}
SEVERITIES = ("info", "low", "medium", "high", "critical")
URGENT_TYPES = {"inbox.assigned", "inbox.mentioned", "gate.broken", "test.ping"}
KINDS = ("file", "email", "slack", "webhook")
RETRY_AFTER = (60, 300, 1800, 7200)      # then the delivery is marked failed
DIGEST_EVERY = 3600

SCHEMA = """
CREATE TABLE IF NOT EXISTS notify_channels (
  id SERIAL PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL UNIQUE, target TEXT NOT NULL,
  events TEXT[] NOT NULL DEFAULT '{}', min_severity TEXT NOT NULL DEFAULT 'info', secret TEXT,
  enabled BOOLEAN NOT NULL DEFAULT TRUE, created_by TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS notify_events (
  id TEXT PRIMARY KEY, type TEXT NOT NULL, agent TEXT, severity TEXT NOT NULL, title TEXT NOT NULL,
  link TEXT NOT NULL, object JSONB NOT NULL, data JSONB NOT NULL, actor TEXT NOT NULL, dedupe_key TEXT,
  created_at DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS notify_events_dedupe ON notify_events (dedupe_key, created_at);
CREATE TABLE IF NOT EXISTS notify_deliveries (
  id SERIAL PRIMARY KEY, event_id TEXT NOT NULL REFERENCES notify_events(id), channel_id INTEGER,
  person TEXT, kind TEXT NOT NULL, target TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  next_at DOUBLE PRECISION NOT NULL, last_error TEXT, sent_at DOUBLE PRECISION, created_at DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS notify_deliveries_due ON notify_deliveries (status, next_at);
CREATE TABLE IF NOT EXISTS notify_prefs (
  person TEXT PRIMARY KEY, kind TEXT NOT NULL, target TEXT NOT NULL, updated_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS notify_sink (
  id SERIAL PRIMARY KEY, channel TEXT NOT NULL, headers JSONB NOT NULL, body JSONB NOT NULL,
  signature_ok BOOLEAN NOT NULL, received_at DOUBLE PRECISION NOT NULL);
"""
db.register(SCHEMA)


class Refused(ValueError):
    """A destination EvalGo won't send to; the reason is shown to the person."""


@dataclass(frozen=True)
class Event:
    type: str                       # a key of EVENT_TYPES
    title: str                      # one plain line
    link: str                       # where the person lands in the app, e.g. "/inbox?item=12"
    agent: str | None = None
    severity: str = "info"          # one of SEVERITIES
    to: tuple[str, ...] = ()        # people (account names) to tell personally
    object: dict = field(default_factory=dict)   # {"kind", "id", "version"}
    data: dict = field(default_factory=dict)     # small; redacted before it's stored
    actor: str = "EvalGo"
    dedupe_key: str | None = None


# --- destinations: only this machine ----------------------------------------------

_LOCAL_NAMES = {"localhost", "host.docker.internal", "app", "evalgo-app"}


def check_local_url(url: str) -> str:
    """The URL if it points at this machine; Refused otherwise (egress is denied by default)."""
    parts = urlsplit(url or "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Refused("Use an http:// or https:// address.")
    host = parts.hostname.lower()
    if parts.username or parts.password:
        raise Refused("Don't put credentials in the address.")
    if host in _LOCAL_NAMES or host.endswith((".localhost", ".test")):
        return url
    try:
        if ipaddress.ip_address(host).is_loopback:
            return url
    except ValueError:
        pass
    raise Refused("EvalGo only sends to this machine (localhost, 127.0.0.1, *.localhost, *.test).")


_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")


def check_target(kind: str, target: str) -> str:
    if kind not in KINDS:
        raise Refused(f"Unknown destination type: {kind}")
    if kind == "file":
        if not _NAME.fullmatch(target or ""):
            raise Refused("A file destination is a short name: lowercase letters, digits and dashes.")
        return target
    if kind == "email":
        if not re.fullmatch(r"[^@\s]+@[^@\s]+", target or ""):
            raise Refused("Enter an email address. Messages are written to a local folder, never sent.")
        return target
    return check_local_url(target)


def new_secret() -> str:
    return "whsec_" + base64.b64encode(secrets.token_bytes(24)).decode()


def sign(secret: str, msg_id: str, ts: int, body: bytes) -> str:
    key = base64.b64decode(secret.removeprefix("whsec_"))
    mac = hmac.new(key, f"{msg_id}.{ts}.".encode() + body, hashlib.sha256).digest()
    return "v1," + base64.b64encode(mac).decode()


def verify_signature(secret: str, headers: dict, body: bytes, tolerance: int = 300, now: float | None = None) -> bool:
    """Standard Webhooks verification, as a receiver does it (used by the local test sink)."""
    try:
        msg_id, ts = headers["webhook-id"], int(headers["webhook-timestamp"])
        if abs((now or time.time()) - ts) > tolerance:
            return False
        expected = sign(secret, msg_id, ts, body).split(",", 1)[1]
        given = [s.split(",", 1)[1] for s in headers["webhook-signature"].split() if s.startswith("v1,")]
        return any(hmac.compare_digest(expected, g) for g in given)
    except (KeyError, ValueError, TypeError):
        return False


# --- channels and preferences ------------------------------------------------------

def add_channel(conn, kind: str, name: str, target: str, by: str, events: list[str] | None = None,
                min_severity: str = "info") -> dict:
    target = check_target(kind, target)
    if not _NAME.fullmatch(name or ""):
        raise Refused("A name is lowercase letters, digits and dashes.")
    unknown = set(events or []) - set(EVENT_TYPES)
    if unknown or min_severity not in SEVERITIES:
        raise Refused("Unknown event type or severity.")
    secret = new_secret() if kind in ("webhook", "slack") else None
    try:
        cid = conn.execute(
            "INSERT INTO notify_channels (kind, name, target, events, min_severity, secret, created_by, created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            (kind, name, target, sorted(events or []), min_severity, secret, by, time.time())).fetchone()[0]
    except Exception as e:  # noqa: BLE001
        if "unique" in str(e).lower():
            raise Refused("A destination with this name exists.") from e
        raise
    return {**channel(conn, cid), "secret": secret}


def channel(conn, cid: int) -> dict | None:
    row = conn.execute("SELECT id, kind, name, target, events, min_severity, enabled, created_by, created_at, "
                       "secret IS NOT NULL FROM notify_channels WHERE id = %s", (cid,)).fetchone()
    if not row:
        return None
    keys = ("id", "kind", "name", "target", "events", "min_severity", "enabled", "created_by", "created_at", "signed")
    return dict(zip(keys, row))


def channels(conn) -> list[dict]:
    return [channel(conn, cid) for (cid,) in conn.execute("SELECT id FROM notify_channels ORDER BY id").fetchall()]


def remove_channel(conn, cid: int) -> bool:
    conn.execute("UPDATE notify_deliveries SET status = 'canceled' WHERE channel_id = %s AND status = 'pending'", (cid,))
    return conn.execute("DELETE FROM notify_channels WHERE id = %s RETURNING id", (cid,)).fetchone() is not None


def set_pref(conn, person: str, kind: str, target: str) -> None:
    if kind not in ("email", "slack", "none"):
        raise Refused("Choose email, Slack or none.")
    target = check_target(kind, target) if kind != "none" else ""
    conn.execute("INSERT INTO notify_prefs VALUES (%s,%s,%s,%s) ON CONFLICT (person) DO UPDATE SET kind = EXCLUDED.kind, "
                 "target = EXCLUDED.target, updated_at = EXCLUDED.updated_at", (person, kind, target, time.time()))


def pref(conn, person: str) -> tuple[str, str]:
    row = conn.execute("SELECT kind, target FROM notify_prefs WHERE person = %s", (person,)).fetchone()
    return (row[0], row[1]) if row else ("email", f"{person}@evalgo.local")


# --- emit ---------------------------------------------------------------------------

def _urgent(ev: Event) -> bool:
    return ev.type in URGENT_TYPES or SEVERITIES.index(ev.severity) >= SEVERITIES.index("high")


def emit(ev: Event, conn=None) -> dict:
    """Record an event and queue it for every subscribed destination and person.
    Returns {"id": event id, "destinations": names it was queued to}.

    Raises ValueError for a programming mistake (unknown type or severity); never for a
    destination that's down, which only shows up in the delivery log."""
    if ev.type not in EVENT_TYPES or ev.severity not in SEVERITIES:
        raise ValueError(f"unknown event type or severity: {ev.type} / {ev.severity}")
    if conn is None:
        with db.connect() as c:
            return emit(ev, c)
    db.ensure(conn)
    now = time.time()
    if ev.dedupe_key:
        dup = conn.execute("SELECT id FROM notify_events WHERE dedupe_key = %s AND created_at > %s ORDER BY created_at "
                           "DESC LIMIT 1", (ev.dedupe_key, now - 86400)).fetchone()
        if dup:
            return {"id": dup[0], "destinations": [], "duplicate": True}
    eid = "evt_" + secrets.token_hex(8)
    conn.execute("INSERT INTO notify_events VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                 (eid, ev.type, ev.agent, ev.severity, privacy.redact(ev.title)[:300], ev.link, Jsonb(ev.object),
                  Jsonb(privacy.redact_obj(ev.data)), ev.actor, ev.dedupe_key, now))
    queued = []
    for cid, name, kind, target, events, min_sev in conn.execute(
            "SELECT id, name, kind, target, events, min_severity FROM notify_channels WHERE enabled").fetchall():
        if (not events or ev.type in events) and SEVERITIES.index(ev.severity) >= SEVERITIES.index(min_sev):
            queued.append(name)
            conn.execute("INSERT INTO notify_deliveries (event_id, channel_id, kind, target, status, next_at, created_at) "
                         "VALUES (%s,%s,%s,%s,'pending',%s,%s)", (eid, cid, kind, target, now, now))
    later = now if _urgent(ev) else _next_digest(now)
    for person in dict.fromkeys(ev.to):
        kind, target = pref(conn, person)
        if kind == "none":
            continue
        conn.execute("INSERT INTO notify_deliveries (event_id, person, kind, target, status, next_at, created_at) "
                     "VALUES (%s,%s,%s,%s,'pending',%s,%s)", (eid, person, kind, target, later, now))
        queued.append(f"{person} ({kind})")
    return {"id": eid, "destinations": queued}


def _next_digest(now: float) -> float:
    return (now // DIGEST_EVERY + 1) * DIGEST_EVERY


# --- delivery -----------------------------------------------------------------------

def _envelope(row) -> dict:
    eid, typ, agent, sev, title, link, obj, data, actor, created = row
    return {"id": eid, "type": typ, "timestamp": created, "agent": agent, "severity": sev, "title": title,
            "link": PUBLIC_URL + link, "object": obj, "actor": actor, "data": data, "source": "evalgo"}


def _post(url: str, body: bytes, headers: dict) -> None:
    check_local_url(url)        # again at send time: a saved URL is never trusted blindly
    req = urllib.request.Request(url, data=body, method="POST", headers={"content-type": "application/json", **headers})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # never through a proxy
    with opener.open(req, timeout=5) as r:
        if r.status >= 300:
            raise OSError(f"HTTP {r.status}")


def _send(kind: str, target: str, events: list[dict], person: str | None, secret: str | None, channel_name: str) -> None:
    if kind == "file":
        OUT.mkdir(parents=True, exist_ok=True)
        with (OUT / f"{target}.jsonl").open("a") as f:
            for e in events:
                f.write(json.dumps(e) + "\n")
        return
    if kind == "email":
        folder = OUT / "mail" / re.sub(r"[^a-z0-9._-]", "_", (person or target).lower())
        folder.mkdir(parents=True, exist_ok=True)
        msg = EmailMessage()
        msg["From"], msg["To"] = "EvalGo <evalgo@evalgo.local>", target
        msg["Subject"] = events[0]["title"] if len(events) == 1 else f"EvalGo: {len(events)} updates"
        msg.set_content("\n\n".join(f"{e['title']}\n{e['link']}" for e in events))
        (folder / f"{int(time.time() * 1000)}-{events[0]['id']}.eml").write_bytes(bytes(msg))
        return
    if kind == "slack":
        payload = {"text": events[0]["title"] if len(events) == 1 else f"EvalGo: {len(events)} updates",
                   "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": f"<{e['link']}|{e['title']}>"}}
                              for e in events]}
        body = json.dumps(payload).encode()
    else:
        body = json.dumps(events[0] if len(events) == 1 else {"type": "digest", "events": events}).encode()
    msg_id, ts = "msg_" + secrets.token_hex(8), int(time.time())
    headers = {"webhook-id": msg_id, "webhook-timestamp": str(ts), "x-evalgo-channel": channel_name}
    if secret:
        headers["webhook-signature"] = sign(secret, msg_id, ts, body)
    _post(target, body, headers)


def deliver_pending(conn=None, now: float | None = None, limit: int = 200) -> dict:
    """Send what's due. Person deliveries that aren't urgent go as one digest per person."""
    if conn is None:
        with db.connect() as c:
            return deliver_pending(c, now, limit)
    db.ensure(conn)
    now = now or time.time()
    rows = conn.execute(
        "SELECT d.id, d.event_id, d.channel_id, d.person, d.kind, d.target, d.attempts, c.secret, c.name "
        "FROM notify_deliveries d LEFT JOIN notify_channels c ON c.id = d.channel_id "
        "WHERE d.status = 'pending' AND d.next_at <= %s ORDER BY d.id LIMIT %s", (now, limit)).fetchall()
    groups: dict = {}
    for r in rows:
        key = ("person", r[3], r[4], r[5]) if r[3] else ("channel", r[0])
        groups.setdefault(key, []).append(r)
    sent = failed = 0
    for group in groups.values():
        ids = [r[0] for r in group]
        events = [_envelope(e) for e in conn.execute(
            "SELECT id, type, agent, severity, title, link, object, data, actor, created_at FROM notify_events "
            "WHERE id = ANY(%s) ORDER BY created_at", ([r[1] for r in group],)).fetchall()]
        first = group[0]
        try:
            _send(first[4], first[5], events, first[3], first[7], first[8] or "person")
            conn.execute("UPDATE notify_deliveries SET status = 'sent', sent_at = %s, attempts = attempts + 1, "
                         "last_error = NULL WHERE id = ANY(%s)", (time.time(), ids))
            sent += len(ids)
        except (OSError, Refused, urllib.error.URLError, ValueError) as e:
            attempts = first[6] + 1
            final = attempts > len(RETRY_AFTER)
            conn.execute("UPDATE notify_deliveries SET status = %s, attempts = %s, last_error = %s, next_at = %s "
                         "WHERE id = ANY(%s)", ("failed" if final else "pending", attempts, str(e)[:300],
                                                now + (0 if final else RETRY_AFTER[attempts - 1]), ids))
            failed += len(ids)
    return {"sent": sent, "failed": failed}


def deliveries(conn, limit: int = 50, status: str | None = None) -> list[dict]:
    q = ("SELECT d.id, e.type, e.title, d.kind, coalesce(c.name, d.person), d.status, d.attempts, d.last_error, "
         "d.sent_at, d.created_at FROM notify_deliveries d JOIN notify_events e ON e.id = d.event_id "
         "LEFT JOIN notify_channels c ON c.id = d.channel_id")
    args: list = []
    if status:
        q += " WHERE d.status = %s"
        args.append(status)
    q += " ORDER BY d.id DESC LIMIT %s"
    keys = ("id", "type", "title", "kind", "to", "status", "attempts", "error", "sent_at", "created_at")
    return [dict(zip(keys, r)) for r in conn.execute(q, (*args, limit)).fetchall()]


def counts(conn) -> dict:
    return dict(conn.execute("SELECT status, count(*) FROM notify_deliveries GROUP BY status").fetchall())


# --- the local test sink: a stand-in for Slack and webhook receivers ----------------

def receive(conn, channel_name: str, headers: dict, body: bytes) -> dict:
    """Store a delivery EvalGo sent to its own local sink, and whether its signature holds."""
    row = conn.execute("SELECT secret FROM notify_channels WHERE name = %s", (channel_name,)).fetchone()
    ok = bool(row and row[0] and verify_signature(row[0], headers, body))
    try:
        parsed = json.loads(body)
    except ValueError:
        parsed = {"unparsed": body[:500].decode(errors="replace")}
    keep = {k: headers[k] for k in ("webhook-id", "webhook-timestamp") if k in headers}
    conn.execute("INSERT INTO notify_sink (channel, headers, body, signature_ok, received_at) VALUES (%s,%s,%s,%s,%s)",
                 (channel_name, Jsonb(keep), Jsonb(parsed), ok, time.time()))
    return {"signature_ok": ok}


def sink(conn, limit: int = 20) -> list[dict]:
    keys = ("id", "channel", "body", "signature_ok", "received_at")
    return [dict(zip(keys, r)) for r in conn.execute(
        "SELECT id, channel, body, signature_ok, received_at FROM notify_sink ORDER BY id DESC LIMIT %s", (limit,)).fetchall()]


def test_channel(conn, channel_id: int, by: str) -> dict:
    """Send one test event to one destination now; report what happened."""
    c = channel(conn, channel_id)
    if not c:
        raise LookupError("No such destination.")
    now = time.time()
    eid = "evt_" + secrets.token_hex(8)
    conn.execute("INSERT INTO notify_events VALUES (%s,'test.ping',NULL,'info',%s,'/settings?section=notifications',"
                 "'{}','{}',%s,NULL,%s)", (eid, f"Test from EvalGo to {c['name']}", by, now))
    conn.execute("INSERT INTO notify_deliveries (event_id, channel_id, kind, target, status, next_at, created_at) "
                 "VALUES (%s,%s,%s,%s,'pending',0,%s)", (eid, channel_id, c["kind"], c["target"], now))
    deliver_pending(conn)
    status, error = conn.execute("SELECT status, last_error FROM notify_deliveries WHERE event_id = %s", (eid,)).fetchone()
    return {"status": status, "error": error}


# --- events from what the harness produced (Arch §13.1 webhooks: run completion, attestation) ---

ANNOUNCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS notify_announced (
  kind TEXT NOT NULL, ref TEXT NOT NULL, at DOUBLE PRECISION NOT NULL, PRIMARY KEY (kind, ref));
"""
db.register(ANNOUNCE_SCHEMA)


def announce(conn=None) -> int:
    """Emit events for results that arrived since the last call: a signed release decision
    (release_check.completed, attestation.issued) and a finished job (eval_run.completed).
    The first call only takes a baseline, so a new install doesn't replay its history."""
    if conn is None:
        with db.connect() as c:
            return announce(c)
    db.ensure(conn)
    from evalgo import jobs
    first = not conn.execute("SELECT 1 FROM notify_announced LIMIT 1").fetchone()
    seen = {(k, r) for k, r in conn.execute("SELECT kind, ref FROM notify_announced").fetchall()}
    now, sent = time.time(), 0
    for rid, agent, decision, ok, mode in conn.execute(
            "SELECT release_id, agent, decision, signature_ok, mode FROM releases ORDER BY created_at").fetchall():
        if ("release", rid) in seen:
            continue
        conn.execute("INSERT INTO notify_announced VALUES ('release', %s, %s) ON CONFLICT DO NOTHING", (rid, now))
        if first:
            continue
        label = decision.replace("_", "-")
        practice = "" if mode == "live" else " (practice run)"
        obj = {"kind": "release", "id": rid}
        emit(Event(type="release_check.completed", title=f"{agent}: {label}{practice}", link=f"/releases/{rid}", agent=agent,
                   severity="high" if decision == "NO_GO" and mode == "live" else "info", object=obj,
                   data={"decision": decision, "mode": mode, "signature_verified": ok}), conn)
        if ok:
            emit(Event(type="attestation.issued", title=f"Signed decision for {agent}: {label}", link=f"/releases/{rid}",
                       agent=agent, object=obj, data={"decision": decision}), conn)
        sent += 1
    for jid in jobs.list_ids():
        if ("job", jid) in seen:
            continue
        j = jobs.read(jid) or {}
        state = (j.get("status") or {}).get("state")
        if state not in jobs.FINAL:
            continue
        conn.execute("INSERT INTO notify_announced VALUES ('job', %s, %s) ON CONFLICT DO NOTHING", (jid, now))
        if first:
            continue
        req = j.get("request") or {}
        emit(Event(type="eval_run.completed", title=f"{req.get('agent')}: {req.get('kind')} job {state}",
                   link=f"/agents/{req.get('agent')}?tab=runs", agent=req.get("agent"),
                   severity="medium" if state in ("failed", "timed_out") else "info",
                   object={"kind": "job", "id": jid}, data={"state": state, "kind": req.get("kind")}), conn)
        sent += 1
    return sent
