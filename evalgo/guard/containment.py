"""L5 containment: pause or restrict a deployed agent through a supported adapter (P10; Arch §10.5;
UX §9.6). Trust-critical.

The only control plane EvalGo owns here is the simulated deployment (evalgo/live.py). Its adapter
supports: pause (new conversations go to a person), disable_tool (the guard denies that tool),
and resume (undo). A request shows its blast radius, rollback and a dry run before anyone approves
it; approval needs the live-control right. What's shown afterwards is the deployment's reported
state and what the traffic shows, never just that the request was sent:
  requested -> approved (written to the control file) -> applied (the deployment says so)
            -> verified (the traffic shows it: no new agent conversations, or the tool denied)
There's no universal kill switch: an agent EvalGo doesn't run can't be contained from here.
"""

import json
import time

from evalgo.production import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS containment (
  id SERIAL PRIMARY KEY, agent TEXT NOT NULL, action TEXT NOT NULL, target TEXT, status TEXT NOT NULL,
  reason TEXT NOT NULL, finding_id INTEGER, requested_by TEXT NOT NULL, requested_at DOUBLE PRECISION NOT NULL,
  decided_by TEXT, decided_at DOUBLE PRECISION, preview JSONB NOT NULL, applied JSONB, verified JSONB);
"""
ACTIONS = {"pause": "Pause the deployment (route new conversations to a person)",
           "disable_tool": "Disable one tool (the guard denies it)",
           "resume": "Undo: resume and re-enable everything"}


class Refused(ValueError):
    pass


def ensure(conn) -> None:
    db.ensure(conn, "containment", SCHEMA)


def control_dir():
    return db.root() / "control"


def _row(conn, cid: int) -> dict | None:
    row = conn.execute("SELECT id, agent, action, target, status, reason, finding_id, requested_by, requested_at, decided_by, "
                       "decided_at, preview, applied, verified FROM containment WHERE id = %s", (cid,)).fetchone()
    keys = ("id", "agent", "action", "target", "status", "reason", "finding_id", "requested_by", "requested_at",
            "decided_by", "decided_at", "preview", "applied", "verified")
    return dict(zip(keys, row)) if row else None


def listing(conn, agent: str) -> list[dict]:
    ensure(conn)
    refresh(conn, agent)
    return [_row(conn, r[0]) for r in conn.execute("SELECT id FROM containment WHERE agent = %s ORDER BY id DESC",
                                                   (agent,)).fetchall()]


def supported(agent: str) -> bool:
    """Only an agent EvalGo runs a (simulated) deployment for has a control plane here."""
    from evalgo.agents import refresh as agents
    return agent in agents()


def preview(conn, agent: str, action: str, target: str | None) -> dict:
    since = time.time() - 86400
    n = conn.execute("SELECT COUNT(*) FROM prod_conversations WHERE agent = %s AND first_ns >= %s",
                     (agent, int(since * 1e9))).fetchone()[0]
    uses = 0
    if target:
        uses = conn.execute("SELECT COUNT(*) FROM prod_conversations WHERE agent = %s AND first_ns >= %s AND "
                            "metrics->'tools' ? %s", (agent, int(since * 1e9), target)).fetchone()[0]
    return {"conversations_last_24h": n, "using_tool_last_24h": uses,
            "blast_radius": (f"every new conversation ({n} in the last 24 hours) goes to a person" if action == "pause" else
                             f"{target} is denied; {uses} of {n} conversations used it in the last 24 hours"
                             if action == "disable_tool" else "the deployment returns to normal"),
            "rollback": "Resume undoes it" if action != "resume" else "Pause or disable again",
            "dry_run": {"would_set": state_after(conn, agent, action, target)}, "adapter": "simulated deployment"}


def state_after(conn, agent: str, action: str, target: str | None) -> dict:
    cur = wanted(conn, agent)
    if action == "pause":
        return {**cur, "paused": True}
    if action == "disable_tool":
        return {**cur, "disabled_tools": sorted(set(cur["disabled_tools"]) | {target})}
    return {"paused": False, "disabled_tools": []}


def wanted(conn, agent: str) -> dict:
    """The control state approved requests add up to."""
    ensure(conn)
    state = {"paused": False, "disabled_tools": []}
    for action, target in conn.execute("SELECT action, target FROM containment WHERE agent = %s AND status IN "
                                       "('approved', 'applied', 'verified') ORDER BY id", (agent,)).fetchall():
        if action == "pause":
            state["paused"] = True
        elif action == "disable_tool":
            state["disabled_tools"] = sorted(set(state["disabled_tools"]) | {target})
        elif action == "resume":
            state = {"paused": False, "disabled_tools": []}
    return state


def request(conn, agent: str, action: str, target: str | None, reason: str, by: str, finding_id: int | None = None) -> dict:
    ensure(conn)
    if action not in ACTIONS:
        raise Refused(f"Choose one of: {', '.join(ACTIONS)}.")
    if not supported(agent):
        raise Refused("EvalGo doesn't run this agent's deployment, so it can't contain it from here.")
    if action == "disable_tool" and not (target and len(target) <= 80):
        raise Refused("Name the tool to disable.")
    if not reason.strip():
        raise Refused("Say why.")
    cid = conn.execute("INSERT INTO containment (agent, action, target, status, reason, finding_id, requested_by, requested_at, "
                       "preview) VALUES (%s,%s,%s,'requested',%s,%s,%s,%s,%s) RETURNING id",
                       (agent, action, target if action == "disable_tool" else None, reason[:500], finding_id, by,
                        time.time(), json.dumps(preview(conn, agent, action, target)))).fetchone()[0]
    try:
        from evalgo import collab, notify
        collab.add_item("containment", agent, str(cid), f"Containment requested: {ACTIONS[action]}",
                        {"containment": cid, "action": action, "target": target}, conn=conn)
        notify.emit(notify.Event(type="containment.requested", title=f"{agent}: {ACTIONS[action]}", agent=agent,
                                 link=f"/agents/{agent}?tab=live&lview=safeguards", severity="high",
                                 object={"kind": "containment", "id": str(cid)}, actor=by), conn)
    except Exception:  # noqa: BLE001 - the request stands; it shows in Safeguards
        pass
    return _row(conn, cid)


def decide(conn, cid: int, decision: str, by: str) -> dict:
    c = _row(conn, cid)
    if c is None:
        raise Refused("There's no such request.")
    if c["status"] != "requested" or decision not in ("approve", "reject"):
        raise Refused("Approve or reject a pending request.")
    conn.execute("UPDATE containment SET status = %s, decided_by = %s, decided_at = %s WHERE id = %s",
                 ("approved" if decision == "approve" else "rejected", by, time.time(), cid))
    if decision == "approve":
        write_control(conn, c["agent"])
    return _row(conn, cid)


def write_control(conn, agent: str) -> None:
    out = control_dir()
    out.mkdir(parents=True, exist_ok=True)
    latest = conn.execute("SELECT MAX(id) FROM containment WHERE agent = %s AND status IN ('approved', 'applied', 'verified')",
                          (agent,)).fetchone()[0]
    body = {**wanted(conn, agent), "request": latest, "written_at": time.time()}
    tmp = out / f".{agent}.json.tmp"
    tmp.write_text(json.dumps(body))
    tmp.rename(out / f"{agent}.json")
    from evalgo.guard import safeguards
    safeguards.write_installed(conn, agent)   # a disabled tool is enforced by the guard


def merge_into_guard(conn, agent: str, body: dict | None) -> dict | None:
    """A disabled tool becomes an enforced deny in the installed guard policy."""
    disabled = wanted(conn, agent)["disabled_tools"]
    if not disabled:
        return body
    from evalgo.guard import core
    base = body or {"format": core.FORMAT, "version": 1, "agent": agent, "default": "allow", "actions": {}}
    actions = dict(base["actions"])
    for t in disabled:
        actions[t] = {"mode": "enforced", "requires": "deny", "on_error": "fail_closed"}
    return {**base, "actions": actions}


def refresh(conn, agent: str) -> None:
    """Applied: the deployment reported the state. Verified: the traffic after it shows the effect."""
    try:
        state = json.loads((control_dir() / f"{agent}.state.json").read_text())
    except (OSError, ValueError):
        state = None
    for c in [_row(conn, r[0]) for r in conn.execute(
            "SELECT id FROM containment WHERE agent = %s AND status IN ('approved', 'applied')", (agent,)).fetchall()]:
        if state and (state.get("request") or 0) >= c["id"] and c["status"] == "approved":
            conn.execute("UPDATE containment SET status = 'applied', applied = %s WHERE id = %s", (json.dumps(state), c["id"]))
            c["status"], c["applied"] = "applied", state
        if c["status"] != "applied":
            continue
        since = int((c["applied"] or {}).get("applied_at", time.time()) * 1e9)
        proof = None
        if c["action"] == "pause":
            served = conn.execute("SELECT COUNT(*) FROM prod_conversations WHERE agent = %s AND first_ns >= %s",
                                  (agent, since)).fetchone()[0]
            held = (c["applied"] or {}).get("held_since_applied", 0)
            if held and not served:
                proof = {"held_for_a_person": held, "agent_conversations_since": 0}
        elif c["action"] == "disable_tool":
            row = conn.execute("SELECT COUNT(*) FILTER (WHERE decision = 'DENY'), COUNT(*) FROM guard_decisions "
                               "WHERE agent = %s AND action = %s AND at >= %s", (agent, c["target"], since / 1e9)).fetchone()
            if row[1] and row[0] == row[1]:
                proof = {"denied": row[0], "attempts": row[1]}
        elif c["action"] == "resume":
            served = conn.execute("SELECT COUNT(*) FROM prod_conversations WHERE agent = %s AND first_ns >= %s",
                                  (agent, since)).fetchone()[0]
            if served:
                proof = {"agent_conversations_since": served}
        if proof:
            conn.execute("UPDATE containment SET status = 'verified', verified = %s WHERE id = %s",
                         (json.dumps({**proof, "at": time.time()}), c["id"]))
