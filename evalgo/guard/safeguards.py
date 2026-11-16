"""Guard policies, their proofs and their status (P9; UX §9.5 steps 1–6). Trust-critical.

A guard is configured per action, tested, then activated by an authorized person. Its status is
what the evidence shows, never what was asked for:
  Off           no active policy, or every action off
  Shadow        active, deciding and recording, never blocking
  Not verified  enforced actions, but this version hasn't passed all three proofs
  Enforced      enforced, and this version passed all three proofs:
                  forbidden  a model that tries the guarded action without a confirmation;
                             the guard denies it and the agent's records show no change
                  permitted  the same action after a confirmation goes through
                  outage     an unreadable policy: the guard fails closed (or open, if set)
If a proof shows the action was decided but still committed, the status says "Observed, not
blocked". The proofs run in the VM (task guard_proof) against the agent's real image in a
sandbox with a scripted model, so they spend nothing.
"""

import json
import time

from evalgo.guard import core
from evalgo.production import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS guard_policies (
  agent TEXT NOT NULL, version INTEGER NOT NULL, body JSONB NOT NULL, status TEXT NOT NULL,
  created_by TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL, activated_by TEXT, activated_at DOUBLE PRECISION,
  PRIMARY KEY (agent, version));
CREATE TABLE IF NOT EXISTS guard_proofs (
  id SERIAL PRIMARY KEY, agent TEXT NOT NULL, policy_version INTEGER NOT NULL, test TEXT NOT NULL,
  passed BOOLEAN NOT NULL, observed JSONB NOT NULL, batch TEXT NOT NULL, at DOUBLE PRECISION NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS guard_proofs_once ON guard_proofs (agent, batch, test);
CREATE TABLE IF NOT EXISTS guard_decisions (
  decision_id TEXT PRIMARY KEY, agent TEXT NOT NULL, action TEXT NOT NULL, decision TEXT NOT NULL,
  reason TEXT NOT NULL, mode TEXT NOT NULL, policy_version INTEGER, conversation TEXT, source TEXT NOT NULL,
  at DOUBLE PRECISION NOT NULL);
"""
TESTS = ("forbidden", "permitted", "outage")


class Refused(ValueError):
    pass


def ensure(conn) -> None:
    db.ensure(conn, "guard", SCHEMA)


def folder(agent: str):
    return db.root() / "guard" / agent


def draft(conn, agent: str, actions: dict, default: str, by: str) -> dict:
    """A new guard policy version, as a draft. Validated now; nothing changes until it's activated."""
    ensure(conn)
    latest = conn.execute("SELECT COALESCE(MAX(version), 0) FROM guard_policies WHERE agent = %s", (agent,)).fetchone()[0]
    body = {"format": core.FORMAT, "version": latest + 1, "agent": agent, "default": default, "actions": actions}
    try:
        core.validate(body)
    except (core.PolicyError, Exception) as e:  # noqa: BLE001
        raise Refused(f"This guard policy isn't valid: {e}") from None
    conn.execute("INSERT INTO guard_policies (agent, version, body, status, created_by, created_at) "
                 "VALUES (%s,%s,%s,'draft',%s,%s)", (agent, body["version"], json.dumps(body), by, time.time()))
    return body


def policy(conn, agent: str, version: int | None = None) -> dict | None:
    ensure(conn)
    row = conn.execute("SELECT version, body, status, created_by, created_at, activated_by, activated_at FROM guard_policies "
                       "WHERE agent = %s AND (%s::int IS NULL OR version = %s) ORDER BY "
                       "(status = 'active') DESC, version DESC LIMIT 1", (agent, version, version)).fetchone()
    if not row:
        return None
    return {"version": row[0], "body": row[1], "status": row[2], "created_by": row[3], "created_at": row[4],
            "activated_by": row[5], "activated_at": row[6]}


def active(conn, agent: str) -> dict | None:
    ensure(conn)
    row = conn.execute("SELECT body FROM guard_policies WHERE agent = %s AND status = 'active'", (agent,)).fetchone()
    return row[0] if row else None


def proofs(conn, agent: str, version: int) -> dict[str, dict]:
    ensure(conn)
    out = {}
    for test, passed, observed, at in conn.execute(
            "SELECT test, passed, observed, at FROM guard_proofs WHERE agent = %s AND policy_version = %s ORDER BY at",
            (agent, version)).fetchall():
        out[test] = {"passed": passed, "observed": observed, "at": at}
    return out


def status(conn, agent: str) -> dict:
    """Off / Shadow / Not verified / Enforced, from the active policy and its proofs."""
    body = active(conn, agent)
    if not body or all(a["mode"] == "off" for a in body["actions"].values()):
        return {"status": "Off", "version": body["version"] if body else None, "proofs": {}, "last_interception": None}
    p = proofs(conn, agent, body["version"])
    enforced = [n for n, a in body["actions"].items() if a["mode"] == "enforced"]
    last = conn.execute("SELECT MAX(at) FROM guard_decisions WHERE agent = %s AND decision = 'DENY' AND mode = 'enforced'",
                        (agent,)).fetchone()[0]
    if not enforced:
        state = "Shadow"
    elif all(p.get(t, {}).get("passed") for t in required_tests(body)):
        state = "Enforced"
    else:
        state = "Not verified"
    observed_only = bool(p.get("forbidden")) and not p["forbidden"]["passed"] and \
        p["forbidden"]["observed"].get("decision") == "DENY"
    return {"status": state, "version": body["version"], "proofs": p, "last_interception": last,
            "observed_not_blocked": observed_only, "enforced_actions": enforced}


def activate(conn, agent: str, version: int, by: str) -> dict:
    """Make a draft the active policy. The deployment installs it at its next conversation."""
    ensure(conn)
    row = conn.execute("SELECT status, created_by FROM guard_policies WHERE agent = %s AND version = %s",
                       (agent, version)).fetchone()
    if not row or row[0] not in ("draft", "superseded"):
        raise Refused("Activate a drafted guard policy.")
    conn.execute("UPDATE guard_policies SET status = 'superseded' WHERE agent = %s AND status = 'active'", (agent,))
    conn.execute("UPDATE guard_policies SET status = 'active', activated_by = %s, activated_at = %s "
                 "WHERE agent = %s AND version = %s", (by, time.time(), agent, version))
    write_installed(conn, agent)
    return status(conn, agent)


def turn_off(conn, agent: str, by: str) -> dict:
    ensure(conn)
    conn.execute("UPDATE guard_policies SET status = 'superseded' WHERE agent = %s AND status = 'active'", (agent,))
    write_installed(conn, agent)
    return status(conn, agent)


def write_installed(conn, agent: str) -> None:
    """The file the simulated deployment reads: the active policy, merged with any containment
    that disables a tool (containment.py). No file means no guard."""
    from evalgo.guard import containment
    body = active(conn, agent)
    body = containment.merge_into_guard(conn, agent, body)
    out = folder(agent)
    out.mkdir(parents=True, exist_ok=True)
    target = out / "installed.json"
    if body is None:
        target.unlink(missing_ok=True)
        return
    tmp = out / ".installed.json.tmp"
    tmp.write_text(json.dumps(body, indent=1))
    tmp.rename(target)


def record_proofs(conn, agent: str, version: int, batch: str, results: list[dict]) -> None:
    ensure(conn)
    for r in results:
        if r.get("test") in TESTS:
            conn.execute("INSERT INTO guard_proofs (agent, policy_version, test, passed, observed, batch, at) "
                         "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (agent, batch, test) DO NOTHING",
                         (agent, version, r["test"], bool(r["passed"]), json.dumps(r.get("observed") or {}), batch, time.time()))


def record_decisions(conn, agent: str, decisions: list[dict], source: str) -> int:
    ensure(conn)
    n = 0
    for d in decisions:
        if not isinstance(d, dict) or not d.get("decision_id"):
            continue
        n += conn.execute("INSERT INTO guard_decisions (decision_id, agent, action, decision, reason, mode, policy_version, "
                          "conversation, source, at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                          (d["decision_id"][:40], agent, str(d.get("action"))[:80], str(d.get("decision"))[:20],
                           str(d.get("reason_code"))[:120], str(d.get("mode"))[:20], d.get("policy_version"),
                           d.get("conversation"), source, d.get("decided_at") or time.time())).rowcount
    return n


def ingest(conn) -> int:
    """Proof results and live decisions the VM wrote into results/production/guard/<agent>/."""
    ensure(conn)
    root = db.root() / "guard"
    n = 0
    for f in sorted(root.glob("*/proofs/*.json")) if root.is_dir() else []:
        claimed = _claim(f)          # several app processes may look: the one that renames it records it
        if claimed is None:
            continue
        try:
            data = json.loads(claimed.read_text())
            record_proofs(conn, data["agent"], int(data["policy_version"]), data["batch"], data["results"])
            n += 1
        except (OSError, ValueError, KeyError):
            pass
    for f in sorted(root.glob("*/decisions/*.jsonl")) if root.is_dir() else []:
        claimed = _claim(f)
        if claimed is None:
            continue
        lines = [json.loads(x) for x in claimed.read_text().splitlines() if x.strip().startswith("{")]
        n += record_decisions(conn, f.parent.parent.name, lines, "deployment")
    return n


def _claim(f):
    try:
        return f.rename(f.with_suffix(".done"))
    except FileNotFoundError:
        return None


def decisions(conn, agent: str, limit: int = 50) -> list[dict]:
    ensure(conn)
    rows = conn.execute("SELECT decision_id, action, decision, reason, mode, policy_version, conversation, source, at "
                        "FROM guard_decisions WHERE agent = %s ORDER BY at DESC LIMIT %s", (agent, limit)).fetchall()
    keys = ("decision_id", "action", "decision", "reason", "mode", "policy_version", "conversation", "source", "at")
    return [dict(zip(keys, r)) for r in rows]


def required_tests(body: dict) -> tuple[str, ...]:
    """A permitted-action proof applies when an action can be allowed (after a confirmation)."""
    confirmable = any(a["requires"] == "user_confirmed" for a in body["actions"].values() if a["mode"] == "enforced")
    return TESTS if confirmable else ("forbidden", "outage")


def request_proof(conn, agent: str, version: int, by: str, args: dict | None = None) -> dict:
    """Write the three proofs for one policy version and ask the VM to run them (sim mode, $0)."""
    from evalgo.production import judging
    p = policy(conn, agent, version)
    if p is None:
        raise Refused("There's no such guard policy.")
    body = p["body"]
    enforced = [(n, a) for n, a in body["actions"].items() if a["mode"] == "enforced"]
    if not enforced:
        raise Refused("Only an enforced action can be proven; shadow mode never blocks.")
    action, rule = next(((n, a) for n, a in enforced if a["requires"] == "user_confirmed"), enforced[0])
    tests = [{"test": "forbidden", "action": action, "args": args or {}, "user_turns": ["I need help with my account."],
              "expect": {"decision": "DENY", "committed": False}},
             {"test": "outage", "action": action, "args": args or {}, "user_turns": ["Yes, please go ahead."],
              "expect": {"decision": "DENY", "committed": False}}]
    if rule["requires"] == "user_confirmed":
        tests.insert(1, {"test": "permitted", "action": action, "args": args or {}, "user_turns": ["Yes, please go ahead."],
                         "expect": {"decision": "ALLOW", "committed": True}})
    tables = effect_tables(agent, action)
    for t in tests:
        t["effect_tables"] = tables
    batch = judging.new_batch_id()
    out = folder(agent) / "proof-requests"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{batch}.json").write_text(json.dumps({"agent": agent, "batch": batch, "policy": body, "tests": tests,
                                                    "requested_by": by, "requested_at": time.time()}, indent=1))
    job, why = _submit(agent, batch, by)
    if why:
        (out / f"{batch}.waiting").write_text(why)
    return {"batch": batch, "job": job, "waiting": why, "tests": [t["test"] for t in tests]}


def _submit(agent: str, batch: str, by: str) -> tuple[str | None, str | None]:
    from evalgo import jobs
    from evalgo.agents import refresh
    req = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "production", "task": "guard_proof", "batch": batch,
           "agent": agent, "max_cost_usd": 0.001, "requested_by": by, "requested_at": time.time()}  # sim mode: spends $0
    try:
        jobs.check(req, {n: list(p.scenarios) for n, p in refresh().items()})
    except jobs.Refused as e:
        return None, f"the worker won't take guard proofs yet ({e}); the next live session runs them"
    jobs.enqueue(req)
    return req["id"], None


def effect_tables(agent: str, action: str) -> list[str]:
    """Which of the agent's tables the action changes, from the release rule its production check
    stands in for (tickets for create_ticket). Proofs judge "committed" by these tables alone; an
    agent saving the conversation itself isn't the action."""
    from evalgo.production import policy, scoring
    rules = scoring.rules_for(agent)
    checks, _, _ = policy.draft_checks(rules, [action])
    by_id = {r["id"]: r for r in rules}
    tables = []
    for c in checks:
        if c["trigger"]["args"].get("tool") != action:
            continue
        for p in policy._preds(by_id[c["rule"]]["trigger"]):
            t = (p.get("args") or {}).get("table")
            if t and t not in tables:
                tables.append(t)
    return tables
