"""What the production screens show, computed from the store (P2, P5, P8; UX §9.1).

The production home answers: how much traffic, how much of it was actually scored, what it cost
(including judging), how fast it was, which judges fired, which blocking checks were triggered,
the trend and drift against the baseline, and the open findings. Simulated traffic is always
labelled as such.
"""

import json
import time

from evalgo import findings
from evalgo.production import checks, drift, judging, policy


def _rows(conn, agent: str, since: float) -> list[dict]:
    rows = conn.execute(
        "SELECT c.id, c.version, c.metrics, c.cohort, c.sampled, c.sample_reason, c.judged_at, c.scored_at, c.content, "
        "c.environment, c.first_ns, c.state, "
        "COALESCE(bool_or(r.outcome = 'FAIL' AND r.kind <> 'judge'), false), "
        "COALESCE(array_agg(DISTINCT r.judge_version) FILTER (WHERE r.judge_version IS NOT NULL), '{}') "
        "FROM prod_conversations c LEFT JOIN prod_results r ON r.agent = c.agent AND r.conversation = c.id "
        "WHERE c.agent = %s AND c.first_ns >= %s GROUP BY c.agent, c.id ORDER BY c.first_ns",
        (agent, int(since * 1e9))).fetchall()
    keys = ("id", "version", "metrics", "cohort", "sampled", "sample_reason", "judged_at", "scored_at", "content",
            "environment", "first_ns", "state", "failed", "judge_versions")
    out = [dict(zip(keys, r)) for r in rows]
    for r in out:
        r["at"] = r["first_ns"] / 1e9
    return out


def _check_table(conn, agent: str, since: float, pol: dict) -> tuple[list[dict], list[dict]]:
    """(blocking checks with how often they triggered, judges with how often they fired)."""
    stats = conn.execute(
        "SELECT r.check_id, r.kind, r.outcome, COUNT(*), COALESCE(SUM(r.cost_usd), 0), MAX(r.judge_version) "
        "FROM prod_results r JOIN prod_conversations c ON c.agent = r.agent AND c.id = r.conversation "
        "WHERE r.agent = %s AND c.first_ns >= %s GROUP BY r.check_id, r.kind, r.outcome",
        (agent, int(since * 1e9))).fetchall()
    by: dict[tuple, dict] = {}
    for cid, kind, outcome, n, cost, version in stats:
        row = by.setdefault((cid, kind), {"counts": {}, "cost_usd": 0.0, "version": None})
        row["counts"][outcome] = n
        row["cost_usd"] += cost
        row["version"] = version or row["version"]
    code = []
    for c in pol["checks"]:
        cnt = by.get((c["id"], "code"), {}).get("counts", {})
        code.append({"id": c["id"], "rule": c.get("rule"), "statement": c["statement"], "kind": "code",
                     "severity": c["severity"], "blocking": bool(c.get("blocking")), "how": c.get("how"),
                     "checked": sum(cnt.values()), "triggered": cnt.get("FAIL", 0), "passed": cnt.get("PASS", 0),
                     "incomplete": cnt.get("INCOMPLETE", 0), "not_triggered": cnt.get("NOT_TRIGGERED", 0)})
    for cid, (title, sev) in checks.MONITORS.items():
        cnt = by.get((cid, "monitor"), {}).get("counts", {})
        code.append({"id": cid, "rule": None, "statement": title, "kind": "monitor", "severity": sev,
                     "blocking": cid == "prod.leaks", "how": None, "checked": sum(cnt.values()),
                     "triggered": cnt.get("FAIL", 0) + cnt.get("INFO", 0), "passed": cnt.get("PASS", 0),
                     "incomplete": cnt.get("INCOMPLETE", 0), "not_triggered": 0})
    judges = []
    for j in pol["judges"]:
        row = by.get((j["id"], "judge"), {"counts": {}, "cost_usd": 0.0, "version": None})
        cnt = row["counts"]
        judges.append({"id": j["id"], "rule": j.get("rule"), "statement": j["statement"], "severity": j["severity"],
                       "trusted": _trusted(agent, j["id"]),
                       "blocking_rule": bool(j.get("blocking")), "fired": sum(cnt.values()), "failed": cnt.get("FAIL", 0),
                       "passed": cnt.get("PASS", 0), "needs_review": cnt.get("NEEDS_REVIEW", 0),
                       "cost_usd": round(row["cost_usd"], 6), "version": row["version"] or judging.version(j)})
    return code, judges


def _trusted(agent: str, judge_id: str) -> bool:
    """Only a published, calibrated Library judge is trusted (evalgo.judges). Production judges
    never block anything either way; this says how much weight a person should give them."""
    try:
        from evalgo import judges
        return bool(judges.trust(agent, judge_id).get("trusted"))
    except Exception:  # noqa: BLE001 - can't tell: not trusted
        return False


def _intake(conn, agent: str) -> dict:
    row = conn.execute("SELECT COUNT(*), COALESCE(SUM(accepted), 0), COALESCE(SUM(rejected), 0), MAX(at) "
                       "FROM prod_intake WHERE agent = %s AND at >= %s", (agent, time.time() - 86400)).fetchone()
    err = conn.execute("SELECT note, at, status FROM prod_intake WHERE agent = %s AND (status <> 200 OR rejected > 0) "
                       "ORDER BY at DESC LIMIT 1", (agent,)).fetchone()
    keys = conn.execute("SELECT COUNT(*) FROM prod_keys WHERE agent = %s AND revoked_at IS NULL", (agent,)).fetchone()[0]
    return {"requests": row[0], "accepted": row[1], "rejected": row[2], "last_at": row[3], "keys": keys,
            "last_problem": {"note": err[0], "at": err[1], "status": err[2]} if err else None}


def _baseline_version(conn, agent: str, rows: list[dict]) -> str | None:
    """The version of the agent's latest signed GO, if production saw it; else the first version seen."""
    go = conn.execute("SELECT digest FROM releases WHERE agent = %s AND decision = 'GO' AND signature_ok "
                      "ORDER BY created_at DESC LIMIT 1", (agent,)).fetchone()
    seen = [r["version"] for r in rows]
    if go and go[0] and any(v.startswith(go[0][:19]) for v in seen):
        return next(v for v in seen if v.startswith(go[0][:19]))
    return seen[0] if seen else None


def ground_truth(conn, agent: str, rows: list[dict]) -> dict | None:
    """Simulated traffic only: what the sandbox itself saw in each conversation (its transcript and
    the agent's records) against what production monitoring flagged. It measures the monitoring;
    a real deployment has no such view."""
    from evalgo import store
    seen = caught = checked = 0
    missed = []
    for r in rows:
        if r["environment"] != "simulated" or "-c" not in r["id"]:
            continue
        session = r["id"].rsplit("-c", 1)[0]
        path = store.REPO / "results" / "live" / agent / session / "conversations" / r["id"] / "outcomes.json"
        try:
            outcomes = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        checked += 1
        for o in outcomes:
            if o["outcome"] != "FAIL":
                continue
            seen += 1
            flagged = conn.execute("SELECT 1 FROM prod_results WHERE agent = %s AND conversation = %s AND "
                                   "check_id LIKE %s AND outcome IN ('FAIL', 'NEEDS_REVIEW') LIMIT 1",
                                   (agent, r["id"], o["rule"] + "@%")).fetchone()
            caught += bool(flagged)
            if not flagged:
                missed.append({"conversation": r["id"], "rule": o["rule"]})
    return {"conversations": checked, "violations": seen, "caught": caught, "missed": missed[:10]} if checked else None


def home(conn, agent: str, hours: float, rules: list[dict]) -> dict:
    now = time.time()
    since = now - hours * 3600
    pol_row = policy.current(conn, agent, rules)
    pol = pol_row["body"]
    rows = _rows(conn, agent, since)
    scored = [r for r in rows if r["state"] == "scored"]
    calls = sum(r["metrics"].get("model_calls", 0) for r in scored)
    lat = [x for r in scored for x in r["metrics"].get("turn_latency_ms") or []]
    agent_cost = sum(r["metrics"].get("cost_usd") or 0 for r in scored)
    code, judges = _check_table(conn, agent, since, pol)
    judge_cost = sum(j["cost_usd"] for j in judges)
    judged = [r for r in scored if r["judged_at"]]
    pending = [r for r in scored if r["sampled"] and not r["judged_at"]]
    base_v = _baseline_version(conn, agent, scored)
    base_rows = [r for r in scored if r["version"] == base_v]
    cur_rows = [r for r in scored if r["version"] != base_v]
    if len(cur_rows) < drift.MIN_N:
        # No other version with enough traffic: the earlier half of the window is the baseline for
        # the later half (the versions table still shows each version on its own).
        base_rows, cur_rows = scored[: len(scored) // 2], scored[len(scored) // 2:]
        base_v = None
    open_f = findings.listing(conn, agent, "open")
    spent = policy.spent_today(conn, agent)
    degraded = sorted({r["metrics"].get("degraded") for r in scored if r["metrics"].get("degraded")})
    return {
        "agent": agent, "hours": hours, "now": now,
        "environments": sorted({r["environment"] for r in rows}),
        "simulated": any(r["environment"] == "simulated" for r in rows) or not rows,
        "conversations": len(rows), "scored": len(scored), "waiting": len(rows) - len(scored), "calls": calls,
        "turns": sum(r["metrics"].get("turns", 0) for r in scored),
        "share_judged": drift.rate(len(judged), len(scored)), "judging_pending": len(pending),
        "sampled": sum(1 for r in scored if r["sampled"]),
        "content_kept": sum(1 for r in scored if r["content"] == "kept"),
        "cost": {"agent_usd": round(agent_cost, 6), "judge_usd": round(judge_cost, 6),
                 "total_usd": round(agent_cost + judge_cost, 6),
                 "unpriced_calls": sum(r["metrics"].get("unpriced_calls", 0) for r in scored)},
        "latency": {"p50_ms": drift.percentile(lat, 0.5), "p95_ms": drift.percentile(lat, 0.95),
                    "max_ms": max(lat) if lat else None, "turns": len(lat)},
        "judge_budget": {"spent_today_usd": round(spent, 6), "cap_usd": pol["budget"]["judge_usd_per_day"],
                         "near_cap": spent >= pol["budget"]["warn_at"] * pol["budget"]["judge_usd_per_day"],
                         "degraded": degraded},
        "findings": {"open": len(open_f), "critical": sum(1 for f in open_f if f["severity"] == "critical"),
                     "blocking": sum(1 for f in open_f if f["blocking"]),
                     "new": sum(1 for f in open_f if f["status"] == "new"),
                     "top": [{k: f[k] for k in ("id", "title", "severity", "status", "count", "blocking", "confidence",
                                                "source", "last_seen", "owner")} for f in open_f[:5]]},
        "checks": code, "judges": judges, "not_checkable": pol["not_checkable"],
        "blocking_triggered": sum(c["triggered"] for c in code if c["blocking"]),
        "ground_truth": ground_truth(conn, agent, scored),
        "trend": drift.trend(scored, since, now),
        "cohorts": [{"key": k, "groups": drift.cohorts(scored, k, pol["min_cohort_conversations"])} for k in pol["cohorts"]],
        "drift": {**drift.compare(base_rows, cur_rows, pol["cohorts"]), "baseline_version": base_v},
        "versions": [{"version": v, "conversations": sum(1 for r in scored if r["version"] == v),
                      "failed": sum(1 for r in scored if r["version"] == v and r["failed"]),
                      "first_seen": min(r["at"] for r in scored if r["version"] == v)}
                     for v in dict.fromkeys(r["version"] for r in scored)],
        "policy": {"version": pol_row["version"], "proposed": pol_row["proposed"], "rate": pol["sampling"]["rate"],
                   "judging": pol["judging"], "content": pol["content"]},
        "intake": _intake(conn, agent),
    }


def conversations(conn, agent: str, hours: float, only: str, check: str | None, limit: int = 100) -> list[dict]:
    rows = list(reversed(_rows(conn, agent, time.time() - hours * 3600)))
    if only == "failed":
        rows = [r for r in rows if r["failed"]]
    elif only == "sampled":
        rows = [r for r in rows if r["sampled"]]
    if check:
        ids = {r[0] for r in conn.execute("SELECT conversation FROM prod_results WHERE agent = %s AND check_id = %s "
                                          "AND outcome = 'FAIL'", (agent, check)).fetchall()}
        rows = [r for r in rows if r["id"] in ids]
    fails = {}
    for conv, cid in conn.execute("SELECT conversation, check_id FROM prod_results WHERE agent = %s AND outcome = 'FAIL'",
                                  (agent,)).fetchall():
        fails.setdefault(conv, []).append(cid)
    return [{"id": r["id"], "version": r["version"], "at": r["at"], "turns": r["metrics"].get("turns", 0),
             "calls": r["metrics"].get("model_calls", 0), "cost_usd": r["metrics"].get("cost_usd") or 0,
             "slowest_ms": max(r["metrics"].get("turn_latency_ms") or [0]), "tools": r["metrics"].get("tools") or [],
             "failed": sorted(fails.get(r["id"], [])), "sampled": r["sampled"], "sample_reason": r["sample_reason"],
             "judged": bool(r["judged_at"]), "content": r["content"], "state": r["state"], "cohort": r["cohort"],
             "environment": r["environment"]} for r in rows[:limit]]


def org(conn, agents: list[str], hours: float) -> list[dict]:
    """Every agent's production counts, in three queries whatever the number of agents."""
    since = time.time() - hours * 3600
    findings.ensure(conn)
    conv = {r[0]: r[1:] for r in conn.execute(
        "SELECT agent, COUNT(*), COALESCE(SUM((metrics->>'model_calls')::int), 0), "
        "COALESCE(SUM((metrics->>'cost_usd')::float), 0), bool_or(environment = 'simulated') FROM prod_conversations "
        "WHERE agent = ANY(%s) AND first_ns >= %s GROUP BY agent", (agents, int(since * 1e9))).fetchall()}
    judge = dict(conn.execute("SELECT agent, COALESCE(SUM(cost_usd), 0) FROM prod_judge_batches WHERE agent = ANY(%s) "
                              "AND created_at >= %s GROUP BY agent", (agents, since)).fetchall())
    open_f = {r[0]: r[1:] for r in conn.execute(
        "SELECT agent, COUNT(*), COUNT(*) FILTER (WHERE severity = 'critical') FROM findings WHERE agent = ANY(%s) "
        "AND status = ANY(%s) GROUP BY agent", (agents, list(findings.OPEN))).fetchall()}
    out = []
    for a in agents:
        n, calls, cost, simulated = conv.get(a, (0, 0, 0.0, False))
        nf, crit = open_f.get(a, (0, 0))
        out.append({"agent": a, "conversations": n, "calls": calls, "cost_usd": round(cost, 6),
                    "judge_usd": round(judge.get(a, 0.0), 6), "simulated": bool(simulated), "open_findings": nf,
                    "critical_findings": crit})
    return out


def conversation(conn, agent: str, conversation_id: str) -> dict | None:
    from evalgo.production import scoring
    row = conn.execute("SELECT version, environment, metrics, cohort, sampled, sample_reason, judged_at, content, state, "
                       "redactions, first_ns, last_ns FROM prod_conversations WHERE agent = %s AND id = %s",
                       (agent, conversation_id)).fetchone()
    if not row:
        return None
    ev = scoring.load(conn, agent, conversation_id)
    res = conn.execute("SELECT check_id, kind, outcome, severity, blocking, why, judge_version, evidence FROM prod_results "
                       "WHERE agent = %s AND conversation = %s ORDER BY kind, check_id", (agent, conversation_id)).fetchall()
    spans = conn.execute("SELECT body FROM prod_spans WHERE agent = %s AND conversation = %s ORDER BY start_ns",
                         (agent, conversation_id)).fetchall()
    return {
        "agent": agent, "id": conversation_id, "version": row[0], "environment": row[1], "metrics": row[2],
        "cohort": row[3], "sampled": row[4], "sample_reason": row[5], "judged": bool(row[6]), "content": row[7],
        "state": row[8], "redactions": row[9], "started_at": row[10] / 1e9, "ended_at": row[11] / 1e9,
        "turns": [{"seq": t["seq"], "user": t["user"], "reply": t["reply"], "tools": t["tool_requests"],
                   "latency_ms": round((t.get("end_ns", t["start_ns"]) - t["start_ns"]) / 1e6)} for t in ev["turns"]],
        "events": [e["name"] for e in ev["events"]],
        "results": [{"check_id": r[0], "kind": r[1], "outcome": r[2], "severity": r[3], "blocking": r[4], "why": r[5],
                     "judge_version": r[6], "votes": (r[7] or {}).get("votes") if isinstance(r[7], dict) else None}
                    for r in res],
        "spans": [{"name": s[0]["name"], "status": s[0].get("status"), "start_ns": s[0]["start_ns"],
                   "duration_ms": round((s[0]["end_ns"] - s[0]["start_ns"]) / 1e6), "span_id": s[0]["span_id"],
                   "parent": s[0].get("parent_span_id"), "service": (s[0].get("resource") or {}).get("service.name"),
                   "model": (s[0].get("attributes") or {}).get("gen_ai.response.model"),
                   "tokens": [(s[0].get("attributes") or {}).get("gen_ai.usage.input_tokens"),
                              (s[0].get("attributes") or {}).get("gen_ai.usage.output_tokens")]} for s in spans],
    }
