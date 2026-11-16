"""Findings: one record per problem, from production and from releases (P6, L3; Arch §10.5;
UX §9.4, §10.1, §15.1).

A finding has evidence, severity, the affected versions, confidence, frequency, an owner and a
status. Repeats of the same problem are one finding (a signature of the agent, the check and the
normalised reason), with linked examples. Statuses: new, investigating, confirmed, dismissed (as a
false positive or inconclusive, with a reason), fix_proposed, resolved. A resolved finding that
happens again is reopened; a dismissed one stays dismissed and counts the repeats.

Every change is an event (who, when, what, why). Notifications and Inbox items go through the
org workstream's modules (evalgo.notify, evalgo.collab) when they're installed.
"""

import hashlib
import json
import re
import time

from evalgo import store
from evalgo.production import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS findings (
  id SERIAL PRIMARY KEY, agent TEXT NOT NULL, signature TEXT NOT NULL, source TEXT NOT NULL,
  check_id TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL,
  severity TEXT NOT NULL, blocking BOOLEAN NOT NULL, confidence TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'new', dismissed_as TEXT, owner TEXT, hypothesis TEXT,
  first_seen DOUBLE PRECISION NOT NULL, last_seen DOUBLE PRECISION NOT NULL, count INTEGER NOT NULL DEFAULT 1,
  since_status INTEGER NOT NULL DEFAULT 0, versions JSONB NOT NULL DEFAULT '[]', examples JSONB NOT NULL DEFAULT '[]',
  notified JSONB NOT NULL DEFAULT '[]', UNIQUE (agent, signature));
CREATE TABLE IF NOT EXISTS finding_events (
  id SERIAL PRIMARY KEY, finding_id INTEGER NOT NULL REFERENCES findings(id), at DOUBLE PRECISION NOT NULL,
  by TEXT NOT NULL, action TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', data JSONB NOT NULL DEFAULT '{}');
"""

_synced: dict[tuple[str, str], str] = {}     # (database, agent) -> the release last turned into findings
STATUSES = ("new", "investigating", "confirmed", "dismissed", "fix_proposed", "resolved")
OPEN = ("new", "investigating", "confirmed", "fix_proposed")
SEVERITY_RANK = {"minor": 1, "major": 2, "critical": 3}
NOTIFY_SEVERITY = {"minor": "medium", "major": "high", "critical": "critical"}
MAX_EXAMPLES = 50
EVALGO = "EvalGo"
# What each action may move a finding from, and to.
MOVES = {
    "acknowledge": (("new",), "investigating"),
    "confirm": (("new", "investigating"), "confirmed"),
    "dismiss": (OPEN, "dismissed"),
    "resolve": (OPEN, "resolved"),
    "reopen": (("dismissed", "resolved"), "new"),
    "fix_proposed": (("new", "investigating", "confirmed"), "fix_proposed"),
}


PAST = {"acknowledge": "acknowledged", "confirm": "confirmed", "dismiss": "dismissed", "resolve": "resolved",
        "reopen": "reopened", "fix_proposed": "fix proposed"}


class Refused(ValueError):
    pass


def ensure(conn) -> None:
    db.ensure(conn, "findings", SCHEMA)


def normalise(why: str) -> str:
    text = re.sub(r"“[^”]*”|\"[^\"]*\"", "…", why.lower())
    return re.sub(r"\d+(\.\d+)?", "#", text)[:160]


RULE_FORMS = ("@production", "@judge")


def cluster_of(check_id: str) -> str | None:
    """A rule's production code check and its judge watch the same rule: one cluster."""
    return check_id.rsplit("@", 1)[0] if check_id.endswith(RULE_FORMS) else None


def signature(agent: str, source: str, check_id: str, kind: str, why: str) -> str:
    rule = cluster_of(check_id)
    if rule:
        return hashlib.sha256(f"{agent}|{source}|rule:{rule}".encode()).hexdigest()[:20]
    # Judges' reasons are free text and vary per conversation: one cluster per judge.
    key = normalise(why) if kind in ("code", "monitor", "release") else ""
    return hashlib.sha256(f"{agent}|{source}|{check_id}|{key}".encode()).hexdigest()[:20]


def confidence_of(kind: str, outcome: str) -> str:
    if kind == "judge":
        return "judge unsure" if outcome == "NEEDS_REVIEW" else "judge opinion"
    return "observed"


def _event(conn, finding_id: int, by: str, action: str, note: str = "", data: dict | None = None) -> None:
    conn.execute("INSERT INTO finding_events (finding_id, at, by, action, note, data) VALUES (%s,%s,%s,%s,%s,%s)",
                 (finding_id, time.time(), by, action, note[:1000], json.dumps(data or {})))


def default_owner(agent: str) -> str:
    try:
        from evalgo import org
        return org.agent_owner(agent)
    except Exception:  # noqa: BLE001 - the org module isn't installed yet: the one local operator
        return "local operator (no login yet)"


def _link(agent: str, finding_id: int) -> str:
    return f"/agents/{agent}?tab=live&lview=findings&finding={finding_id}"


def notify(conn, f: dict, event: str) -> dict:
    """An alert through the org's notification sinks; recorded on the finding either way."""
    try:
        from evalgo import notify as n
        res = n.emit(n.Event(type=event, title=f["title"], link=_link(f["agent"], f["id"]), agent=f["agent"],
                             severity=NOTIFY_SEVERITY[f["severity"]], to=(f["owner"],) if f.get("owner") else (),
                             object={"kind": "finding", "id": str(f["id"]), "version": str(f["count"])},
                             data={"check": f["check_id"], "count": f["count"], "status": f["status"]},
                             dedupe_key=f"finding:{f['id']}:{event}"))
        sent = {"event": event, "at": time.time(), "id": res.get("id"), "destinations": res.get("destinations", [])}
    except Exception as e:  # noqa: BLE001 - delivery must never break scoring; say what happened
        sent = {"event": event, "at": time.time(), "id": None, "destinations": [],
                "note": "notifications aren't installed yet" if isinstance(e, ImportError) else f"not sent: {e}"[:200]}
    conn.execute("UPDATE findings SET notified = notified || %s::jsonb WHERE id = %s", (json.dumps([sent]), f["id"]))
    return sent


def _inbox(f: dict) -> None:
    try:
        from evalgo import collab
        collab.add_item("finding", f["agent"], str(f["id"]), f["title"],
                        {"finding": f["id"], "severity": f["severity"], "check": f["check_id"]}, owner=f.get("owner"))
    except Exception:  # noqa: BLE001 - the Inbox module isn't installed yet; the finding still shows in Improve
        pass


COLUMNS = ("id", "agent", "signature", "source", "check_id", "kind", "title", "detail", "severity", "blocking",
           "confidence", "status", "dismissed_as", "owner", "hypothesis", "first_seen", "last_seen", "count",
           "since_status", "versions", "examples", "notified")


def get(conn, finding_id: int) -> dict | None:
    ensure(conn)
    row = conn.execute(f"SELECT {', '.join(COLUMNS)} FROM findings WHERE id = %s", (finding_id,)).fetchone()
    return dict(zip(COLUMNS, row)) if row else None


def events(conn, finding_id: int) -> list[dict]:
    rows = conn.execute("SELECT at, by, action, note, data FROM finding_events WHERE finding_id = %s ORDER BY id",
                        (finding_id,)).fetchall()
    return [{"at": r[0], "by": r[1], "action": r[2], "note": r[3], "data": r[4]} for r in rows]


def observe(conn, agent: str, source: str, check: dict, outcome: str, why: str, example: dict, version: str,
            min_alert: str = "major") -> dict:
    """Record one failing result. Returns the finding (created, grown, or reopened)."""
    ensure(conn)
    sig = signature(agent, source, check["id"], check["kind"], why)
    now = time.time()
    row = conn.execute("SELECT id, status, examples, versions FROM findings WHERE agent = %s AND signature = %s",
                       (agent, sig)).fetchone()
    if row is None:
        fid = conn.execute(
            "INSERT INTO findings (agent, signature, source, check_id, kind, title, detail, severity, blocking, confidence, "
            "owner, first_seen, last_seen, versions, examples) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (agent, signature) DO NOTHING RETURNING id",
            (agent, sig, source, check["id"], check["kind"], check["title"][:200], why[:300], check["severity"],
             bool(check.get("blocking")), confidence_of(check["kind"], outcome), default_owner(agent), now, now,
             json.dumps([version]), json.dumps([example]))).fetchone()
        if fid:
            _event(conn, fid[0], EVALGO, "created", why, {"example": example})
            f = get(conn, fid[0])
            if SEVERITY_RANK[f["severity"]] >= SEVERITY_RANK.get(min_alert, 2):
                notify(conn, f, "finding.created")
                _inbox(f)        # below the alert threshold it shows in Improve, not in someone's Inbox
            return f
        row = conn.execute("SELECT id, status, examples, versions FROM findings WHERE agent = %s AND signature = %s",
                           (agent, sig)).fetchone()
    fid, status, examples, versions = row
    _corroborate(conn, fid, check, outcome)
    if any(e.get("ref") == example.get("ref") for e in examples):
        return get(conn, fid)   # the same conversation scored again: not a new occurrence
    examples = (examples + [example])[-MAX_EXAMPLES:]
    versions = versions if version in versions else versions + [version]
    conn.execute("UPDATE findings SET count = count + 1, last_seen = %s, examples = %s, versions = %s, "
                 "since_status = since_status + 1 WHERE id = %s", (now, json.dumps(examples), json.dumps(versions), fid))
    if status == "resolved":
        conn.execute("UPDATE findings SET status = 'new', since_status = 0 WHERE id = %s", (fid,))
        _event(conn, fid, EVALGO, "reopened", "it happened again after it was resolved", {"example": example})
        notify(conn, get(conn, fid), "finding.escalated")
    return get(conn, fid)


def _corroborate(conn, fid: int, check: dict, outcome: str) -> None:
    """A code check and a judge on the same rule: the finding says both saw it."""
    current = conn.execute("SELECT confidence FROM findings WHERE id = %s", (fid,)).fetchone()[0]
    mine = confidence_of(check["kind"], outcome)
    if mine == current or "agrees" in current:
        return
    if {mine, current} >= {"observed", "judge opinion"}:
        conn.execute("UPDATE findings SET confidence = 'observed, judge agrees' WHERE id = %s", (fid,))
        _event(conn, fid, EVALGO, "corroborated", f"{check['id']} saw it too")
    elif mine == "observed" and current.startswith("judge"):
        conn.execute("UPDATE findings SET confidence = 'observed' WHERE id = %s", (fid,))
        _event(conn, fid, EVALGO, "corroborated", f"{check['id']} saw it too")


def act(conn, finding_id: int, action: str, by: str, note: str = "", owner: str | None = None,
        dismissed_as: str | None = None) -> dict:
    f = get(conn, finding_id)
    if f is None:
        raise Refused("There's no such finding.")
    if action == "assign":
        if not owner or len(owner) > 120:
            raise Refused("Name who owns it.")
        conn.execute("UPDATE findings SET owner = %s WHERE id = %s", (owner, finding_id))
        _event(conn, finding_id, by, "assigned", note, {"owner": owner})
        _inbox({**f, "owner": owner})
        return get(conn, finding_id)
    if action == "escalate":
        nxt = {"minor": "major", "major": "critical", "critical": "critical"}[f["severity"]]
        conn.execute("UPDATE findings SET severity = %s WHERE id = %s", (nxt, finding_id))
        _event(conn, finding_id, by, "escalated", note, {"from": f["severity"], "to": nxt})
        notify(conn, get(conn, finding_id), "finding.escalated")
        return get(conn, finding_id)
    if action == "hypothesis":
        conn.execute("UPDATE findings SET hypothesis = %s WHERE id = %s", (note[:300] or None, finding_id))
        _event(conn, finding_id, by, "hypothesis", note)
        return get(conn, finding_id)
    if action not in MOVES:
        raise Refused(f"Unknown action {action!r}.")
    allowed, to = MOVES[action]
    if f["status"] not in allowed:
        raise Refused(f"A {f['status'].replace('_', ' ')} finding can't be {to.replace('_', ' ')}.")
    if action == "dismiss":
        if dismissed_as not in ("false_positive", "inconclusive") or not note.strip():
            raise Refused("Say why: a false positive or inconclusive, with a reason.")
    conn.execute("UPDATE findings SET status = %s, dismissed_as = %s, since_status = 0 WHERE id = %s",
                 (to, dismissed_as if action == "dismiss" else None, finding_id))
    _event(conn, finding_id, by, PAST[action], note, {"as": dismissed_as} if dismissed_as else {})
    return get(conn, finding_id)


def listing(conn, agent: str | None = None, status: str | None = None, source: str | None = None,
            limit: int = 200) -> list[dict]:
    ensure(conn)
    where, args = [], []
    if agent:
        where.append("agent = %s")
        args.append(agent)
    if status == "open":
        where.append("status = ANY(%s)")
        args.append(list(OPEN))
    elif status:
        where.append("status = %s")
        args.append(status)
    if source:
        where.append("source = %s")
        args.append(source)
    sql = (f"SELECT {', '.join(COLUMNS)} FROM findings" + (" WHERE " + " AND ".join(where) if where else "") +
           " ORDER BY (status = ANY(%s)) DESC, blocking DESC, "
           "CASE severity WHEN 'critical' THEN 3 WHEN 'major' THEN 2 ELSE 1 END DESC, last_seen DESC LIMIT %s")
    return [dict(zip(COLUMNS, r)) for r in conn.execute(sql, (*args, list(OPEN), limit)).fetchall()]


# --- release findings (the consolidated queue, L3) ---------------------------------------------

def sync_release(conn, agent: str, rules: dict[str, dict]) -> int:
    """Open findings for what failed or couldn't be decided in the agent's latest signed real-model
    release (a practice run only when there's no real one): failing rules, rules left INCOMPLETE,
    and conversations that stopped early. Release findings the latest release no longer shows are
    resolved. Returns how many findings it touched."""
    ensure(conn)
    latest = conn.execute("SELECT release_id FROM releases WHERE agent = %s AND signature_ok "
                          "ORDER BY (mode = 'live') DESC, created_at DESC LIMIT 1", (agent,)).fetchone()
    if not latest or _synced.get((store.DSN, agent)) == latest[0]:
        return 0            # nothing new since the last sync: the release findings are already current
    row = conn.execute("SELECT release_id, gate_result, decision, created_at, digest FROM releases WHERE release_id = %s",
                       (latest[0],)).fetchone()
    release_id, gate, decision, created, digest = row
    touched, seen = 0, set()

    def record(check: dict, outcome: str, why: str, example: dict) -> None:
        nonlocal touched
        seen.add(signature(agent, "release", check["id"], "release", why))
        observe(conn, agent, "release", check, outcome, why,
                {"ref": f"{release_id}/{example.get('trial') or example.get('scenario')}", "release": release_id,
                 "at": created, **example}, (digest or "")[:19])
        touched += 1
    for o in gate.get("outcomes", []):
        if o["outcome"] not in ("FAIL", "INCOMPLETE"):
            continue
        rule = rules.get(o["rule"], {})
        record({"id": o["rule"], "kind": "release", "title": rule.get("statement") or o["rule"],
                "severity": o.get("severity") or rule.get("severity") or "major", "blocking": o.get("severity") == "critical"},
               o["outcome"], f"{o['outcome'].lower()} in a release run", {"trial": o.get("trial"), "scenario": o["scenario"]})
    for issue in gate.get("integrity_issues", []):
        where, _, reason = issue.partition(":") if ":" in issue else ("", "", issue)
        reason = reason.strip()
        if "stopped early" in issue:
            check = {"id": "release.stopped_early", "title": "A test conversation stopped early"}
            example = {"scenario": where}
        elif "passing trial" in issue and where in rules:
            check = {"id": f"release.too_few_trials:{where}",
                     "title": f"Too few passing test conversations: {rules[where].get('statement') or where}"}
            example = {"scenario": None, "rule": where}
        else:
            check = {"id": "release.integrity", "title": "The run's evidence can't be trusted"}
            example = {"scenario": where or None}
        record({**check, "kind": "release", "severity": "major", "blocking": True}, "INCOMPLETE", reason[:200],
               {**example, "trial": None})
    for fid, sig in conn.execute("SELECT id, signature FROM findings WHERE agent = %s AND source = 'release' "
                                 "AND status = ANY(%s)", (agent, list(OPEN))).fetchall():
        if sig not in seen:
            conn.execute("UPDATE findings SET status = 'resolved', since_status = 0 WHERE id = %s", (fid,))
            _event(conn, fid, EVALGO, "resolved", f"it didn't happen in release {release_id}", {"release": release_id})
            touched += 1
    _synced[(store.DSN, agent)] = release_id      # only once it's all recorded: a failure retries next time
    return touched
