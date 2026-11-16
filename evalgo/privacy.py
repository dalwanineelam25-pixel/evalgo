"""Privacy and the data lifecycle (UX §13.3; Arch §14.2): redaction, retention, deletion.

Redaction uses the same detectors as the Integration Spec's S8 leak check
(evidence/otlp.py), so "what counts as a secret" has one definition. It is
applied wherever W6 code stores or sends text a person didn't type for that
purpose: notification titles and data, webhook payloads, and the activity log's
request summaries. Other workstreams call `redact()` / `redact_obj()` before
storing production traces.

Retention deletes only what a setting names, only after a dry run shows what
would go, and records every deletion in the activity log. The activity log
itself is never deleted (append-only, Arch §14.2).
"""

import re
import time

from evidence.otlp import _CARD, _PATTERNS, _luhn

from evalgo import db

# Detectors a redaction profile can switch on. Secrets are always on: no setting
# can make EvalGo keep or send a credential (AGENTS.md rule 10).
DETECTORS = {
    "secrets": ("API keys, bearer tokens, private keys", ("API key", "bearer token", "private key")),
    "cards": ("Payment card numbers", ()),
    "emails": ("Email addresses", ("email address",)),
    "phones": ("Phone numbers", ()),
}
ALWAYS_ON = ("secrets",)
_PHONE = re.compile(r"(?<!\w)\+?\d[\d ()-]{8,}\d(?!\w)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS privacy_settings (
  id INTEGER PRIMARY KEY CHECK (id = 1), redact TEXT[] NOT NULL, retention JSONB NOT NULL,
  version INTEGER NOT NULL, updated_by TEXT NOT NULL, updated_at DOUBLE PRECISION NOT NULL);
"""
db.register(SCHEMA)

DEFAULT_REDACT = ["secrets", "cards", "emails", "phones"]
# What retention can apply to, in days; None keeps it. The activity log isn't here: it's kept.
RETENTION_CLASSES = {
    "test_conversations": "Test conversations (transcripts of runs)",
    "live_traffic": "Simulated traffic sessions",
    "notifications": "Sent notifications and test deliveries",
    "comments": "Inbox comments",
}


def _mask(label: str) -> str:
    return f"[{label} removed]"


def redact(text: str, on: list[str] | None = None) -> str:
    """The text with every enabled kind of sensitive value replaced by a label."""
    if not isinstance(text, str) or not text:
        return text
    on = set(on if on is not None else active_profile()) | set(ALWAYS_ON)
    for key in on:
        for label in DETECTORS.get(key, ("", ()))[1]:
            text = _PATTERNS[label].sub(_mask(label), text)
    if "cards" in on:
        text = _CARD.sub(lambda m: _mask("card number") if _luhn(re.sub(r"\D", "", m.group())) else m.group(), text)
    if "phones" in on:
        text = _PHONE.sub(lambda m: _mask("phone number") if len(re.sub(r"\D", "", m.group())) >= 10 else m.group(), text)
    return text


def redact_obj(obj, on: list[str] | None = None):
    """A copy of a JSON-like value with every string redacted."""
    on = on if on is not None else active_profile()
    if isinstance(obj, str):
        return redact(obj, on)
    if isinstance(obj, dict):
        return {k: redact_obj(v, on) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v, on) for v in obj]
    return obj


def settings(conn=None) -> dict:
    def read(c):
        row = c.execute("SELECT redact, retention, version, updated_by, updated_at FROM privacy_settings").fetchone()
        if not row:
            return {"redact": DEFAULT_REDACT, "retention": {k: None for k in RETENTION_CLASSES}, "version": 0,
                    "updated_by": None, "updated_at": None}
        return {"redact": list(row[0]), "retention": {k: row[1].get(k) for k in RETENTION_CLASSES},
                "version": row[2], "updated_by": row[3], "updated_at": row[4]}
    if conn is not None:
        return read(conn)
    with db.connect() as c:
        return read(c)


def active_profile() -> list[str]:
    try:
        return settings()["redact"]
    except Exception:  # noqa: BLE001 - the store is unreachable: redact everything (fail closed)
        return list(DETECTORS)


def save_settings(conn, redact_on: list[str], retention: dict, by: str) -> dict:
    unknown = set(redact_on) - set(DETECTORS)
    if unknown:
        raise ValueError(f"unknown redaction: {', '.join(sorted(unknown))}")
    bad = {k for k, d in retention.items() if k not in RETENTION_CLASSES or (d is not None and not 1 <= int(d) <= 3650)}
    if bad:
        raise ValueError("retention is a number of days from 1 to 3650, or kept")
    on = sorted(set(redact_on) | set(ALWAYS_ON))
    cur = settings(conn)
    ret = {k: (int(retention[k]) if retention.get(k) is not None else None) if k in retention else cur["retention"][k]
           for k in RETENTION_CLASSES}
    from psycopg.types.json import Jsonb
    conn.execute("INSERT INTO privacy_settings VALUES (1, %s, %s, 1, %s, %s) ON CONFLICT (id) DO UPDATE SET "
                 "redact = EXCLUDED.redact, retention = EXCLUDED.retention, version = privacy_settings.version + 1, "
                 "updated_by = EXCLUDED.updated_by, updated_at = EXCLUDED.updated_at",
                 (on, Jsonb(ret), by, time.time()))
    return settings(conn)


# --- retention and deletion (Arch §14.2: configurable retention and delete policies) ---------

def _tombstone(obj: dict, reason: str, by: str, now: float) -> dict:
    import hashlib
    import json
    raw = json.dumps(obj, sort_keys=True, default=str).encode()
    return {"scenario": obj.get("scenario"), "content_removed": {
        "at": now, "by": by, "why": reason, "original_sha256": hashlib.sha256(raw).hexdigest()}}


def _kept_releases(conn) -> set[str]:
    """Each agent's latest real-model release: the evidence behind today's decision is never removed."""
    return {r for (r,) in conn.execute(
        "SELECT DISTINCT ON (agent) release_id FROM releases WHERE mode = 'live' AND release->>'mutant' IS NULL "
        "ORDER BY agent, created_at DESC").fetchall()}


# Other workstreams' data a retention class also covers, registered by them:
# PURGERS[cls] = fn(conn, older_than: float | None, agent: str | None, dry_run: bool) -> int (rows affected)
PURGERS: dict = {}


def register_class(cls: str, label: str, purge) -> None:
    """For another workstream's data (e.g. W5's production traces): it then shows under Keep for,
    and retention and deletion call purge(conn, older_than, agent, dry_run) -> count."""
    RETENTION_CLASSES[cls] = label
    PURGERS[cls] = purge


def _targets(conn, cls: str, older_than: float | None, agent: str | None) -> list:
    """What a class covers, oldest first: (kind, key) pairs."""
    from evalgo import store
    args: list = []
    if cls == "test_conversations":
        q = ("SELECT t.release_id, t.trial_id, r.agent FROM trials t JOIN releases r USING (release_id) "
             "WHERE NOT (t.trial ? 'content_removed')")
        if older_than is not None:
            q += " AND r.created_at < %s"
            args.append(older_than)
        if agent:
            q += " AND r.agent = %s"
            args.append(agent)
        keep = _kept_releases(conn) if older_than is not None else set()
        return [("trial", (rid, tid, a)) for rid, tid, a in conn.execute(q, args).fetchall() if rid not in keep]
    if cls == "live_traffic":
        out = []
        for f in sorted((store.REPO / "results" / "live").glob("*/*/conversations/*/trial.json")):
            a = f.parents[3].name
            if (agent and a != agent) or (older_than is not None and f.stat().st_mtime >= older_than):
                continue
            if "content_removed" not in f.read_text()[:200]:
                out.append(("live_file", f))
        return out
    if cls in PURGERS and cls not in ("test_conversations", "live_traffic", "notifications", "comments"):
        return [("purger", None)] * PURGERS[cls](conn, older_than, agent, True)
    if cls == "notifications":
        q = "SELECT id FROM notify_events WHERE true"
        if older_than is not None:
            q += " AND created_at < %s"
            args.append(older_than)
        if agent:
            q += " AND agent = %s"
            args.append(agent)
        return [("notification", i) for (i,) in conn.execute(q, args).fetchall()]
    if cls == "comments":
        q = ("SELECT c.id FROM collab_comments c JOIN inbox i ON i.id = c.item_id WHERE i.status <> 'open' "
             "AND c.kind = 'comment'")
        if older_than is not None:
            q += " AND c.created_at < %s"
            args.append(older_than)
        if agent:
            q += " AND i.agent = %s"
            args.append(agent)
        return [("comment", i) for (i,) in conn.execute(q, args).fetchall()]
    raise ValueError(f"unknown data class {cls}")


def plan(conn, classes: list[str] | None = None, agent: str | None = None, now: float | None = None) -> dict:
    """A dry run: what retention (or a deletion for one agent) would remove, by class."""
    db.ensure(conn)
    now = now or time.time()
    cur = settings(conn)["retention"]
    out = {}
    for cls in classes or list(RETENTION_CLASSES):
        days = cur.get(cls) if agent is None else None
        if agent is None and days is None:
            out[cls] = {"days": None, "count": 0}
            continue
        older = now - days * 86400 if days else None
        out[cls] = {"days": days, "count": len(_targets(conn, cls, older, agent))}
    return out


def apply(conn, by: str, reason: str, classes: list[str] | None = None, agent: str | None = None,
          now: float | None = None) -> dict:
    """Remove what plan() lists. Test-conversation content becomes a tombstone (who, when, why and
    the original's SHA-256) in the store and on disk, so the signed decision still stands and the
    evidence pack shows the content was removed, not lost."""
    import json
    from evalgo import activity, store
    db.ensure(conn)
    now = now or time.time()
    cur = settings(conn)["retention"]
    done: dict[str, int] = {}
    for cls in classes or list(RETENTION_CLASSES):
        days = cur.get(cls) if agent is None else None
        if agent is None and days is None:
            continue
        targets = _targets(conn, cls, now - days * 86400 if days else None, agent)
        if targets and targets[0][0] == "purger":
            PURGERS[cls](conn, now - days * 86400 if days else None, agent, False)
            targets_done = len(targets)
            done[cls] = targets_done
            activity.record(conn, by, "data.deleted", agent=agent, object_kind=cls,
                            detail={"count": targets_done, "why": reason, "days": days})
            continue
        for kind, key in targets:
            if kind == "trial":
                rid, tid, a = key
                trial, ev = conn.execute("SELECT trial, evidence FROM trials WHERE release_id = %s AND trial_id = %s",
                                         (rid, tid)).fetchone()
                t_new, e_new = _tombstone(trial, reason, by, now), _tombstone(ev, reason, by, now)
                from psycopg.types.json import Jsonb
                conn.execute("UPDATE trials SET trial = %s, evidence = %s WHERE release_id = %s AND trial_id = %s",
                             (Jsonb(t_new), Jsonb(e_new), rid, tid))
                folder = store.RELEASES / a / rid / "trials" / tid
                if folder.resolve().is_relative_to(store.RELEASES.resolve()) and folder.is_dir():
                    (folder / "trial.json").write_text(json.dumps(t_new))
                    (folder / "evidence.json").write_text(json.dumps(e_new))
            elif kind == "live_file":
                folder = key.parent
                for f in folder.glob("*.json"):
                    try:
                        obj = json.loads(f.read_text())
                    except ValueError:
                        obj = {}
                    f.write_text(json.dumps(_tombstone(obj if isinstance(obj, dict) else {"items": obj}, reason, by, now)))
            elif kind == "notification":
                conn.execute("DELETE FROM notify_deliveries WHERE event_id = %s", (key,))
                conn.execute("DELETE FROM notify_events WHERE id = %s", (key,))
            elif kind == "comment":
                conn.execute("UPDATE collab_comments SET body = '[removed under the retention policy]', mentions = '{}' "
                             "WHERE id = %s", (key,))
        if cls == "notifications" and days and agent is None:      # what the local test sink received, too
            conn.execute("DELETE FROM notify_sink WHERE received_at < %s", (now - days * 86400,))
        done[cls] = len(targets)
        if targets:
            activity.record(conn, by, "data.deleted", agent=agent, object_kind=cls,
                            detail={"count": len(targets), "why": reason, "days": days})
    return done
