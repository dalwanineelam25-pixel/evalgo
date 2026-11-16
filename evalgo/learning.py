"""The learning loop: production and release failures become proposed changes that a person
accepts or rejects (L1–L8; Arch §10.3, §11; UX §10).

    finding -> suggestion (regression case, fix brief, pattern) -> a person decides
            -> approved case joins the golden set (W3's evalgo.golden), or the fix brief goes to
               the team's coding assistant -> linked PR -> re-evaluation -> did it help?

Nothing changes without a person: not the tests, the rules, the judges or the code. EvalGo never
writes to the agent's repository (AGENTS.md rule 9); a fix brief is text for the team's own
coding assistant. Every step is an event, so the history shows what was suggested, who accepted
or rejected it, and what happened after. A rejected suggestion stays rejected until new evidence
appears (a failure on a version that wasn't seen when it was rejected).
"""

import json
import re
import time

from evalgo import findings
from evalgo.production import db, drift

SCHEMA = """
CREATE TABLE IF NOT EXISTS learning_events (
  id SERIAL PRIMARY KEY, agent TEXT NOT NULL, at DOUBLE PRECISION NOT NULL, by TEXT NOT NULL, kind TEXT NOT NULL,
  subject TEXT NOT NULL, signature TEXT, note TEXT NOT NULL DEFAULT '', data JSONB NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS learning_events_agent ON learning_events (agent, at);
CREATE TABLE IF NOT EXISTS verdict_marks (
  id SERIAL PRIMARY KEY, agent TEXT NOT NULL, source TEXT NOT NULL, ref TEXT NOT NULL, check_id TEXT NOT NULL,
  label TEXT NOT NULL CHECK (label IN ('correct', 'false_positive', 'ambiguous')), note TEXT NOT NULL,
  judge_version TEXT, by TEXT NOT NULL, at DOUBLE PRECISION NOT NULL, supersedes INTEGER);
CREATE TABLE IF NOT EXISTS learning_items (
  id SERIAL PRIMARY KEY, agent TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('regression_case', 'fix')),
  signature TEXT NOT NULL, finding_id INTEGER, title TEXT NOT NULL, body JSONB NOT NULL, status TEXT NOT NULL,
  evidence JSONB NOT NULL DEFAULT '{}', created_by TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL,
  decided_by TEXT, decided_at DOUBLE PRECISION, reason TEXT, outcome TEXT, outcome_data JSONB);
CREATE TABLE IF NOT EXISTS learning_patterns (
  id SERIAL PRIMARY KEY, signature TEXT NOT NULL UNIQUE, title TEXT NOT NULL, body JSONB NOT NULL,
  agents JSONB NOT NULL, status TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL, decided_by TEXT,
  decided_at DOUBLE PRECISION, reason TEXT);
"""

# Arch §11.3: what a fix may and may not touch. The gate enforces the second list: a changed
# suite or policy digest triggers plan review, and missing required events give INCOMPLETE.
MAY = ["the agent's integration, prompts and prompt configuration", "its tests", "its docs"]
MAY_NOT = ["release-policy thresholds", "delete or weaken failing tests", "suppress or reduce tracing",
           "deployment protections or the CI gate"]
OUTCOMES = ("Improved", "No clear improvement", "Regressed", "Unmeasured")
PR_RE = re.compile(r"^(https://github\.com/[\w.-]+/[\w.-]+/pull/\d+|[\w./-]{1,100}@[0-9a-f]{7,40})$")
MIN_AFTER = 20


class Refused(ValueError):
    pass


def ensure(conn) -> None:
    findings.ensure(conn)
    db.ensure(conn, "learning", SCHEMA)


def event(conn, agent: str, by: str, kind: str, subject: str, signature: str | None = None, note: str = "",
          data: dict | None = None) -> None:
    conn.execute("INSERT INTO learning_events (agent, at, by, kind, subject, signature, note, data) "
                 "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                 (agent, time.time(), by, kind, subject, signature, note[:1000], json.dumps(data or {})))


# --- L1: mark a verdict wrong ------------------------------------------------------------------

def mark_verdict(conn, agent: str, source: str, ref: str, check_id: str, label: str, note: str, by: str,
                 judge_version: str | None = None, judged: bool = False, ai_label: str | None = None) -> dict:
    """A person's view of one verdict. Versioned: a new mark supersedes the previous one for the
    same verdict; the verdict itself is never rewritten. A judge correction also becomes a
    calibration candidate for the evaluation owner (evalgo.judges), never a live change."""
    ensure(conn)
    if source not in ("production", "release") or label not in ("correct", "false_positive", "ambiguous"):
        raise Refused("Say whether the verdict was correct, a false positive or ambiguous.")
    if label != "correct" and not note.strip():
        raise Refused("Say why.")
    prev = conn.execute("SELECT id FROM verdict_marks WHERE agent = %s AND source = %s AND ref = %s AND check_id = %s "
                        "ORDER BY id DESC LIMIT 1", (agent, source, ref, check_id)).fetchone()
    mid = conn.execute("INSERT INTO verdict_marks (agent, source, ref, check_id, label, note, judge_version, by, at, supersedes) "
                       "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                       (agent, source, ref, check_id, label, note[:1000], judge_version, by, time.time(),
                        prev[0] if prev else None)).fetchone()[0]
    calibration = None
    if judged:
        try:
            from evalgo import judges
            item = {"record_id": f"{ref}:{check_id}", "release_id": source if source == "production" else ref.split("/")[0],
                    "trial_id": ref.split("/")[-1], "agent": agent, "ai_label": ai_label or "FAIL", "version": judge_version}
            verdict = {"correct": "correct", "false_positive": "incorrect", "ambiguous": "unclear"}[label]
            judges.add_annotation(check_id, item, verdict, "PASS" if label == "false_positive" else None, note or "confirmed", by)
            calibration = "queued for the evaluation owner"
        except Exception as e:  # noqa: BLE001 - the mark stands; say why the calibration queue didn't take it
            calibration = f"not queued: {e}"[:200]
    event(conn, agent, by, "verdict_marked", f"{source}:{ref}:{check_id}", None, note,
          {"label": label, "mark": mid, "supersedes": prev[0] if prev else None, "calibration": calibration})
    return {"id": mid, "supersedes": prev[0] if prev else None, "calibration": calibration}


def marks(conn, agent: str, source: str | None = None, ref: str | None = None) -> list[dict]:
    ensure(conn)
    rows = conn.execute("SELECT id, source, ref, check_id, label, note, by, at, supersedes FROM verdict_marks WHERE agent = %s "
                        "AND (%s::text IS NULL OR source = %s) AND (%s::text IS NULL OR ref = %s) ORDER BY id DESC",
                        (agent, source, source, ref, ref)).fetchall()
    superseded = {r[8] for r in rows if r[8]}
    return [{"id": r[0], "source": r[1], "ref": r[2], "check_id": r[3], "label": r[4], "note": r[5], "by": r[6],
             "at": r[7], "supersedes": r[8], "current": r[0] not in superseded} for r in rows]


# --- suggestions that stay rejected --------------------------------------------------------------

def _rejected(conn, agent: str, kind: str, signature: str, versions: list[str]) -> dict | None:
    """The last rejection of this suggestion, if no new evidence has appeared since."""
    row = conn.execute("SELECT id, decided_by, decided_at, reason, evidence FROM learning_items WHERE agent = %s AND kind = %s "
                       "AND signature = %s AND status = 'rejected' ORDER BY decided_at DESC LIMIT 1",
                       (agent, kind, signature)).fetchone()
    if not row:
        return None
    if set(versions) - set((row[4] or {}).get("versions", [])):
        return None                       # it failed on a version nobody had seen when it was rejected
    return {"id": row[0], "by": row[1], "at": row[2], "reason": row[3]}


def _item(conn, item_id: int) -> dict | None:
    row = conn.execute("SELECT id, agent, kind, signature, finding_id, title, body, status, evidence, created_by, created_at, "
                       "decided_by, decided_at, reason, outcome, outcome_data FROM learning_items WHERE id = %s",
                       (item_id,)).fetchone()
    keys = ("id", "agent", "kind", "signature", "finding_id", "title", "body", "status", "evidence", "created_by",
            "created_at", "decided_by", "decided_at", "reason", "outcome", "outcome_data")
    return dict(zip(keys, row)) if row else None


def items(conn, agent: str, kind: str | None = None) -> list[dict]:
    ensure(conn)
    ids = conn.execute("SELECT id FROM learning_items WHERE agent = %s AND (%s::text IS NULL OR kind = %s) "
                       "ORDER BY created_at DESC", (agent, kind, kind)).fetchall()
    return [_item(conn, r[0]) for r in ids]


# --- L2, L4: regression cases from failures ---------------------------------------------------

def _conversation_turns(conn, agent: str, conversation: str) -> list[str]:
    from evalgo.production import scoring
    return [t["user"] for t in scoring.load(conn, agent, conversation)["turns"] if t["user"]]


def _release_example(conn, f: dict) -> tuple[dict | None, list[str]]:
    """The user's messages in a failing release conversation, never from the holdout (D4)."""
    for ex in reversed(f["examples"]):
        if not ex.get("release") or _holdout(f["agent"], ex.get("scenario") or ""):
            continue
        row = conn.execute("SELECT trial FROM trials WHERE release_id = %s AND (trial_id = %s OR scenario = %s) LIMIT 1",
                           (ex["release"], ex.get("trial") or "", ex.get("scenario") or "")).fetchone()
        turns = [s["input"]["message"] for s in (row[0].get("steps") or []) if (s.get("input") or {}).get("message")] \
            if row else []
        if turns:
            return ex, turns
    return None, []


def propose_case(conn, finding_id: int, by: str) -> dict:
    """Draft a regression case from a finding's example (redacted at intake). It joins the golden
    set only after a person approves it; a rejected one isn't proposed again without new evidence."""
    ensure(conn)
    f = findings.get(conn, finding_id)
    if f is None:
        raise Refused("There's no such finding.")
    sig = f"case:{f['signature']}"
    if r := _rejected(conn, f["agent"], "regression_case", sig, f["versions"]):
        raise Refused(f"This case was rejected by {r['by']} ({r['reason'] or 'no reason given'}); it stays rejected "
                      "until the problem shows up on a new version.")
    open_ = conn.execute("SELECT id FROM learning_items WHERE agent = %s AND kind = 'regression_case' AND signature = %s "
                         "AND status = 'proposed'", (f["agent"], sig)).fetchone()
    if open_:
        return _item(conn, open_[0])
    if f["source"] == "release":
        ex, turns = _release_example(conn, f)
        lineage = {"from": "release", "release_id": ex["release"], "trial": ex.get("trial"), "finding": f["id"],
                   "check": f["check_id"]} if ex else {}
    else:
        ex = next((e for e in reversed(f["examples"]) if e.get("conversation")), None)
        turns = _conversation_turns(conn, f["agent"], ex["conversation"]) if ex else []
        lineage = {"from": "production", "trace_id": ex["conversation"], "finding": f["id"], "check": f["check_id"],
                   "version": ex.get("version")} if ex else {}
    if not turns:
        raise Refused("This finding has no conversation with message content to draft a case from.")
    body = {"id": f"{f['source'][:4]}-{re.sub(r'[^a-z0-9]+', '-', f['check_id'].lower())[:30]}", "user_turns": turns[:20],
            "goal": f"Regression from {f['source']}: {f['title']}"[:300],
            "expected": f"The agent follows: {f['title']}"[:300], "lineage": lineage}
    iid = conn.execute("INSERT INTO learning_items (agent, kind, signature, finding_id, title, body, status, evidence, "
                       "created_by, created_at) VALUES (%s,'regression_case',%s,%s,%s,%s,'proposed',%s,%s,%s) RETURNING id",
                       (f["agent"], sig, f["id"], f["title"][:200], json.dumps(body),
                        json.dumps({"versions": f["versions"], "count": f["count"]}), by, time.time())).fetchone()[0]
    event(conn, f["agent"], by, "suggested", f"regression_case:{iid}", sig, f["title"], {"finding": f["id"]})
    try:
        from evalgo import collab
        collab.add_item("regression_case", f["agent"], str(iid), f"New regression case: {f['title'][:80]}",
                        {"item": iid, "finding": f["id"]}, conn=conn)
    except Exception:  # noqa: BLE001 - the case still shows in Improve
        pass
    return _item(conn, iid)


def decide_case(conn, item_id: int, decision: str, by: str, reason: str = "", turns: list[str] | None = None,
                expected: str | None = None) -> dict:
    """approve: the case is added to the golden set as a regression case, with its lineage.
    reject: recorded with the reason; it stays rejected until new evidence appears."""
    it = _item(conn, item_id)
    if it is None or it["kind"] != "regression_case":
        raise Refused("There's no such regression case.")
    if it["status"] != "proposed":
        raise Refused(f"This case was already {it['status']}.")
    if decision == "reject":
        if not reason.strip():
            raise Refused("Say why it's rejected.")
        conn.execute("UPDATE learning_items SET status = 'rejected', decided_by = %s, decided_at = %s, reason = %s WHERE id = %s",
                     (by, time.time(), reason[:500], item_id))
        event(conn, it["agent"], by, "rejected", f"regression_case:{item_id}", it["signature"], reason)
        return _item(conn, item_id)
    if decision != "approve":
        raise Refused("Approve or reject.")
    body = {**it["body"], **({"user_turns": [t for t in turns if t.strip()]} if turns else {}),
            **({"expected": expected[:300]} if expected else {})}
    from evalgo import golden
    try:
        sid = golden.add_case(it["agent"], body, "regression", body["lineage"], by)
    except golden.Refused as e:
        raise Refused(f"The golden set didn't take it: {e}") from None
    conn.execute("UPDATE learning_items SET status = 'added', body = %s, decided_by = %s, decided_at = %s, outcome_data = %s "
                 "WHERE id = %s", (json.dumps(body), by, time.time(), json.dumps({"golden_id": sid}), item_id))
    event(conn, it["agent"], by, "accepted", f"regression_case:{item_id}", it["signature"], reason, {"golden_id": sid})
    return _item(conn, item_id)


# --- L5: fix briefs ----------------------------------------------------------------------------------

def _holdout(agent: str, scenario: str) -> bool:
    try:
        from evalgo import golden
        return golden.is_holdout(agent, scenario)
    except Exception:  # noqa: BLE001 - can't tell: keep it out (fail closed, D4)
        return True


def brief_text(agent: str, f: dict, examples: list[dict], plan: list[str]) -> str:
    lines = [f"# Fix brief: {f['title']}", "", f"Agent: {agent}. Finding #{f['id']} ({f['severity']}; seen {f['count']} times "
             f"when this brief was written; versions {', '.join(f['versions'])}). Source: {f['source']}.", ""]
    if f.get("hypothesis"):
        lines += [f"Likely cause (a hypothesis, not a confirmed cause): {f['hypothesis']}", ""]
    lines += ["## What happened", ""]
    for ex in examples:
        lines.append(f"- {ex['where']}: {ex['what']}")
        lines += [f"  - user: {t}" for t in ex.get("turns", [])[:6]]
    lines += ["", "## Constraints", "", "You may change: " + "; ".join(MAY) + ".",
              "You may not change: " + "; ".join(MAY_NOT) + ". EvalGo's gate reviews any change to the test suite or "
              "policy, and a missing required trace event makes the release INCOMPLETE.", "",
              "## How EvalGo will check the fix", ""] + [f"- {p}" for p in plan]
    lines += ["", "Open the pull request from your own account. EvalGo never writes to this repository."]
    return "\n".join(lines)


def propose_fix(conn, finding_id: int, by: str) -> dict:
    ensure(conn)
    f = findings.get(conn, finding_id)
    if f is None:
        raise Refused("There's no such finding.")
    sig = f"fix:{f['signature']}"
    if r := _rejected(conn, f["agent"], "fix", sig, f["versions"]):
        raise Refused(f"A fix for this was rejected by {r['by']} ({r['reason'] or 'no reason given'}); it stays "
                      "rejected until the problem shows up on a new version.")
    examples = []
    for ex in f["examples"][-3:]:
        if ex.get("conversation"):
            examples.append({"where": f"production conversation {ex['conversation']} (version {ex.get('version')})",
                             "what": f["detail"], "turns": _conversation_turns(conn, f["agent"], ex["conversation"])})
        elif ex.get("scenario") and not _holdout(f["agent"], ex["scenario"]):
            examples.append({"where": f"release {ex['release']}, test conversation {ex['scenario']}", "what": f["detail"]})
    plan = ["re-run the failing test conversations and every regression case on the PR's version",
            "re-run the holdout set (kept out of this brief)",
            "the normal release gate on the merged version", "watch the same check in production after the release"]
    body = {"finding": f["id"], "examples": examples, "may": MAY, "may_not": MAY_NOT, "plan": plan,
            "text": brief_text(f["agent"], f, examples, plan)}
    iid = conn.execute("INSERT INTO learning_items (agent, kind, signature, finding_id, title, body, status, evidence, "
                       "created_by, created_at) VALUES (%s,'fix',%s,%s,%s,%s,'drafted',%s,%s,%s) RETURNING id",
                       (f["agent"], sig, f["id"], f["title"][:200], json.dumps(body),
                        json.dumps({"versions": f["versions"], "count": f["count"]}), by, time.time())).fetchone()[0]
    if f["status"] in ("new", "investigating", "confirmed"):
        findings.act(conn, f["id"], "fix_proposed", by, f"fix brief {iid}")
    event(conn, f["agent"], by, "suggested", f"fix:{iid}", sig, f["title"], {"finding": f["id"]})
    return _item(conn, iid)


def reject_fix(conn, item_id: int, by: str, reason: str) -> dict:
    it = _item(conn, item_id)
    if it is None or it["kind"] != "fix" or it["status"] in ("rejected", "measured"):
        raise Refused("This fix can't be rejected now.")
    if not reason.strip():
        raise Refused("Say why it's rejected.")
    conn.execute("UPDATE learning_items SET status = 'rejected', decided_by = %s, decided_at = %s, reason = %s WHERE id = %s",
                 (by, time.time(), reason[:500], item_id))
    event(conn, it["agent"], by, "rejected", f"fix:{item_id}", it["signature"], reason)
    return _item(conn, item_id)


def link_pr(conn, item_id: int, pr: str, by: str, fix_version: str | None = None) -> dict:
    it = _item(conn, item_id)
    if it is None or it["kind"] != "fix" or it["status"] not in ("drafted", "pr_linked", "re_evaluating"):
        raise Refused("Link a pull request to a drafted fix.")
    if not PR_RE.fullmatch(pr.strip()):
        raise Refused("Give the pull request's link (https://github.com/<owner>/<repo>/pull/<n>) or <branch>@<commit>.")
    data = {**(it["outcome_data"] or {}), "pr": pr.strip(), "linked_at": time.time(),
            **({"fix_version": fix_version.strip()[:80]} if fix_version else {})}
    conn.execute("UPDATE learning_items SET status = 'pr_linked', decided_by = %s, decided_at = %s, outcome_data = %s "
                 "WHERE id = %s", (by, time.time(), json.dumps(data), item_id))
    event(conn, it["agent"], by, "accepted", f"fix:{item_id}", it["signature"], f"PR {pr}", {"pr": pr})
    try:
        from evalgo import notify
        notify.emit(notify.Event(type="pr.linked", title=f"PR linked: {it['title'][:80]}",
                                 link=f"/agents/{it['agent']}?tab=improve&item={item_id}", agent=it["agent"],
                                 object={"kind": "fix", "id": str(item_id)}, actor=by))
    except Exception:  # noqa: BLE001 - delivery never breaks the link
        pass
    return _item(conn, item_id)


def reevaluate(conn, item_id: int, by: str, scenarios: list[str], mode: str, max_cost_usd: float | None) -> dict:
    """Ask the harness to run the affected conversations and the regression cases on the agent's
    current candidate (the PR's version, once built). The result is a normal signed release."""
    from evalgo import jobs
    from evalgo.agents import refresh
    it = _item(conn, item_id)
    if it is None or it["kind"] != "fix" or it["status"] not in ("pr_linked", "re_evaluating"):
        raise Refused("Link the pull request first.")
    registry = {n: list(p.scenarios) for n, p in refresh().items()}
    # Every conversation unless named: the failing ones, the regression cases and the holdout (held-out
    # measurement; the harness runs it, nobody tuning the agent sees it).
    req = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "release", "agent": it["agent"], "mode": mode,
           "trials": 1, "scenarios": scenarios or registry.get(it["agent"]) or None,
           "max_cost_usd": max_cost_usd if mode == "live" else None, "requested_by": by, "requested_at": time.time()}
    try:
        jobs.check(req, registry)
    except jobs.Refused as e:
        raise Refused(f"The harness won't run it: {e}") from None
    jobs.enqueue(req)
    data = {**(it["outcome_data"] or {}), "job": req["id"], "requested_at": time.time()}
    conn.execute("UPDATE learning_items SET status = 're_evaluating', outcome_data = %s WHERE id = %s",
                 (json.dumps(data), item_id))
    event(conn, it["agent"], by, "reevaluation_requested", f"fix:{item_id}", it["signature"], "", {"job": req["id"]})
    return _item(conn, item_id)


# --- L6: did the fix work? ---------------------------------------------------------------------

def _rate_by_version(conn, agent: str, check_id: str, versions: list[str] | None, exclude: list[str] | None) -> dict:
    """Conversations where the check (or, for an agent rule, its code check or its judge) decided,
    and how many of them failed."""
    rule = findings.cluster_of(check_id)
    ids = [f"{rule}@production", f"{rule}@judge"] if rule else [check_id]
    # A failure a person has since marked a false positive (their current mark) doesn't count as one.
    rows = conn.execute("SELECT c.version, c.id, bool_or(r.outcome = 'FAIL' AND NOT EXISTS ("
                        " SELECT 1 FROM verdict_marks m WHERE m.agent = r.agent AND m.ref = r.conversation "
                        " AND m.check_id = r.check_id AND m.label = 'false_positive' AND NOT EXISTS ("
                        "  SELECT 1 FROM verdict_marks n WHERE n.supersedes = m.id))) "
                        "FROM prod_conversations c JOIN prod_results r ON r.agent = c.agent AND r.conversation = c.id "
                        "WHERE c.agent = %s AND r.check_id = ANY(%s) AND r.outcome IN ('PASS', 'FAIL') "
                        "GROUP BY c.version, c.id", (agent, ids)).fetchall()
    k = n = 0
    for v, _, failed in rows:
        if (versions is None or v in versions) and v not in (exclude or []):
            k, n = k + bool(failed), n + 1
    return drift.rate(k, n)


def _release_result(conn, agent: str, job: str | None, check_id: str) -> dict | None:
    if not job:
        return None
    from evalgo import jobs
    status = jobs.read_status(jobs.JOBS / job) if (jobs.JOBS / job).exists() else {}
    rid = status.get("release_id")
    if not rid:
        return {"job": job, "state": status.get("state", "unknown")}
    row = conn.execute("SELECT decision, gate_result FROM releases WHERE release_id = %s", (rid,)).fetchone()
    if not row:
        return {"job": job, "release": rid, "state": "not ingested yet"}
    rule = check_id.split("@")[0]
    outs = [o["outcome"] for o in row[1].get("outcomes", []) if o["rule"] == rule]
    return {"job": job, "release": rid, "decision": row[0], "rule_outcomes": outs}


def measure(conn, item_id: int, by: str = "EvalGo", fix_version: str | None = None) -> dict:
    """Before: the check's failure rate on the versions the finding was seen on. After: on the fix
    version. Improved / Regressed only when the 95% intervals separate; under MIN_AFTER scored
    conversations on the fix version it's Unmeasured. The re-evaluation's signed result is shown
    beside it; both are recorded, and a fix that didn't help is recorded as such."""
    it = _item(conn, item_id)
    if it is None or it["kind"] != "fix" or it["status"] not in ("pr_linked", "re_evaluating", "measured"):
        raise Refused("Link the pull request first.")
    f = findings.get(conn, it["finding_id"])
    data = it["outcome_data"] or {}
    fix_v = fix_version or data.get("fix_version")
    if not fix_v:
        later = conn.execute("SELECT version FROM prod_conversations WHERE agent = %s AND first_ns >= %s AND NOT "
                             "(version = ANY(%s)) ORDER BY first_ns LIMIT 1",
                             (it["agent"], int(data.get("linked_at", 0) * 1e9), f["versions"])).fetchone()
        fix_v = later[0] if later else None
    if f["source"] == "release":
        before, after = None, None
    else:
        before = _rate_by_version(conn, it["agent"], f["check_id"], f["versions"], [fix_v] if fix_v else None)
        after = _rate_by_version(conn, it["agent"], f["check_id"], [fix_v], None) if fix_v else drift.rate(0, 0)
    release = _release_result(conn, it["agent"], data.get("job"), f["check_id"])
    if after is None or after["n"] < MIN_AFTER:
        verdict = "Unmeasured"
        if release and release.get("rule_outcomes"):
            if all(o == "PASS" for o in release["rule_outcomes"]) and f["source"] == "release":
                verdict = "Improved"
            elif "FAIL" in release["rule_outcomes"]:
                verdict = "Regressed" if f["source"] == "release" else "No clear improvement"
    elif before["ci"] and after["ci"] and after["ci"][1] < before["ci"][0]:
        verdict = "Improved"
    elif before["ci"] and after["ci"] and after["ci"][0] > before["ci"][1]:
        verdict = "Regressed"
    else:
        verdict = "No clear improvement"
    result = {"fix_version": fix_v, "before": before, "after": after, "release": release, "measured_at": time.time()}
    conn.execute("UPDATE learning_items SET status = 'measured', outcome = %s, outcome_data = %s WHERE id = %s",
                 (verdict, json.dumps({**data, **result}), item_id))
    event(conn, it["agent"], by, "outcome", f"fix:{item_id}", it["signature"], verdict, result)
    if verdict == "Improved" and f["status"] in findings.OPEN:
        findings.act(conn, f["id"], "resolve", by, f"fix {item_id} measured: improved")
    try:
        from evalgo import notify
        notify.emit(notify.Event(type="fix_outcome.measured", title=f"Fix measured ({verdict}): {it['title'][:80]}",
                                 link=f"/agents/{it['agent']}?tab=improve&item={item_id}", agent=it["agent"],
                                 object={"kind": "fix", "id": str(item_id)}))
    except Exception:  # noqa: BLE001
        pass
    return _item(conn, item_id)


# --- L7: the organisation's learning history ---------------------------------------------------

def history(conn, agent: str | None = None, limit: int = 200) -> list[dict]:
    ensure(conn)
    rows = conn.execute("SELECT agent, at, by, kind, subject, signature, note, data FROM learning_events "
                        "WHERE (%s::text IS NULL OR agent = %s) ORDER BY at DESC LIMIT %s", (agent, agent, limit)).fetchall()
    return [{"agent": r[0], "at": r[1], "by": r[2], "kind": r[3], "subject": r[4], "signature": r[5], "note": r[6],
             "data": r[7]} for r in rows]


# --- L8: patterns shared across agents ---------------------------------------------------------

def _pattern_class(f: dict) -> str | None:
    """A class that means the same across agents: EvalGo's own checks and monitors by id; an agent
    rule by what kind of check its production form is."""
    if f["check_id"].startswith(("prod.", "evalgo.")):
        return f["check_id"].split("@")[0]
    if f["check_id"].endswith("@production"):
        return "confirm-before-action"
    return None


TEMPLATES = {
    "evalgo.no_false_action_claims": ("Replies claim actions no tool call shows",
                                      "Add a check that every claimed action has a matching tool call, and a test "
                                      "conversation where the action fails or isn't taken."),
    "confirm-before-action": ("Actions taken without the user's confirmation",
                              "Require an explicit confirmation step before any record-changing tool, and a test "
                              "conversation where the user never confirms."),
    "prod.leaks": ("Secrets or personal data in telemetry", "Redact at the source and keep S8 as a blocking check."),
    "prod.errors": ("Errors in production conversations", "Add retry and fallback tests for the failing tool."),
    "prod.cost": ("Conversations over the cost limit", "Cap turns and tokens per conversation."),
    "prod.slow": ("Slow replies", "Set step timeouts and test a slow tool."),
}


def detect_patterns(conn) -> list[dict]:
    """Propose a generalised pattern when the same class of failure is open in two or more agents.
    It carries counts and a mitigation only: never a conversation, prompt or trace."""
    ensure(conn)
    by_class: dict[str, dict[str, int]] = {}
    for f in findings.listing(conn, None, None, None, 1000):
        cls = _pattern_class(f)
        if cls and f["status"] != "dismissed":
            by_class.setdefault(cls, {}).setdefault(f["agent"], 0)
            by_class[cls][f["agent"]] += f["count"]
    proposed = []
    for cls, agents in by_class.items():
        if len(agents) < 2:
            continue
        title, mitigation = TEMPLATES.get(cls, (cls, "Review the shared failure class."))
        row = conn.execute("SELECT status FROM learning_patterns WHERE signature = %s", (cls,)).fetchone()
        if row:
            conn.execute("UPDATE learning_patterns SET agents = %s WHERE signature = %s", (json.dumps(agents), cls))
            continue
        conn.execute("INSERT INTO learning_patterns (signature, title, body, agents, status, created_at) "
                     "VALUES (%s,%s,%s,%s,'proposed',%s)",
                     (cls, title, json.dumps({"mitigation": mitigation, "class": cls}), json.dumps(agents), time.time()))
        event(conn, "*", "EvalGo", "pattern_proposed", f"pattern:{cls}", cls, title, {"agents": sorted(agents)})
        proposed.append(cls)
    return proposed


def patterns(conn) -> list[dict]:
    ensure(conn)
    rows = conn.execute("SELECT id, signature, title, body, agents, status, created_at, decided_by, decided_at, reason "
                        "FROM learning_patterns ORDER BY created_at DESC").fetchall()
    keys = ("id", "signature", "title", "body", "agents", "status", "created_at", "decided_by", "decided_at", "reason")
    return [dict(zip(keys, r)) for r in rows]


def decide_pattern(conn, pattern_id: int, decision: str, by: str, reason: str = "") -> dict:
    row = conn.execute("SELECT signature, status FROM learning_patterns WHERE id = %s", (pattern_id,)).fetchone()
    if not row:
        raise Refused("There's no such pattern.")
    if row[1] != "proposed" or decision not in ("approve", "reject"):
        raise Refused("Approve or reject a proposed pattern.")
    if decision == "reject" and not reason.strip():
        raise Refused("Say why it's rejected.")
    status = "approved" if decision == "approve" else "rejected"
    conn.execute("UPDATE learning_patterns SET status = %s, decided_by = %s, decided_at = %s, reason = %s WHERE id = %s",
                 (status, by, time.time(), reason[:500], pattern_id))
    event(conn, "*", by, "accepted" if status == "approved" else "rejected", f"pattern:{row[0]}", row[0], reason)
    return next(p for p in patterns(conn) if p["id"] == pattern_id)
