"""The production pipeline, one step at a time (Arch §5.5 "Evaluation"):

    drain the spool -> score conversations that went quiet -> queue the sample for judges
    -> hand full batches to the VM -> read labels back -> findings

tick() runs every few seconds in the app (loop.py) and before the production views answer, so
what's shown is never older than the last request. A Postgres advisory lock keeps two ticks from
scoring the same conversation.
"""

import json
import time

from evalgo import findings
from evalgo.production import checks, db, evidence, intake, judging, policy, retention

LOCK = 4_242_005
retention.register()     # production traffic under W6's retention and deletion (X4)


def rules_for(agent: str) -> list[dict]:
    """The agent's approved rules, from its current package (empty if it isn't onboarded here)."""
    try:
        from evalgo.agents import AGENTS
        return json.loads(AGENTS[agent].package.read_text()).get("rules", [])
    except (KeyError, OSError, ValueError, ImportError):
        return []


def load(conn, agent: str, conversation: str) -> dict:
    spans = [r[0] for r in conn.execute("SELECT body FROM prod_spans WHERE agent = %s AND conversation = %s",
                                        (agent, conversation)).fetchall()]
    logs = [r[0] for r in conn.execute("SELECT body FROM prod_logs WHERE agent = %s AND conversation = %s",
                                       (agent, conversation)).fetchall()]
    return evidence.assemble(conversation, spans, logs)


def _cohort(conn, agent: str, conversation: str, keys: list[str]) -> dict:
    out = {}
    for key in keys:
        row = conn.execute("SELECT COALESCE(body->'attributes'->>%s, body->'resource'->>%s) FROM prod_spans "
                           "WHERE agent = %s AND conversation = %s AND COALESCE(body->'attributes'->>%s, "
                           "body->'resource'->>%s) IS NOT NULL LIMIT 1",
                           (key, key, agent, conversation, key, key)).fetchone()
        if row:
            out[key] = str(row[0])[:60]
    return out


def _is_new_version(conn, agent: str, version: str, hours: float) -> bool:
    first = conn.execute("SELECT MIN(first_ns) FROM prod_conversations WHERE agent = %s AND version = %s",
                         (agent, version)).fetchone()[0]
    older = conn.execute("SELECT 1 FROM prod_conversations WHERE agent = %s AND version <> %s LIMIT 1",
                         (agent, version)).fetchone()
    # The very first version an agent is seen with is its baseline, not a "new version".
    return bool(older) and first is not None and time.time() - first / 1e9 < hours * 3600


def _title(check_id: str, pol: dict) -> tuple[str, str]:
    for c in pol["checks"] + pol["judges"]:
        if c["id"] == check_id:
            return c["statement"], ("judge" if c in pol["judges"] else "code")
    if check_id in checks.MONITORS:
        return checks.MONITORS[check_id][0], "monitor"
    return check_id, "code"


def record_failure(conn, agent: str, conversation: str, version: str, result: dict, pol: dict) -> None:
    if not (result["outcome"] == "FAIL" or (result["outcome"] == "NEEDS_REVIEW" and result["blocking"])):
        return
    title, kind = _title(result["check_id"], pol)
    check = {"id": result["check_id"], "kind": result["kind"] if result["kind"] != "monitor" else "monitor",
             "title": title, "severity": result["severity"], "blocking": result["blocking"]}
    findings.observe(conn, agent, "production", check, result["outcome"], result["why"],
                     {"ref": conversation, "conversation": conversation, "version": version, "at": time.time()},
                     version, pol["alerts"]["min_severity"])


def score(conn, agent: str, conversation: str) -> dict:
    row = conn.execute("SELECT version FROM prod_conversations WHERE agent = %s AND id = %s",
                       (agent, conversation)).fetchone()
    version = row[0] if row else "unknown"
    ev = load(conn, agent, conversation)
    pol = policy.current(conn, agent, rules_for(agent), ev["metrics"]["tools_available"] + ev["metrics"]["tools"])["body"]
    results = checks.run_all(ev, pol)
    decision = policy.decide(conversation, ev, results, pol,
                             _is_new_version(conn, agent, version, pol["sampling"]["new_version_hours"]),
                             policy.spent_today(conn, agent), judging.estimate(pol["judges"]))
    now = time.time()
    for r in results:
        conn.execute(
            "INSERT INTO prod_results (agent, conversation, check_id, kind, outcome, severity, blocking, why, at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (agent, conversation, check_id, kind) DO UPDATE SET "
            "outcome = EXCLUDED.outcome, why = EXCLUDED.why, at = EXCLUDED.at",
            (agent, conversation, r["check_id"], r["kind"], r["outcome"], r["severity"], r["blocking"], r["why"], now))
        record_failure(conn, agent, conversation, version, r, pol)
    keep = pol["content"] == "all" or (pol["content"] == "sampled" and decision["sampled"])
    dropped = 0
    if not keep:
        for trace_id, span_id, body in conn.execute(
                "SELECT trace_id, span_id, body FROM prod_spans WHERE agent = %s AND conversation = %s",
                (agent, conversation)).fetchall():
            stripped, changed = evidence.strip_content(body)
            if changed:
                dropped += 1
                conn.execute("UPDATE prod_spans SET body = %s WHERE agent = %s AND trace_id = %s AND span_id = %s",
                             (json.dumps(stripped), agent, trace_id, span_id))
    metrics = {**ev["metrics"], "degraded": decision["degraded"]}
    conn.execute("UPDATE prod_conversations SET state = 'scored', scored_at = %s, metrics = %s, cohort = %s, "
                 "sampled = %s, sample_reason = %s, content = %s WHERE agent = %s AND id = %s",
                 (now, json.dumps(metrics), json.dumps(_cohort(conn, agent, conversation, pol["cohorts"])),
                  decision["sampled"], decision["reason"],
                  "kept" if keep and ev["content"] else ("dropped" if dropped else "none"), agent, conversation))
    if decision["sampled"]:
        judging.queue(conn, agent, conversation)
    return {"results": results, "decision": decision}


def score_ready(conn, now: float | None = None) -> int:
    now = now or time.time()
    done = 0
    for agent, conv, last in conn.execute("SELECT agent, id, last_received FROM prod_conversations WHERE state = 'open' "
                                          "ORDER BY last_received LIMIT 200").fetchall():
        row = conn.execute("SELECT body->>'decision_wait_s' FROM prod_policies WHERE agent = %s AND status = 'active' "
                           "ORDER BY version DESC LIMIT 1", (agent,)).fetchone()
        wait = float(row[0]) if row else policy.DEFAULT["decision_wait_s"]
        if now - last >= wait:
            score(conn, agent, conv)
            done += 1
    return done


WAITING = "waiting for a person to start judging: the next simulated-traffic session, or Judge waiting now"


def flush_batches(conn, now: float | None = None, force: bool = False, start: bool = False) -> int:
    """Open batches that are full or old enough become requests for the VM. A job is queued for
    one only when someone starts judging (start=True: "Judge waiting now"), or when automatic
    judging is switched on for this machine and the policy says auto; always within the spend guard."""
    now = now or time.time()
    sent = 0
    for batch, agent, convs, created in conn.execute(
            "SELECT id, agent, conversations, created_at FROM prod_judge_batches WHERE state = 'open'").fetchall():
        if not (force or len(convs) >= judging.BATCH_SIZE or now - created >= judging.MAX_WAIT_S):
            continue
        pol = policy.current(conn, agent, rules_for(agent))["body"]
        evs = {c: load(conn, agent, c) for c in dict.fromkeys(convs)}
        judging.write_request(agent, batch, pol["judges"], evs)
        conn.execute("UPDATE prod_judge_batches SET state = 'requested', error = %s WHERE id = %s", (WAITING, batch))
        sent += 1
    queue_waiting(conn, start)
    return sent


def queue_waiting(conn, start: bool = False) -> int:
    """At most one judge job per agent for the oldest batch still waiting, if judging may start."""
    from evalgo import jobs
    for batch, agent, job in conn.execute("SELECT id, agent, job_id FROM prod_judge_batches WHERE state = 'requested' "
                                          "AND job_id IS NOT NULL").fetchall():
        j = jobs.read(job)
        if (j is None or j["status"].get("state") in jobs.FINAL) and not (judging.folder(agent, batch) / "labels.json").exists():
            conn.execute("UPDATE prod_judge_batches SET job_id = NULL, error = %s WHERE id = %s",
                         (f"the judge job ended without labels ({(j or {}).get('status', {}).get('state', 'gone')}); "
                          + WAITING, batch))
    queued = 0
    for agent in [r[0] for r in conn.execute("SELECT DISTINCT agent FROM prod_judge_batches WHERE state = 'requested' "
                                             "AND job_id IS NULL").fetchall()]:
        pol = policy.current(conn, agent, rules_for(agent))["body"]
        if not start and not (judging.auto_enabled() and pol["judging"] == "auto"):
            continue
        batch, convs = conn.execute("SELECT id, conversations FROM prod_judge_batches WHERE agent = %s AND state = "
                                    "'requested' AND job_id IS NULL ORDER BY created_at LIMIT 1", (agent,)).fetchone()
        if (judging.folder(agent, batch) / "labels.json").exists():
            continue                             # a live session judged it already; ingest_labels records it
        estimate = max(0.002, judging.estimate(pol["judges"]) * len(set(convs)) * 1.5)
        why = judging.spend_guard(conn, agent, estimate)
        job, why = (None, why) if why else judging.submit(agent, batch, estimate)
        conn.execute("UPDATE prod_judge_batches SET job_id = %s, error = %s WHERE id = %s", (job, why or None, batch))
        queued += bool(job)
    return queued


def ingest_labels(conn) -> int:
    done = 0
    for batch, agent in conn.execute("SELECT id, agent FROM prod_judge_batches WHERE state = 'requested'").fetchall():
        labels = judging.read_labels(agent, batch)
        if labels is None:
            continue
        pol = policy.current(conn, agent, rules_for(agent))["body"]
        judges = {j["id"]: j for j in pol["judges"]}
        per_item = labels["cost_usd"] / max(1, len(labels["results"]))
        now = time.time()
        for r in labels["results"]:
            j = judges.get(r["judge"])
            if j is None:
                continue   # the judge was removed from the policy since: keep nothing it said
            out = judging.outcome(j, r["label"])
            why = r.get("reason") or f"judge said {r['label']}"
            conn.execute(
                "INSERT INTO prod_results (agent, conversation, check_id, kind, outcome, severity, blocking, why, "
                "evidence, judge_version, cost_usd, at) VALUES (%s,%s,%s,'judge',%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (agent, conversation, check_id, kind) DO UPDATE SET outcome = EXCLUDED.outcome, "
                "why = EXCLUDED.why, evidence = EXCLUDED.evidence, judge_version = EXCLUDED.judge_version, "
                "cost_usd = EXCLUDED.cost_usd, at = EXCLUDED.at",
                (agent, r["conversation"], r["judge"], out, j["severity"], bool(j.get("blocking")), why[:300],
                 json.dumps({"votes": r["votes"], "label": r["label"], "batch": batch}), r["version"], per_item, now))
            conn.execute("UPDATE prod_conversations SET judged_at = %s WHERE agent = %s AND id = %s",
                         (now, agent, r["conversation"]))
            row = conn.execute("SELECT version FROM prod_conversations WHERE agent = %s AND id = %s",
                               (agent, r["conversation"])).fetchone()
            record_failure(conn, agent, r["conversation"], row[0] if row else "unknown",
                           {"check_id": r["judge"], "kind": "judge", "outcome": out, "severity": j["severity"],
                            "blocking": bool(j.get("blocking")), "why": why}, pol)
        conn.execute("UPDATE prod_judge_batches SET state = 'done', cost_usd = %s, finished_at = %s WHERE id = %s",
                     (labels["cost_usd"], now, batch))
        done += 1
    return done


def tick(force_flush: bool = False, now: float | None = None, start_judging: bool = False) -> dict:
    """One pass of the pipeline. Safe to call from anywhere; only one runs at a time.
    now: the clock to decide "quiet long enough" by (tests move it forward)."""
    out = {}
    with db.connect() as conn:
        findings.ensure(conn)
        if not conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK,)).fetchone()[0]:
            return {"busy": True}      # another app process is ticking: one pass at a time, spool included
        try:
            out["spool"] = intake.drain_spool()
            out["scored"] = score_ready(conn, now)
            out["batches"] = flush_batches(conn, now, force=force_flush, start=start_judging)
            out["labelled"] = ingest_labels(conn)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK,))
    return out
