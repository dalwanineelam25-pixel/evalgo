"""Platform operations, cost and reliability (UX §13.2; Arch §14.2, §15.1).

Persona: head of engineering (platform lead). Jobs: "is the evaluation service
healthy, and if not, what can't happen right now", "what does evaluating cost, and
where does it go", "are we meeting our service targets, measured, not claimed".

Everything here is read from what EvalGo already records: the evidence store, the
job folders the harness writes, its spend ledger, production intake (W5's tables,
when present) and notification deliveries. Nothing is estimated. Where there's too
little data to say, it says so, with the sample size (Arch §15.1: targets to
validate, not promises). Metric names follow the OpenTelemetry Collector's internal
telemetry where one exists (otelcol_receiver_accepted_spans / _refused_spans).
"""

import json
import statistics
import time
from pathlib import Path

from evalgo import auth, db, jobs, notify, store

WORKER_STALE_S = 300            # the worker rewrites its ledger copy at least this often while it polls
MIN_SAMPLE = 20
SLO_TARGETS = {                 # proposed targets, to validate against real baselines (Arch §15.1)
    "job_completion": 0.99,
    "attestation_verification": 1.0,
    "trace_ingest": 0.999,
    "api_availability": 0.999,
}
STARTED = time.time()
REQUESTS = {"total": 0, "server_errors": 0}


def _table(conn, name: str) -> bool:
    return conn.execute("SELECT to_regclass(%s) IS NOT NULL", (name,)).fetchone()[0]


def _jobs(root: Path | None = None) -> list[dict]:
    out = []
    for jid in jobs.list_ids(root):
        j = jobs.read(jid, root)
        if j:
            req, st = j.get("request") or {}, j.get("status") or {}
            out.append({"id": jid, "kind": req.get("kind"), "agent": req.get("agent"), "state": st.get("state") or "queued",
                        "requested_at": req.get("requested_at"), "started_at": st.get("started_at"),
                        "finished_at": st.get("finished_at"), "spent_usd": st.get("spent_usd") or 0.0,
                        "error": st.get("error") or st.get("reason")})
    return out


def worker(root: Path | None = None) -> dict:
    """The harness worker in the VM: alive if it refreshed its ledger copy recently."""
    path = (root or jobs.JOBS) / "ledger.json"
    try:
        age = time.time() - path.stat().st_mtime
    except FileNotFoundError:
        return {"status": "unknown", "seen_ago_s": None, "ledger": None}
    ledger = jobs.ledger_snapshot(root)
    return {"status": "up" if age < WORKER_STALE_S else "not seen", "seen_ago_s": round(age), "ledger": ledger}


def snapshot(conn, root: Path | None = None) -> dict:
    """Ingest, jobs, workers, dropped spans, evaluator errors, budgets, deliveries (UX §13.2)."""
    db.ensure(conn)
    now = time.time()
    js = _jobs(root)
    day = [j for j in js if (j["requested_at"] or 0) > now - 86400]
    queued = [j for j in js if j["state"] == "queued"]
    active = [j for j in js if j["state"] in jobs.ACTIVE and j["state"] != "queued"]
    w = worker(root)
    on_disk = {d.name for d in store.RELEASES.glob("*/*") if (d / "release.json").exists()}
    stored = {r for (r,) in conn.execute("SELECT release_id FROM releases").fetchall()}
    sig_bad = conn.execute("SELECT count(*) FROM releases WHERE NOT signature_ok").fetchone()[0]
    newest = conn.execute("SELECT max(created_at) FROM releases").fetchone()[0]
    ev_errors = 0
    for (gate,) in conn.execute("SELECT gate_result FROM releases WHERE created_at > %s", (now - 30 * 86400,)).fetchall():
        ev_errors += sum(1 for o in gate.get("outcomes", []) if o.get("outcome") in ("ERROR", "UNCERTAIN"))
        ev_errors += len(gate.get("integrity_issues") or [])
    intake = {"accepted_spans": None, "refused_spans": None, "last_at": None, "present": False}
    if _table(conn, "prod_intake"):
        a, r, last = conn.execute("SELECT coalesce(sum(accepted), 0), coalesce(sum(rejected), 0), max(at) FROM prod_intake "
                                  "WHERE signal = 'traces' AND at > %s", (now - 86400,)).fetchone()
        intake = {"accepted_spans": int(a), "refused_spans": int(r), "last_at": last, "present": True}
    ledger = w["ledger"] or {}
    deliveries = notify.counts(conn)
    degraded = []
    if w["status"] != "up":
        degraded.append("New release checks can't complete: the harness worker isn't running. "
                        "A required CI gate stays blocked.")
    if ledger and ledger.get("left_usd", 1) < 0.05:
        degraded.append("Real-model runs are almost out of budget.")
    if sig_bad:
        degraded.append(f"{sig_bad} stored result(s) failed signature checks and count as INCOMPLETE.")
    return {
        "status": "degraded" if degraded else "ok", "degraded": degraded,
        "ingest": {"stored": len(stored), "waiting_on_disk": len(on_disk - stored), "signature_problems": sig_bad,
                   "newest_result_at": newest},
        "jobs": {"queued": len(queued), "running": len(active), "oldest_queued_s": round(now - min(
                     (j["requested_at"] or now) for j in queued)) if queued else None,
                 "last_24h": {s: sum(1 for j in day if j["state"] == s) for s in ("completed", "failed", "timed_out",
                                                                                  "canceled", "refused")}},
        "worker": {k: w[k] for k in ("status", "seen_ago_s")},
        "trace_intake": {"otelcol_receiver_accepted_spans": intake["accepted_spans"],
                         "otelcol_receiver_refused_spans": intake["refused_spans"], "last_at": intake["last_at"],
                         "connected": intake["present"]},
        "evaluator_errors_30d": ev_errors,
        "budget": {"cap_usd": ledger.get("cap_usd"), "spent_usd": ledger.get("spent_usd"), "left_usd": ledger.get("left_usd"),
                   "model": ledger.get("model"), "enforced_by": "the harness's spend ledger in the VM"} if ledger else None,
        "notifications": {"pending": deliveries.get("pending", 0), "failed": deliveries.get("failed", 0),
                          "sent": deliveries.get("sent", 0)},
        "unmapped_changes": sorted(f"{m} {p}" for m, p in auth.UNMAPPED),
        "requests_since_start": dict(REQUESTS), "started_at": STARTED,
        "background": {name: LAST_RUN.get(name) for _, name in DUTIES},
    }


def _team_of(conn) -> dict[str, str]:
    from evalgo import org
    return {a: org.agent_settings(conn, a)["team"] for (a,) in conn.execute("SELECT name FROM agents").fetchall()}


def cost(conn, root: Path | None = None) -> dict:
    """Offline tests vs live judging, per agent and team, and cost per evaluated release (UX §13.2)."""
    db.ensure(conn)
    teams = _team_of(conn)
    agents: dict[str, dict] = {}

    def row(a):
        return agents.setdefault(a, {"agent": a, "team": teams.get(a, "default"), "offline_usd": 0.0, "real_runs": 0,
                                     "practice_runs": 0, "live_sessions_usd": 0.0, "live_judging_usd": 0.0})
    for a, mode, spent in conn.execute(
            "SELECT agent, mode, coalesce((release->>'spent_usd')::float, 0) FROM releases "
            "WHERE release->>'mutant' IS NULL").fetchall():
        r = row(a)
        if mode == "live":
            r["offline_usd"] += spent
            r["real_runs"] += 1
        else:
            r["practice_runs"] += 1
    live_root = store.REPO / "results" / "live"
    for f in live_root.glob("*/*/session.json"):
        try:
            s = json.loads(f.read_text())
            row(s["agent"])["live_sessions_usd"] += float(s.get("spent_usd") or 0)
        except (ValueError, KeyError, OSError):
            continue
    if _table(conn, "prod_results"):
        for a, usd in conn.execute("SELECT agent, coalesce(sum(cost_usd), 0) FROM prod_results GROUP BY agent").fetchall():
            row(a)["live_judging_usd"] += float(usd)
    for r in agents.values():
        for k in ("offline_usd", "live_sessions_usd", "live_judging_usd"):
            r[k] = round(r[k], 6)
        r["per_release_usd"] = round(r["offline_usd"] / r["real_runs"], 6) if r["real_runs"] else None
    rows = sorted(agents.values(), key=lambda r: r["agent"])
    by_team: dict[str, dict] = {}
    for r in rows:
        t = by_team.setdefault(r["team"], {"team": r["team"], "offline_usd": 0.0, "live_usd": 0.0, "real_runs": 0})
        t["offline_usd"] = round(t["offline_usd"] + r["offline_usd"], 6)
        t["live_usd"] = round(t["live_usd"] + r["live_sessions_usd"] + r["live_judging_usd"], 6)
        t["real_runs"] += r["real_runs"]
    total_real = sum(r["real_runs"] for r in rows)
    offline = round(sum(r["offline_usd"] for r in rows), 6)
    ledger = jobs.ledger_snapshot(root) or {}
    return {"agents": rows, "teams": sorted(by_team.values(), key=lambda t: t["team"]),
            "totals": {"offline_usd": offline,
                       "live_usd": round(sum(r["live_sessions_usd"] + r["live_judging_usd"] for r in rows), 6),
                       "real_runs": total_real, "per_release_usd": round(offline / total_real, 6) if total_real else None},
            "budget": {"cap_usd": ledger.get("cap_usd"), "spent_usd": ledger.get("spent_usd"),
                       "left_usd": ledger.get("left_usd")} if ledger else None}


def _measure(good: int, total: int, target: float) -> dict:
    if total < MIN_SAMPLE:
        return {"measured": round(good / total, 4) if total else None, "sample": total, "target": target,
                "verdict": "not enough data"}
    rate = good / total
    return {"measured": round(rate, 4), "sample": total, "target": target,
            "verdict": "meets target" if rate >= target else "below target"}


def slo(conn, root: Path | None = None) -> dict:
    """Arch §15.1, measured honestly: each target with what was measured and on how much."""
    db.ensure(conn)
    now = time.time()
    js = [j for j in _jobs(root) if (j["requested_at"] or 0) > now - 30 * 86400]
    finished = [j for j in js if j["state"] in ("completed", "failed", "timed_out")]
    durations: dict[str, list[float]] = {}
    for j in finished:
        if j["state"] == "completed" and j["started_at"] and j["finished_at"]:
            durations.setdefault(j["kind"] or "other", []).append(j["finished_at"] - j["started_at"])
    total, good = conn.execute("SELECT count(*), count(*) FILTER (WHERE signature_ok) FROM releases").fetchone()
    out = {
        "job_completion": _measure(sum(j["state"] == "completed" for j in finished), len(finished),
                                   SLO_TARGETS["job_completion"]),
        "attestation_verification": _measure(good, total, SLO_TARGETS["attestation_verification"]),
        "api_availability": {**_measure(REQUESTS["total"] - REQUESTS["server_errors"], REQUESTS["total"],
                                        SLO_TARGETS["api_availability"]), "since": STARTED},
        "decision_latency": {k: {"median_s": round(statistics.median(v), 1),
                                 "p95_s": round(sorted(v)[max(0, int(len(v) * 0.95) - 1)], 1), "sample": len(v)}
                             for k, v in sorted(durations.items())},
    }
    if _table(conn, "prod_intake"):
        a, r = conn.execute("SELECT coalesce(sum(accepted), 0), coalesce(sum(rejected), 0) FROM prod_intake "
                            "WHERE at > %s", (now - 30 * 86400,)).fetchone()
        out["trace_ingest"] = _measure(int(a), int(a) + int(r), SLO_TARGETS["trace_ingest"])
    else:
        out["trace_ingest"] = {"measured": None, "sample": 0, "target": SLO_TARGETS["trace_ingest"],
                               "verdict": "not measured: no production intake yet"}
    return out


def runners(root: Path | None = None) -> list[dict]:
    """Private runners (Arch §15.1, §16 R3). Here: the one local harness VM. Where data goes is
    stated plainly, including what a real-model run sends to the model provider."""
    w = worker(root)
    ledger = w["ledger"] or {}
    return [{"id": "evalgo-spike", "name": "Harness VM on this machine", "kind": "private (local VM, gVisor sandbox)",
             "status": w["status"], "seen_ago_s": w["seen_ago_s"],
             "data_stays": "Agent code, traces and evidence stay on this machine.",
             "leaves": (f"Real-model runs send conversation text to {ledger.get('model') or 'the model provider'} "
                        "through the harness gateway, which holds the only key."),
             "egress": "Denied by default; only the model gateway can reach out."}]


def openmetrics(snap: dict, costs: dict) -> str:
    """The same numbers in Prometheus / OpenMetrics text, for a team's own monitoring."""
    lines = []

    def g(name: str, value, help_: str, labels: str = ""):
        if value is None:
            return
        lines.extend([f"# HELP {name} {help_}", f"# TYPE {name} gauge", f"{name}{labels} {value}"])
    g("evalgo_jobs_queued", snap["jobs"]["queued"], "Jobs waiting for the harness")
    g("evalgo_jobs_running", snap["jobs"]["running"], "Jobs the harness is running")
    g("evalgo_worker_up", 1 if snap["worker"]["status"] == "up" else 0, "Harness worker seen recently")
    g("evalgo_results_waiting", snap["ingest"]["waiting_on_disk"], "Signed results on disk not yet stored")
    g("evalgo_signature_problems", snap["ingest"]["signature_problems"], "Stored results whose signature failed")
    g("otelcol_receiver_accepted_spans", snap["trace_intake"]["otelcol_receiver_accepted_spans"],
      "Production spans accepted in the last 24h")
    g("otelcol_receiver_refused_spans", snap["trace_intake"]["otelcol_receiver_refused_spans"],
      "Production spans refused in the last 24h")
    g("evalgo_evaluator_errors", snap["evaluator_errors_30d"], "Evaluator errors and integrity issues, 30 days")
    g("evalgo_notifications_failed", snap["notifications"]["failed"], "Notification deliveries that gave up")
    if snap["budget"]:
        g("evalgo_budget_left_usd", snap["budget"]["left_usd"], "Real-model budget left")
    g("evalgo_offline_cost_usd", costs["totals"]["offline_usd"], "Real-model release runs, total spend")
    return "\n".join(lines) + "\n# EOF\n"


# --- background duties while the app runs (FastAPI lifespan; not started by TestClient) -------

DUTIES = (                               # (every N seconds, what)
    (60, "announce new results"),
    (60, "deliver notifications"),
    (900, "send due-date reminders"),
    (6 * 3600, "apply the retention policy"),
)
LAST_RUN: dict[str, dict] = {}


def _duty(name: str) -> None:
    from evalgo import collab, privacy
    t0 = time.time()
    try:
        if name == "announce new results":
            out = {"events": notify.announce()}
        elif name == "deliver notifications":
            out = notify.deliver_pending()
        elif name == "send due-date reminders":
            out = {"reminders": collab.remind()}
        else:
            with db.connect() as conn:
                out = privacy.apply(conn, "EvalGo (retention policy)", "retention policy") \
                    if any(privacy.settings(conn)["retention"].values()) else {}
        LAST_RUN[name] = {"at": t0, "ok": True, "result": out}
    except Exception as e:  # noqa: BLE001 - shown on the operations screen, retried next round
        LAST_RUN[name] = {"at": t0, "ok": False, "error": f"{type(e).__name__}: {e}"[:300]}


def lifespan(app):
    import asyncio
    from contextlib import asynccontextmanager

    from starlette.concurrency import run_in_threadpool

    @asynccontextmanager
    async def run(_app):
        async def loop():
            next_at = {name: 0.0 for _, name in DUTIES}
            while True:
                now = time.time()
                for every, name in DUTIES:
                    if now >= next_at[name]:
                        next_at[name] = now + every
                        await run_in_threadpool(_duty, name)
                await asyncio.sleep(15)
        task = asyncio.create_task(loop())
        try:
            yield
        finally:
            task.cancel()
    return run(app)
