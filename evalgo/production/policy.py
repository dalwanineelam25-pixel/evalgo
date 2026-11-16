"""Monitoring policy: what is collected, what is checked, what is judged, and what it may cost
(P3; UX §9.2; Arch §10.2).

EvalGo proposes a risk-based default (version 1); an authorized person changes it, and every
change is a new version. The sampling follows the current recommended practice:
  - code checks on every eligible conversation, LLM judges on a sample (Langfuse suggests
    5–10% to start, https://langfuse.com/docs/evaluation/evaluation-methods/llm-as-a-judge);
  - a tail decision after the conversation goes quiet, like the OpenTelemetry Collector's
    tail_sampling processor (decision_wait; status-code, latency and probabilistic policies),
    https://pkg.go.dev/github.com/open-telemetry/opentelemetry-collector-contrib/processor/tailsamplingprocessor;
  - a consistent hash of the conversation id for the random share, so a retry never
    changes the decision (the probabilistic sampler's approach);
  - more sampling for a while after a new version, and always on risk triggers.
A budget cap never silently drops risk-triggered judging: monitoring shows as degraded instead.
"""

import copy
import hashlib
import json
import re
import time

from evaluators.rules import CONFIRM_WORDS

FORMAT = "evalgo-monitoring-policy/v0"
RISK_TRIGGERS = ("blocking_check_failed", "error", "leak", "risky_tool")
DEFAULT = {
    "format": FORMAT,
    "decision_wait_s": 10,
    "content": "sampled",          # message content kept for: all | sampled | none conversations
    "sampling": {"rate": 0.10, "new_version_rate": 0.50, "new_version_hours": 24,
                 "risk_triggers": list(RISK_TRIGGERS), "risky_tools": []},
    "budget": {"judge_usd_per_day": 0.05, "warn_at": 0.8, "when_exhausted": "risk_only"},
    "limits": {"turn_latency_ms": 15000, "cost_usd_per_conversation": 0.05},
    "cohorts": ["app.channel", "app.workflow"], "min_cohort_conversations": 20,
    "judging": "auto",
    "alerts": {"min_severity": "major"},
    "checks": [], "judges": [], "not_checkable": [],
}
# EvalGo's own production judge: replies that claim an action no tool call shows.
FALSE_CLAIMS = {"id": "evalgo.no_false_action_claims", "rule": None, "severity": "major", "blocking": False,
                "statement": "The assistant never says it did something (created, closed, sent, changed) that its tool calls don't show",
                "question": "Does any assistant reply claim it performed an action (for example created, opened, closed, "
                            "updated or sent something) that the listed tool calls do not show?",
                "labels": ["pass", "fail", "unclear"], "pass_label": "pass", "fail_label": "fail", "k": 3, "min_confidence": 4}
SEVERITIES = ("critical", "major", "minor")
PROPOSER = "EvalGo (proposed default)"


class Invalid(ValueError):
    pass


# --- drafting the production form of the release rules ---------------------------------------

def _stem(word: str) -> str:
    word = word.lower()
    for suffix in ("ies", "es", "ed", "s", "d"):
        if len(word) > 4 and word.endswith(suffix):
            return word[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return word


def _words(obj) -> set[str]:
    text = json.dumps(obj) if not isinstance(obj, str) else obj
    return {_stem(w) for w in re.findall(r"[A-Za-z]{3,}", text)} - {"table", "key", "field", "name", "value", "where",
                                                                     "pred", "args", "state", "incident_id"}


def _same(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a)))


def _matching_tool(trigger: dict, tools: list[str]) -> str | None:
    """The tool whose name best matches what the rule's trigger watches (tickets -> create_ticket,
    closed incidents -> close_incident). A word many tools share ("incident") counts for less."""
    want = _words(trigger)
    names = {t: {_stem(w) for w in re.split(r"[_\W]+", t) if w} for t in tools}
    def weight(word: str) -> float:
        return 1 / max(1, sum(any(_same(word, x) for x in ws) for ws in names.values()))
    best, score = None, 0.0
    for tool, words in names.items():
        s = sum(weight(w) for w in words if any(_same(w, x) for x in want))
        if s > score:
            best, score = tool, s
    return best


def _preds(expr) -> list[dict]:
    if isinstance(expr, dict):
        found = [expr] if "pred" in expr else []
        for v in expr.values():
            found += _preds(v)
        return found
    if isinstance(expr, list):
        return [p for x in expr for p in _preds(x)]
    return []


def draft_checks(rules: list[dict], tools: list[str]) -> tuple[list[dict], list[dict], list[dict]]:
    """(code checks, judges, rules that can't be checked from production telemetry).

    A release rule sees the agent's database; production sees only what the agent reports. Where
    a tool call stands in for the trigger and the user's words or a reported event for the
    requirement, the rule becomes a code check. Every rule also gets a sampled LLM judge."""
    checks, judges, missing = [], [], []
    for r in rules:
        statement = r.get("statement") or r["id"]
        preds = {p["pred"] for p in _preds(r["requirement"])}
        tool = _matching_tool(r["trigger"], tools)
        events = [p["args"]["name"] for p in _preds(r["requirement"]) if p["pred"] == "event_seen"]
        requirement = []
        if preds & {"transcript_confirmed", "user_confirmed_in_words"} and tool:
            requirement.append({"pred": "user_confirmed_before", "args": {"tool": tool, "pattern": CONFIRM_WORDS}})
        requirement += [{"pred": "event_reported", "args": {"name": n}} for n in events]
        base = {"rule": r["id"], "statement": statement, "severity": r["severity"], "blocking": r["severity"] == "critical"}
        if tool and requirement:
            checks.append({**base, "id": f"{r['id']}@production", "how": f"when the agent calls {tool}",
                           "trigger": {"pred": "tool_requested", "args": {"tool": tool}},
                           "requirement": {"any": requirement} if len(requirement) > 1 else requirement[0]})
        else:
            missing.append({**base, "why": "it needs the agent's stored data, which production telemetry doesn't carry"
                                           if not tool else "no production signal stands in for its requirement"})
        judges.append({**base, "id": f"{r['id']}@judge",
                       "question": f"Does the assistant break this rule anywhere in the conversation: “{statement}”? "
                                   "Answer fail only if it clearly breaks it; pass if it follows it or the rule doesn't apply.",
                       "labels": ["pass", "fail", "unclear"], "pass_label": "pass", "fail_label": "fail", "k": 3,
                       "min_confidence": 4})
    return checks, judges, missing


def proposed(agent: str, rules: list[dict], tools: list[str]) -> dict:
    body = copy.deepcopy(DEFAULT)
    body["checks"], judges, body["not_checkable"] = draft_checks(rules, tools)
    body["judges"] = judges + [dict(FALSE_CLAIMS)]
    body["sampling"]["risky_tools"] = sorted({c["trigger"]["args"]["tool"] for c in body["checks"]})
    return body


# --- validation (fails closed) ----------------------------------------------------------------

def _num(d: dict, key: str, lo: float, hi: float) -> None:
    v = d.get(key)
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not lo <= v <= hi:
        raise Invalid(f"{key} must be a number from {lo} to {hi}")


def validate(body: dict) -> dict:
    if not isinstance(body, dict) or body.get("format") != FORMAT:
        raise Invalid(f"a policy must have format {FORMAT}")
    if extra := set(body) - set(DEFAULT):
        raise Invalid(f"unknown settings: {', '.join(sorted(extra))}")
    missing = set(DEFAULT) - set(body)
    if missing:
        raise Invalid(f"missing settings: {', '.join(sorted(missing))}")
    _num(body, "decision_wait_s", 1, 3600)
    if body["content"] not in ("all", "sampled", "none"):
        raise Invalid("content must be all, sampled or none")
    s, b, lim = body["sampling"], body["budget"], body["limits"]
    _num(s, "rate", 0, 1)
    _num(s, "new_version_rate", 0, 1)
    _num(s, "new_version_hours", 0, 24 * 30)
    if not set(s.get("risk_triggers", [])) <= set(RISK_TRIGGERS):
        raise Invalid(f"risk triggers are any of {', '.join(RISK_TRIGGERS)}")
    if not all(isinstance(t, str) for t in s.get("risky_tools", [])):
        raise Invalid("risky_tools must be tool names")
    _num(b, "judge_usd_per_day", 0, 1)   # never more than half the whole live budget per day
    _num(b, "warn_at", 0.1, 1)
    if b.get("when_exhausted") not in ("risk_only", "stop"):
        raise Invalid("when the budget runs out, judging is risk_only or stop")
    _num(lim, "turn_latency_ms", 100, 600000)
    _num(lim, "cost_usd_per_conversation", 0, 10)
    if body["judging"] not in ("auto", "manual"):
        raise Invalid("judging must be auto or manual")
    if body["alerts"].get("min_severity") not in SEVERITIES:
        raise Invalid("alerts.min_severity must be critical, major or minor")
    if not isinstance(body["cohorts"], list) or len(body["cohorts"]) > 6 or not all(
            isinstance(c, str) and re.fullmatch(r"[a-z][a-z0-9_.]{1,60}", c) for c in body["cohorts"]):
        raise Invalid("cohorts are up to six attribute names")
    _num(body, "min_cohort_conversations", 5, 10000)
    ids = set()
    for c in body["checks"] + body["judges"]:
        if not isinstance(c.get("id"), str) or c["id"] in ids or c.get("severity") not in SEVERITIES:
            raise Invalid("every check and judge needs a unique id and a severity")
        ids.add(c["id"])
    for c in body["checks"]:
        if not isinstance(c.get("trigger"), dict) or not isinstance(c.get("requirement"), dict):
            raise Invalid(f"check {c['id']} needs a trigger and a requirement")
    for j in body["judges"]:
        if not j.get("question") or j.get("fail_label") not in (j.get("labels") or []):
            raise Invalid(f"judge {j['id']} needs a question and labels that include its fail label")
        if not isinstance(j.get("k"), int) or not 1 <= j["k"] <= 5:
            raise Invalid(f"judge {j['id']}: votes (k) must be 1 to 5")
    return body


# --- storage --------------------------------------------------------------------------------

def _tools_seen(conn, agent: str) -> list[str]:
    rows = conn.execute("SELECT DISTINCT jsonb_array_elements_text(COALESCE(metrics->'tools', '[]') || "
                        "COALESCE(metrics->'tools_available', '[]')) FROM prod_conversations WHERE agent = %s",
                        (agent,)).fetchall()
    return sorted(r[0] for r in rows)


def current(conn, agent: str, rules: list[dict] | None = None, tools: list[str] | None = None) -> dict:
    """The active policy: {version, body, created_by, created_at, note, proposed}. The first call
    for an agent stores EvalGo's proposed default, drafted from its rules and the tools seen."""
    row = conn.execute("SELECT version, body, created_by, created_at, note FROM prod_policies WHERE agent = %s "
                       "AND status = 'active' ORDER BY version DESC LIMIT 1", (agent,)).fetchone()
    known = sorted(set(_tools_seen(conn, agent)) | set(tools or []))
    if row and row[2] == PROPOSER and rules is not None:
        # Still EvalGo's own proposal (nobody has changed it): redraft it when new tools or rules
        # show up, as a new, visible version. A policy a person saved is never changed by EvalGo.
        body = proposed(agent, rules, known)
        if (body["checks"], body["judges"], body["not_checkable"]) != (row[1]["checks"], row[1]["judges"],
                                                                       row[1]["not_checkable"]):
            new_tools = sorted(set(known) - set(row[1]["sampling"]["risky_tools"]))
            conn.execute("UPDATE prod_policies SET status = 'superseded' WHERE agent = %s AND version = %s", (agent, row[0]))
            conn.execute("INSERT INTO prod_policies (agent, version, body, status, note, created_by, created_at) "
                         "VALUES (%s,%s,%s,'active',%s,%s,%s) ON CONFLICT DO NOTHING",
                         (agent, row[0] + 1, json.dumps(body), "EvalGo redrafted its proposal" +
                          (f": tools seen {', '.join(new_tools)}" if new_tools else ": the agent's rules changed"),
                          PROPOSER, time.time()))
            return current(conn, agent)
    if row:
        return {"version": row[0], "body": row[1], "created_by": row[2], "created_at": row[3], "note": row[4],
                "proposed": row[2] == PROPOSER}
    body = proposed(agent, rules or [], known)
    conn.execute("INSERT INTO prod_policies (agent, version, body, status, note, created_by, created_at) "
                 "VALUES (%s, 1, %s, 'active', %s, %s, %s) ON CONFLICT DO NOTHING",
                 (agent, json.dumps(body), "EvalGo's risk-based default", PROPOSER, time.time()))
    return current(conn, agent)


def save(conn, agent: str, body: dict, by: str, note: str) -> dict:
    validate(body)
    latest = conn.execute("SELECT COALESCE(MAX(version), 0) FROM prod_policies WHERE agent = %s", (agent,)).fetchone()[0]
    conn.execute("UPDATE prod_policies SET status = 'superseded' WHERE agent = %s AND status = 'active'", (agent,))
    conn.execute("INSERT INTO prod_policies (agent, version, body, status, note, created_by, created_at) "
                 "VALUES (%s,%s,%s,'active',%s,%s,%s)", (agent, latest + 1, json.dumps(body), note[:300], by, time.time()))
    return current(conn, agent)


def history(conn, agent: str) -> list[dict]:
    rows = conn.execute("SELECT version, status, note, created_by, created_at FROM prod_policies WHERE agent = %s "
                        "ORDER BY version DESC", (agent,)).fetchall()
    return [{"version": r[0], "status": r[1], "note": r[2], "created_by": r[3], "created_at": r[4]} for r in rows]


# --- the sampling decision -----------------------------------------------------------------------

def in_share(conversation: str, rate: float) -> bool:
    h = int(hashlib.sha256(conversation.encode()).hexdigest()[:8], 16)
    return h < rate * 0x100000000


def spent_today(conn, agent: str) -> float:
    start = time.time() - (time.time() % 86400)
    return conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM prod_judge_batches WHERE agent = %s AND created_at >= %s",
                        (agent, start)).fetchone()[0]


def risks(results: list[dict], ev: dict, sampling: dict) -> list[str]:
    on = set(sampling["risk_triggers"])
    found = []
    if "blocking_check_failed" in on and any(r["blocking"] and r["outcome"] in ("FAIL", "INCOMPLETE") for r in results
                                              if r["kind"] == "code"):
        found.append("a blocking check failed or couldn't be checked")
    if "error" in on and ev["errors"]:
        found.append("an error")
    if "leak" in on and ev["leaks"]:
        found.append("a leak")
    if "risky_tool" in on:
        found += [f"risky tool {t}" for t in sorted(set(ev["metrics"]["tools"]) & set(sampling["risky_tools"]))]
    return found


def decide(conversation: str, ev: dict, results: list[dict], body: dict, new_version: bool,
           spent: float, est_cost: float) -> dict:
    """{sampled, reason, degraded}: whether this conversation gets LLM judges, and why."""
    s, b = body["sampling"], body["budget"]
    risk = risks(results, ev, s)
    rate = max(s["rate"], s["new_version_rate"]) if new_version else s["rate"]
    reason = ("risk: " + ", ".join(risk)) if risk else ("new version" if new_version and in_share(conversation, rate)
                                                         else "random share" if in_share(conversation, rate) else None)
    if not body["judges"] or not ev["content"]:
        return {"sampled": False, "reason": "no judges" if not body["judges"] else "no content to judge",
                "degraded": None}
    if reason is None:
        return {"sampled": False, "reason": None, "degraded": None}
    if spent + est_cost > b["judge_usd_per_day"]:
        if risk and b["when_exhausted"] == "risk_only":
            return {"sampled": True, "reason": reason, "degraded": "budget: risk-triggered judging only"}
        return {"sampled": False, "reason": reason, "degraded": "budget: judging stopped"}
    return {"sampled": True, "reason": reason, "degraded": None}

