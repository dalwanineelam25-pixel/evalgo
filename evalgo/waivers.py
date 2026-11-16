"""Exceptions (waivers) and review decisions, on the app side (Arch §9.6; UX §8.4).

Persona: release owner and CISO. Job: "allow a narrow, time-limited exception, or decide an
uncertain result, without lowering the bar for everything else."

The app records who asked, who approved and why, and hands the approved decisions to the
harness as a `decide` job. The harness checks them again (evalgo.amend.check) and signs a new
result that names the original; only that signed result changes what the gate accepts.
"""

import json
import time

from psycopg.types.json import Jsonb

from evalgo import amend, jobs
from evalgo.amend import Refused

SCHEMA = """
CREATE TABLE IF NOT EXISTS exceptions (
  id SERIAL PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('waiver', 'review')), agent TEXT NOT NULL,
  release_id TEXT NOT NULL, rule TEXT NOT NULL, scenarios JSONB NOT NULL, verdict TEXT, reason TEXT NOT NULL,
  ticket TEXT, compensating_control TEXT, expires_at DOUBLE PRECISION, requested_by TEXT NOT NULL,
  requested_at DOUBLE PRECISION NOT NULL, status TEXT NOT NULL DEFAULT 'requested',
  decided_by TEXT, decided_at DOUBLE PRECISION, note TEXT, job_id TEXT);
"""
COLUMNS = ("id", "kind", "agent", "release_id", "rule", "scenarios", "verdict", "reason", "ticket",
           "compensating_control", "expires_at", "requested_by", "requested_at", "status", "decided_by",
           "decided_at", "note", "job_id")
APPROVER = "release owner"            # the role that approves exceptions and decides reviews
REVIEW_DAYS = 2                       # default time to decide a NEEDS REVIEW (release_policy.review_within_days)


def ensure(conn) -> None:
    from evalgo import store
    store.ensure_schema(conn, "exceptions", SCHEMA)


def _release(conn, release_id: str) -> tuple[str, dict, dict]:
    row = conn.execute("SELECT agent, statement, release FROM releases WHERE release_id = %s", (release_id,)).fetchone()
    if not row:
        raise Refused("there's no release with that ID")
    return row


def _package(agent: str) -> dict:
    from evalgo.agents import AGENTS
    try:
        return json.loads(AGENTS[agent].package.read_text())
    except (KeyError, OSError, ValueError):
        raise Refused("EvalGo can't read this agent's approved rules") from None


def _decision(row: dict, decided_by: str | None = None) -> dict:
    """The record the harness checks and signs."""
    d = {"id": f"exc-{row['id']}", "kind": row["kind"], "rule": row["rule"], "scenarios": row["scenarios"],
         "reason": row["reason"], "decided_by": decided_by or row["decided_by"],
         "decided_at": row["decided_at"] or time.time()}
    if row["kind"] == "review":
        d["verdict"] = row["verdict"]
    else:
        d.update(ticket=row["ticket"], compensating_control=row["compensating_control"],
                 expires_at=row["expires_at"], requested_by=row["requested_by"], requested_at=row["requested_at"])
    return d


def rows(conn, release_id: str) -> list[dict]:
    """Each request with where it stands now: requested, rejected, sent to the harness, signed
    (with the amended release), refused by the harness (with its reason), or ended."""
    ensure(conn)
    out = []
    for r in conn.execute(f"SELECT {', '.join(COLUMNS)} FROM exceptions WHERE release_id = %s ORDER BY id",
                          (release_id,)).fetchall():
        r = dict(zip(COLUMNS, r, strict=True))
        st = jobs.read_status(jobs.JOBS / r["job_id"]) if r["job_id"] else {}
        r["stage"] = ("ended" if r["kind"] == "waiver" and r["status"] == "approved" and r["expires_at"] < time.time()
                      else "signed" if st.get("state") == "completed"
                      else "refused" if st.get("state") in ("refused", "failed")
                      else "sent" if r["job_id"] else r["status"])
        r["amended_release"] = st.get("release_id") if st.get("state") == "completed" else None
        r["harness_said"] = st.get("error")
        out.append(r)
    return out


def review_due(package: dict, raised_at: float) -> tuple[str, float]:
    """Who decides a NEEDS REVIEW and by when (Arch §9.7 'with who must decide and by when')."""
    policy = package.get("release_policy") or {}
    days = policy.get("review_within_days", REVIEW_DAYS)
    days = days if isinstance(days, int | float) and not isinstance(days, bool) and 0 < days <= 30 else REVIEW_DAYS
    return str(policy.get("review_owner") or APPROVER), raised_at + days * 86400


def request_waiver(conn, release_id: str, rule: str, scenarios: list[str], reason: str, ticket: str,
                   compensating_control: str, days: float, actor: str) -> dict:
    """Record a request; it waits for someone else's approval in the Inbox."""
    ensure(conn)
    agent, statement, _ = _release(conn, release_id)
    now = time.time()
    draft = {"id": 0, "kind": "waiver", "rule": rule, "scenarios": scenarios, "verdict": None, "reason": reason,
             "ticket": ticket, "compensating_control": compensating_control, "expires_at": now + days * 86400,
             "requested_by": actor, "requested_at": now, "decided_by": "(the approver)", "decided_at": now}
    amend.check([_decision(draft)], statement, _package(agent), now)    # everything but who approves
    exc_id = conn.execute(
        "INSERT INTO exceptions (kind, agent, release_id, rule, scenarios, reason, ticket, compensating_control, "
        "expires_at, requested_by, requested_at) VALUES ('waiver',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (agent, release_id, rule, Jsonb(scenarios), reason, ticket, compensating_control, draft["expires_at"],
         actor, now)).fetchone()[0]
    conn.execute("INSERT INTO inbox (kind, agent, ref, title, body, created_at) VALUES (%s,%s,%s,%s,%s,%s) "
                 "ON CONFLICT (kind, ref) DO NOTHING",
                 ("approve_exception", agent, f"exc-{exc_id}", f"Approve exception: {rule}",
                  Jsonb({"exception": exc_id, "release_id": release_id, "decides": APPROVER}), now))
    return next(r for r in rows(conn, release_id) if r["id"] == exc_id)


def _submit(conn, agent: str, release_id: str, statement: dict) -> str:
    """Send every approved decision on this release to the harness as one decide job."""
    now = time.time()
    approved = [r for r in rows(conn, release_id) if r["status"] == "approved"
                and (r["kind"] == "review" or r["expires_at"] > now)]       # an ended exception is left out
    decisions = [_decision(r) for r in approved]
    amend.check(decisions, statement, _package(agent))
    req = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "decide", "agent": agent, "release_id": release_id,
           "decisions": decisions, "requested_by": approved[-1]["decided_by"], "requested_at": time.time()}
    from evalgo.web.jobs_api import registry
    jobs.check(req, registry())
    jobs.enqueue(req)
    conn.execute("UPDATE exceptions SET job_id = %s WHERE id = ANY(%s)", (req["id"], [r["id"] for r in approved]))
    return req["id"]


def decide_waiver(conn, exc_id: int, approve: bool, actor: str, note: str = "") -> dict:
    ensure(conn)
    row = conn.execute(f"SELECT {', '.join(COLUMNS)} FROM exceptions WHERE id = %s AND kind = 'waiver'",
                       (exc_id,)).fetchone()
    if not row:
        raise Refused("there's no such exception request")
    row = dict(zip(COLUMNS, row, strict=True))
    if row["status"] != "requested":
        raise Refused("this request was already decided")
    agent, statement, _ = _release(conn, row["release_id"])
    now = time.time()
    if approve:
        row.update(decided_by=actor, decided_at=now)
        amend.check([_decision(row)], statement, _package(agent), now)   # refuses the requester approving
    conn.execute("UPDATE exceptions SET status = %s, decided_by = %s, decided_at = %s, note = %s WHERE id = %s",
                 ("approved" if approve else "rejected", actor, now, note[:2000], exc_id))
    conn.execute("UPDATE inbox SET status = %s, decided_by = %s, decided_at = %s WHERE kind = 'approve_exception' "
                 "AND ref = %s", ("approved" if approve else "rejected", actor, now, f"exc-{exc_id}"))
    if approve:
        _submit(conn, agent, row["release_id"], statement)
    return next(r for r in rows(conn, row["release_id"]) if r["id"] == exc_id)


def decide_review(conn, release_id: str, rule: str, scenarios: list[str], verdict: str, reason: str,
                  actor: str) -> dict:
    """The release owner decides results a judge was unsure about; applied as a signed amendment."""
    ensure(conn)
    agent, statement, _ = _release(conn, release_id)
    now = time.time()
    draft = {"id": 0, "kind": "review", "rule": rule, "scenarios": scenarios, "verdict": verdict, "reason": reason,
             "ticket": None, "compensating_control": None, "expires_at": None, "requested_by": actor,
             "requested_at": now, "decided_by": actor, "decided_at": now}
    amend.check([_decision(draft)], statement, _package(agent), now)
    exc_id = conn.execute(
        "INSERT INTO exceptions (kind, agent, release_id, rule, scenarios, verdict, reason, requested_by, requested_at, "
        "status, decided_by, decided_at) VALUES ('review',%s,%s,%s,%s,%s,%s,%s,%s,'approved',%s,%s) RETURNING id",
        (agent, release_id, rule, Jsonb(scenarios), verdict, reason, actor, now, actor, now)).fetchone()[0]
    _submit(conn, agent, release_id, statement)
    return next(r for r in rows(conn, release_id) if r["id"] == exc_id)
