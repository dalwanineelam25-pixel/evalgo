"""When evaluations run on their own (R5; Arch §8.4–8.5).

Persona: engineer and release owner. Job: "re-check the agent when it changes, and on a schedule,
without me remembering to."

Every schedule is off until someone turns it on. A schedule only queues an ordinary job through
the same request check the worker applies, so it can't do anything a person couldn't start from
the app; the worker still checks the job, its own limits and the spend ledger. A real-model run
started by a schedule is small and capped (MAX_SCHEDULED_USD), and nothing is queued while the
agent already has a job waiting or running.

  on change   what the next run would be judged on changed (code, rules or golden set)
              → a quick check (suite fast: 1 conversation each; never approves a release)
  daily/weekly at an hour (UTC) → a full evaluation
  backfill    weekly → re-score the latest run's stored conversations with today's rules (rescore)
"""

import hashlib
import json
import time

from evalgo import jobs

SCHEMA = """
CREATE TABLE IF NOT EXISTS schedules (
  agent TEXT NOT NULL, trigger TEXT NOT NULL CHECK (trigger IN ('change', 'daily', 'weekly', 'backfill')),
  enabled BOOLEAN NOT NULL DEFAULT FALSE, hour INTEGER NOT NULL DEFAULT 2, weekday INTEGER NOT NULL DEFAULT 0,
  mode TEXT NOT NULL DEFAULT 'sim', max_cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0.01,
  fingerprint TEXT, last_at DOUBLE PRECISION, last_job TEXT, set_by TEXT, set_at DOUBLE PRECISION,
  PRIMARY KEY (agent, trigger));
"""
TRIGGERS = ("change", "daily", "weekly", "backfill")
MAX_SCHEDULED_USD = 0.05      # the most one scheduled real-model run may spend
RESERVE_USD = 0.20            # scheduled real-model runs stop when less than this is left
REQUESTED_BY = "EvalGo schedule"


def ensure(conn) -> None:
    from evalgo import store
    store.ensure_schema(conn, "schedules", SCHEMA)


def fingerprint(profile) -> str:
    """What the next run would be judged on: the code version, the rules and the golden set."""
    from evalgo.compare import now_identity
    now = now_identity(profile)
    return hashlib.sha256(json.dumps([now["commit"], now["package_sha256"], now["scenarios"]],
                                     sort_keys=True).encode()).hexdigest()[:16]


def list_for(conn, agent: str) -> list[dict]:
    ensure(conn)
    have = {r[0]: r for r in conn.execute(
        "SELECT trigger, enabled, hour, weekday, mode, max_cost_usd, last_at, last_job, set_by, set_at "
        "FROM schedules WHERE agent = %s", (agent,)).fetchall()}
    keys = ("trigger", "enabled", "hour", "weekday", "mode", "max_cost_usd", "last_at", "last_job", "set_by", "set_at")
    default = lambda t: (t, False, 2, 0, "sim", 0.01, None, None, None, None)  # noqa: E731
    return [dict(zip(keys, have.get(t, default(t)), strict=True)) for t in TRIGGERS]


def set_schedule(conn, agent: str, trigger: str, enabled: bool, hour: int, weekday: int, mode: str,
                 max_cost_usd: float, actor: str) -> dict:
    if trigger not in TRIGGERS:
        raise ValueError("unknown schedule")
    if not (0 <= hour <= 23 and 0 <= weekday <= 6):
        raise ValueError("hour is 0–23 and weekday 0–6 (Monday is 0)")
    if mode not in ("sim", "live"):
        raise ValueError("mode is practice (sim) or real model (live)")
    if not 0 < max_cost_usd <= MAX_SCHEDULED_USD:
        raise ValueError(f"a scheduled run may spend at most ${MAX_SCHEDULED_USD}")
    ensure(conn)
    conn.execute(
        "INSERT INTO schedules (agent, trigger, enabled, hour, weekday, mode, max_cost_usd, set_by, set_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (agent, trigger) DO UPDATE SET enabled = EXCLUDED.enabled, "
        "hour = EXCLUDED.hour, weekday = EXCLUDED.weekday, mode = EXCLUDED.mode, max_cost_usd = EXCLUDED.max_cost_usd, "
        "set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at",
        (agent, trigger, enabled, hour, weekday, mode, max_cost_usd, actor, time.time()))
    return next(s for s in list_for(conn, agent) if s["trigger"] == trigger)


def _busy(agent: str) -> bool:
    return any((job := jobs.read(j)) and job["request"]["agent"] == agent and job["status"].get("state", "queued")
               in jobs.ACTIVE for j in jobs.list_ids()[:100])


def _due(s: dict, now: float, last: float | None) -> bool:
    t = time.gmtime(now)
    if s["trigger"] in ("daily", "weekly", "backfill"):
        if t.tm_hour != s["hour"] or (s["trigger"] != "daily" and t.tm_wday != s["weekday"]):
            return False
        return not last or now - last > 3600 * 2          # once in that hour
    return False


def _request(agent: str, s: dict, profile, left_usd: float | None) -> dict | None:
    """The job a schedule would queue now, or None when it shouldn't (practice impossible, budget low)."""
    req = {"format": jobs.FORMAT, "id": jobs.new_id(), "agent": agent, "requested_by": REQUESTED_BY,
           "requested_at": time.time()}
    if s["trigger"] == "backfill":
        return {**req, "kind": "rescore"}
    scenarios = list(profile.scenarios)
    if not scenarios:
        return None
    live = s["mode"] == "live"
    if live and (left_usd is None or left_usd - s["max_cost_usd"] < RESERVE_USD):
        return None
    if not live:
        scripted = all(json.loads(p.read_text()).get("model_script") for p in profile.scenarios.values())
        if not scripted:
            return None
    fast = s["trigger"] == "change"
    return {**req, "kind": "release", "mode": s["mode"], "trials": 1 if fast else 10, "scenarios": scenarios,
            **({"suite": "fast"} if fast else {}), **({"max_cost_usd": s["max_cost_usd"]} if live else {})}


def tick(conn, now: float | None = None) -> list[str]:
    """One pass over every enabled schedule; returns the jobs queued."""
    from evalgo.agents import refresh
    ensure(conn)
    now = now or time.time()
    snap = jobs.ledger_snapshot() or {}
    queued = []
    profiles = refresh()
    registry = {n: list(p.scenarios) for n, p in profiles.items()}
    for agent, trigger, enabled, hour, weekday, mode, cost, fp, last in conn.execute(
            "SELECT agent, trigger, enabled, hour, weekday, mode, max_cost_usd, fingerprint, last_at FROM schedules "
            "WHERE enabled").fetchall():
        profile = profiles.get(agent)
        if not profile:
            continue
        s = {"trigger": trigger, "hour": hour, "weekday": weekday, "mode": mode, "max_cost_usd": cost}
        if trigger == "change":
            current = fingerprint(profile)
            if fp is None:                    # first look: remember, don't run
                conn.execute("UPDATE schedules SET fingerprint = %s WHERE agent = %s AND trigger = %s",
                             (current, agent, trigger))
                continue
            if current == fp:
                continue
        elif not _due(s, now, last):
            continue
        if _busy(agent):
            continue
        req = _request(agent, s, profile, snap.get("left_usd"))
        if req is None:
            continue
        try:
            jobs.check(req, registry)
        except jobs.Refused:
            continue
        jobs.enqueue(req)
        queued.append(req["id"])
        conn.execute("UPDATE schedules SET last_at = %s, last_job = %s, fingerprint = %s WHERE agent = %s AND trigger = %s",
                     (now, req["id"], fingerprint(profile) if trigger == "change" else fp, agent, trigger))
    return queued


def serve(poll_s: float = 60.0, once: bool = False) -> None:
    from evalgo import store
    while True:
        with store.connect() as conn:
            tick(conn)
        if once:
            return
        time.sleep(poll_s)
