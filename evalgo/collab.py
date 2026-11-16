"""Inbox collaboration (UX §12; Arch §12.5): owner, due date, comments, @mentions,
reminders, delegation and Outdated, on top of the Inbox items store.py raises.

Persona: everyone who owes a decision. Job: "see what I owe, by when, with the
evidence; hand it to the right person; never apply an old approval to a new version".

The Inbox stays an indexed view of existing objects (UX §3.3): items live in the
store's `inbox` table; this module keeps only the collaboration around them, in
its own tables. Each kind of item names the approval right it needs (action_for),
and other workstreams render and apply their own kinds through two functions in
their module (HANDLERS):
    inbox_view(kind, body) -> {"question", "why", "source", "link", "severity"}
    decide_inbox(kind, body, decision, by) -> None
"""

import importlib
import re
import time

from psycopg.types.json import Jsonb

from evalgo import auth, db, notify, org, store

SCHEMA = """
CREATE TABLE IF NOT EXISTS collab_items (
  item_id INTEGER PRIMARY KEY, owner TEXT NOT NULL, due_at DOUBLE PRECISION, state TEXT NOT NULL DEFAULT 'assigned',
  outdated_at DOUBLE PRECISION, outdated_why TEXT, updated_by TEXT NOT NULL, updated_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS collab_comments (
  id SERIAL PRIMARY KEY, item_id INTEGER NOT NULL, author TEXT NOT NULL, body TEXT NOT NULL,
  mentions TEXT[] NOT NULL DEFAULT '{}', kind TEXT NOT NULL DEFAULT 'comment', created_at DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS collab_comments_item ON collab_comments (item_id, id);
ALTER TABLE collab_items ALTER COLUMN owner DROP NOT NULL;
"""
db.register(SCHEMA)

STATES = ("assigned", "in_review", "blocked")
# Which approval right each kind of item needs (auth.ACTIONS).
ACTIONS = {
    "confirm_rule": "policy.approve", "confirm_scenario": "scenario.approve", "review_release": "release.review",
    "library_exception": "exception.approve", "library_publish": "standard.publish", "judge_label": "judge.label",
    "finding": "finding.triage", "regression_case": "scenario.approve", "fix_verify": "finding.triage",
    "containment": "live.control",
}
# Kind prefix -> the module that renders and applies it.
HANDLERS = {"library_": "evalgo.library", "judge_": "evalgo.library", "finding": "evalgo.production.inbox",
            "regression_case": "evalgo.production.inbox", "fix_verify": "evalgo.production.inbox",
            "containment": "evalgo.production.inbox"}
DECISIONS = ("approved", "rejected", "dismissed", "confirmed")
DUE_DAYS = {"critical": 2, "major": 5}
DEFAULT_DUE_DAYS = 7
NEWER_RUN = "A newer run of this agent replaced the one under review."
NOT_OUTDATED = "Not outdated: this item isn't tied to a run; the mark was a mistake."
MENTION = re.compile(r"(?<![\w@])@([a-z][a-z0-9._-]{1,39})")


def action_for(kind: str, body: dict | None = None) -> str:
    if kind == "library_publish" and (body or {}).get("object_kind") == "judge":
        return "judge.publish"
    return ACTIONS.get(kind, "policy.approve")     # an unknown kind needs a real approval right


def handler(kind: str):
    mod = next((m for p, m in HANDLERS.items() if kind.startswith(p)), None)
    if not mod:
        return None
    try:
        return importlib.import_module(mod)
    except ImportError:
        return None


def _rule(body: dict) -> dict:
    r = (body or {}).get("rule")
    return r if isinstance(r, dict) else {}


def _default_due(kind: str, body: dict, created: float) -> float:
    sev = _rule(body).get("severity") or (body or {}).get("severity")
    days = 2 if kind == "review_release" else DUE_DAYS.get(sev, DEFAULT_DUE_DAYS)
    return created + days * 86400


def sync(conn) -> None:
    """Give every open item an owner and a due date, once (the agent's owner; the rule's severity)."""
    db.ensure(conn)
    for item_id, kind, agent, body, created in conn.execute(
            "SELECT i.id, i.kind, i.agent, i.body, i.created_at FROM inbox i LEFT JOIN collab_items c ON c.item_id = i.id "
            "WHERE c.item_id IS NULL AND i.status = 'open'").fetchall():
        conn.execute("INSERT INTO collab_items (item_id, owner, due_at, updated_by, updated_at) VALUES (%s,%s,%s,%s,%s) "
                     "ON CONFLICT DO NOTHING",
                     (item_id, org.agent_owner(agent, conn), _default_due(kind, body, created), "EvalGo", time.time()))


def add_item(kind: str, agent: str, ref: str, title: str, body: dict, owner: str | None = None,
             due_at: float | None = None, conn=None) -> int:
    """For other workstreams: raise an Inbox item with its owner and due date. Idempotent on (kind, ref)."""
    if conn is None:
        with db.connect() as c:
            return add_item(kind, agent, ref, title, body, owner, due_at, c)
    db.ensure(conn)
    now = time.time()
    conn.execute("INSERT INTO inbox (kind, agent, ref, title, body, created_at) VALUES (%s,%s,%s,%s,%s,%s) "
                 "ON CONFLICT (kind, ref) DO NOTHING", (kind, agent, ref, title, Jsonb(body), now))
    item_id = conn.execute("SELECT id FROM inbox WHERE kind = %s AND ref = %s", (kind, ref)).fetchone()[0]
    who = owner or org.agent_owner(agent, conn)
    inserted = conn.execute("INSERT INTO collab_items (item_id, owner, due_at, updated_by, updated_at) VALUES (%s,%s,%s,%s,%s) "
                            "ON CONFLICT DO NOTHING RETURNING item_id",
                            (item_id, who, due_at or _default_due(kind, body, now), "EvalGo", now)).fetchone()
    if inserted and who:
        notify.emit(notify.Event(type="inbox.assigned", title=title, link=f"/inbox?item={item_id}", agent=agent,
                                 to=(who,), object={"kind": "inbox_item", "id": str(item_id)}), conn)
    return item_id


def mark_outdated(kind: str, ref: str, why: str, conn=None) -> None:
    if conn is None:
        with db.connect() as c:
            return mark_outdated(kind, ref, why, c)
    db.ensure(conn)
    row = conn.execute("SELECT id, agent, title FROM inbox WHERE kind = %s AND ref = %s", (kind, ref)).fetchone()
    if row:
        _outdate(conn, row[0], row[1], row[2], why)


def _outdate(conn, item_id: int, agent: str, title: str, why: str) -> None:
    sync(conn)
    done = conn.execute("UPDATE collab_items SET outdated_at = %s, outdated_why = %s WHERE item_id = %s AND outdated_at IS NULL "
                        "RETURNING owner", (time.time(), why[:300], item_id)).fetchone()
    if done:
        conn.execute("INSERT INTO collab_comments (item_id, author, body, kind, created_at) VALUES (%s,'EvalGo',%s,'outdated',%s)",
                     (item_id, why[:300], time.time()))
        notify.emit(notify.Event(type="inbox.outdated", title=f"Outdated: {title}", link=f"/inbox?item={item_id}",
                                 agent=agent, to=(done[0],), object={"kind": "inbox_item", "id": str(item_id)},
                                 dedupe_key=f"outdated:{item_id}"), conn)


def close_item(kind: str, ref: str, status: str, by: str, conn=None) -> None:
    if conn is None:
        with db.connect() as c:
            return close_item(kind, ref, status, by, c)
    conn.execute("UPDATE inbox SET status = %s, decided_by = %s, decided_at = %s WHERE kind = %s AND ref = %s AND status = 'open'",
                 (status, by, time.time(), kind, ref))


# --- people working on an item -------------------------------------------------------

def _item(conn, item_id: int):
    row = conn.execute("SELECT id, kind, agent, ref, title, body, status, created_at FROM inbox WHERE id = %s",
                       (item_id,)).fetchone()
    if not row:
        raise LookupError("This item doesn't exist.")
    sync(conn)
    return row


def _account_exists(conn, name: str) -> bool:
    if auth.MODE == "local":
        return name == auth.LOCAL_OPERATOR
    return bool(conn.execute("SELECT 1 FROM auth_users WHERE name = %s AND NOT disabled", (name,)).fetchone())


def assign(conn, item_id: int, owner: str, by: str, note: str = "") -> None:
    _, _, agent, _, title, _, status, _ = _item(conn, item_id)
    if status != "open":
        raise ValueError("This item is already decided.")
    if not _account_exists(conn, owner):
        raise ValueError("No such person.")
    conn.execute("UPDATE collab_items SET owner = %s, state = 'assigned', updated_by = %s, updated_at = %s WHERE item_id = %s",
                 (owner, by, time.time(), item_id))
    conn.execute("INSERT INTO collab_comments (item_id, author, body, kind, created_at) VALUES (%s,%s,%s,'assigned',%s)",
                 (item_id, by, f"Assigned to {owner}" + (f": {note[:500]}" if note else ""), time.time()))
    if owner != by:
        notify.emit(notify.Event(type="inbox.assigned", title=title, link=f"/inbox?item={item_id}", agent=agent,
                                 to=(owner,), actor=by, object={"kind": "inbox_item", "id": str(item_id)}), conn)


def set_due(conn, item_id: int, due_at: float | None, by: str) -> None:
    _item(conn, item_id)
    if due_at is not None and due_at < time.time() - 86400:
        raise ValueError("Pick a date from today on.")
    conn.execute("UPDATE collab_items SET due_at = %s, updated_by = %s, updated_at = %s WHERE item_id = %s",
                 (due_at, by, time.time(), item_id))


def set_state(conn, item_id: int, state: str, by: str) -> None:
    if state not in STATES:
        raise ValueError("Unknown state.")
    _item(conn, item_id)
    conn.execute("UPDATE collab_items SET state = %s, updated_by = %s, updated_at = %s WHERE item_id = %s",
                 (state, by, time.time(), item_id))


def comment(conn, item_id: int, author: str, body: str) -> dict:
    """A comment; each @name of a real account is told."""
    _, _, agent, _, title, _, _, _ = _item(conn, item_id)
    text = (body or "").strip()
    if not 1 <= len(text) <= 4000:
        raise ValueError("A comment is 1 to 4,000 characters.")
    mentioned = [m for m in dict.fromkeys(MENTION.findall(text)) if m != author and _account_exists(conn, m)]
    cid = conn.execute("INSERT INTO collab_comments (item_id, author, body, mentions, created_at) VALUES (%s,%s,%s,%s,%s) "
                       "RETURNING id", (item_id, author, text, mentioned, time.time())).fetchone()[0]
    if mentioned:
        notify.emit(notify.Event(type="inbox.mentioned", title=f"{author} mentioned you: {title}",
                                 link=f"/inbox?item={item_id}", agent=agent, to=tuple(mentioned), actor=author,
                                 object={"kind": "inbox_comment", "id": str(cid)}), conn)
    return {"id": cid, "mentions": mentioned}


def history(conn, item_id: int) -> list[dict]:
    keys = ("id", "author", "body", "mentions", "kind", "at")
    return [dict(zip(keys, r)) for r in conn.execute(
        "SELECT id, author, body, mentions, kind, created_at FROM collab_comments WHERE item_id = %s ORDER BY id",
        (item_id,)).fetchall()]


def delegate_item(conn, item_id: int, giver: auth.Principal, to: str, reason: str) -> None:
    """Hand an item to someone else. If they lack the right to decide it, lend them that one
    right for this agent's team for 7 days (needs accounts; you must hold the right)."""
    _, kind, agent, _, _, body, _, _ = _item(conn, item_id)
    action = action_for(kind, body)
    if not reason.strip():
        raise ValueError("Say why you're handing it over.")
    if auth.MODE == "accounts":
        target = auth._principal(conn, to, "account")
        if target is None:
            raise ValueError("No such person.")
        if not auth.allowed(target, action, agent):
            auth.delegate(conn, giver, to, action, auth.agent_scope(agent) or "org", f"Inbox item {item_id}: {reason}", 7)
    assign(conn, item_id, to, giver.name, reason)


# --- decisions -----------------------------------------------------------------------

def author_of(kind: str, body: dict) -> str:
    """Who asked for this decision; EvalGo when it drafted the item itself."""
    b = body or {}
    return str(b.get("requested_by") or b.get("author") or _rule(b).get("drafted_by") or "EvalGo")


def decide(conn, p: auth.Principal, item_id: int, decision: str, note: str = "") -> dict:
    """Apply a decision with the right permission, independence and version checks (fail closed)."""
    if decision not in DECISIONS:
        raise ValueError("Unknown decision.")
    _, kind, agent, ref, title, body, status, _ = _item(conn, item_id)
    if status != "open":
        raise LookupError("This item was already decided.")
    out = conn.execute("SELECT outdated_at, outdated_why, owner FROM collab_items WHERE item_id = %s", (item_id,)).fetchone()
    if out and out[0] and decision in ("approved", "confirmed"):
        raise PermissionError(f"Outdated: {out[1]}. Approving it would apply an old decision to a new version.")
    if kind == "review_release":
        raise PermissionError("Decide this on the release page, where the signed result is amended.")
    ext = _external_view(kind, body) if handler(kind) else None
    needed = [action_for(kind, body)]
    if ext and ext.get("action") in auth.ACTIONS and ext["action"] not in needed:
        needed.append(ext["action"])          # the owning module's own requirement counts too
    asker = (ext or {}).get("author") or author_of(kind, body)
    for action in needed:
        if not auth.allowed(p, action, agent):
            raise auth.Denied(f"You don't have the right to decide this ({auth.ACTIONS[action][0].lower()}).")
        auth.require_independent(p, asker, action, conn)
    if kind == "confirm_rule":
        if decision not in ("approved", "rejected"):
            raise ValueError("A drafted rule is approved or rejected.")
        from evalgo.discover import record_rule_decision
        record_rule_decision(body["package"], body["rule"]["id"], decision, p.name)
    elif kind == "confirm_scenario":
        if decision not in ("approved", "rejected"):
            raise ValueError("A test conversation is approved or rejected.")
        from evalgo.discover import record_scenario_decision
        record_scenario_decision(body["agent"], body["scenario"], decision, p.name)
    else:
        mod = handler(kind)
        if not mod or not hasattr(mod, "decide_inbox"):
            raise PermissionError("EvalGo can't apply this kind of decision yet, so it stays open.")
        mod.decide_inbox(kind, body, decision, p.name)
    conn.execute("UPDATE inbox SET status = %s, decided_by = %s, decided_at = %s WHERE id = %s AND status = 'open'",
                 (decision, p.name, time.time(), item_id))
    conn.execute("INSERT INTO collab_comments (item_id, author, body, kind, created_at) VALUES (%s,%s,%s,'decision',%s)",
                 (item_id, p.name, f"{decision.capitalize()}" + (f": {note.strip()[:2000]}" if note.strip() else ""),
                  time.time()))
    notify.emit(notify.Event(type="review.decided", title=f"{decision.capitalize()}: {title}", link=f"/inbox?item={item_id}",
                             agent=agent, actor=p.name, to=tuple(x for x in (asker, out[2] if out else None)
                                                                 if x and x not in ("EvalGo", p.name)),
                             object={"kind": "inbox_item", "id": str(item_id)}, data={"decision": decision}), conn)
    if kind == "confirm_rule":
        store.ingest_all()
    left = conn.execute("SELECT count(*) FROM inbox WHERE status = 'open'").fetchone()[0]
    return {"id": item_id, "status": decision, "open_count": left}


# --- reminders -------------------------------------------------------------------------

def remind(conn=None, now: float | None = None) -> int:
    """Tell owners about items due within a day or overdue, at most once a day per item.
    Not urgent, so they're bundled into each person's digest (notify)."""
    if conn is None:
        with db.connect() as c:
            return remind(c, now)
    sync(conn)
    now = now or time.time()
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    sent = 0
    for item_id, agent, title, owner, due in conn.execute(
            "SELECT i.id, i.agent, i.title, c.owner, c.due_at FROM inbox i JOIN collab_items c ON c.item_id = i.id "
            "WHERE i.status = 'open' AND c.outdated_at IS NULL AND c.due_at IS NOT NULL AND c.due_at < %s",
            (now + 86400,)).fetchall():
        overdue = due < now
        r = notify.emit(notify.Event(type="inbox.reminder", title=("Overdue: " if overdue else "Due soon: ") + title,
                                     link=f"/inbox?item={item_id}", agent=agent, severity="medium" if overdue else "low",
                                     to=(owner,), object={"kind": "inbox_item", "id": str(item_id)},
                                     dedupe_key=f"remind:{item_id}:{day}"), conn)
        sent += 0 if r.get("duplicate") else 1
    return sent


# --- the Inbox as people see it ----------------------------------------------------------

def _external_view(kind: str, body: dict) -> dict | None:
    mod = handler(kind)
    if mod and hasattr(mod, "inbox_view"):
        try:
            return mod.inbox_view(kind, body)
        except Exception:  # noqa: BLE001 - shown as an item EvalGo can't render, never hidden
            return None
    return None


def items(conn, p: auth.Principal | None) -> dict:
    """Every item with its owner, due date, thread size and what the viewer may do with it."""
    from evalgo.web import api
    base = api.inbox()
    sync(conn)
    meta = {r[0]: r[1:] for r in conn.execute(
        "SELECT item_id, owner, due_at, state, outdated_at, outdated_why FROM collab_items").fetchall()}
    threads = dict(conn.execute("SELECT item_id, count(*) FROM collab_comments WHERE kind = 'comment' GROUP BY item_id").fetchall())
    raw = {r[0]: r[1:] for r in conn.execute("SELECT id, kind, body, ref FROM inbox").fetchall()}
    now = time.time()
    visible = auth.teams_visible(p)
    independent = auth.independent_actions(conn)
    accounts = {x["name"] for x in people(conn)}
    # Items wrongly marked outdated by a newer run, whose history doesn't say yet that the mark was a mistake.
    mistaken = {r[0] for r in conn.execute(
        "SELECT DISTINCT c.item_id FROM collab_comments c JOIN inbox i ON i.id = c.item_id WHERE c.kind = 'outdated' "
        "AND c.body = %s AND i.kind <> 'review_release' AND NOT EXISTS (SELECT 1 FROM collab_comments x "
        "WHERE x.item_id = c.item_id AND x.kind = 'outdated' AND x.body = %s)", (NEWER_RUN, NOT_OUTDATED)).fetchall()}

    def enrich(item, decided: bool) -> dict | None:
        d = item.model_dump()
        kind, body, ref = raw.get(d["id"], (None, {}, None))
        if visible is not None and not auth.can_see_agent(p, d["agent"]):
            return None
        ext = _external_view(kind, body) if kind and handler(kind) else None
        if ext:
            d.update(kind=kind, question=ext.get("question") or d["question"], why=ext.get("why"),
                     source=ext.get("source"), severity=ext.get("severity"), link=ext.get("link"))
        else:
            d["link"] = f"/releases/{d['release_id']}" if d.get("release_id") else None
        owner, due, state, out_at, out_why = meta.get(d["id"], (None, None, "assigned", None, None))
        owner = owner if owner in accounts else None          # e.g. the local operator, after sign-in was turned on
        if kind != "review_release" and not decided and ((out_at and out_why == NEWER_RUN) or (d["id"] in mistaken and not out_at)):
            # Set by mistake before 17 Nov on items that aren't about one run (findings, cases, fixes): cleared, with a
            # line in the item's history saying so, so they can be decided again. Other "outdated" reasons stand.
            if out_why == NEWER_RUN:
                conn.execute("UPDATE collab_items SET outdated_at = NULL, outdated_why = NULL WHERE item_id = %s", (d["id"],))
                out_at, out_why = None, None
            conn.execute("INSERT INTO collab_comments (item_id, author, body, kind, created_at) VALUES (%s,'EvalGo',%s,'outdated',%s)",
                         (d["id"], NOT_OUTDATED, time.time()))
        if d.get("outdated") and not out_at and not decided:
            _outdate(conn, d["id"], d["agent"], d["question"], NEWER_RUN)
            out_at, out_why = now, NEWER_RUN
        action = (ext or {}).get("action") if (ext or {}).get("action") in auth.ACTIONS else action_for(kind or "", body)
        d.update(item_kind=kind, owner=owner, due_at=due, state=state, overdue=bool(due and due < now and not decided),
                 outdated=bool(d.get("outdated") or out_at), outdated_why=out_why, comments=threads.get(d["id"], 0),
                 needs=action, needs_label=auth.ACTIONS.get(action, ("",))[0],
                 can_decide=bool(p) and auth.allowed(p, action, d["agent"]) and not decided and kind != "review_release",
                 independent=action in independent,
                 asked_by=(ext or {}).get("author") or author_of(kind or "", body),
                 mine=bool(p) and owner == p.name)
        return d
    open_items = [x for x in (enrich(i, False) for i in base.open) if x]
    decided = [x for x in (enrich(i, True) for i in base.decided) if x]
    return {"open": open_items, "decided": decided, "packages_in_use": base.packages_in_use,
            "people": people(conn)}


def people(conn) -> list[dict]:
    """Who items can be assigned to."""
    if auth.MODE == "local":
        return [{"name": auth.LOCAL_OPERATOR, "display": "Local operator"}]
    return [{"name": n, "display": d} for n, d in conn.execute(
        "SELECT name, display FROM auth_users WHERE NOT disabled ORDER BY display").fetchall()]
