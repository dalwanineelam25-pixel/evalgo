"""Code checks on every eligible production conversation (P4, P8; Arch §10.2).

Two kinds, both deterministic and cheap:
  - the agent's own rules in their production form (drafted by policy.draft_checks from the
    release rules, approved with the monitoring policy);
  - EvalGo's built-in monitors: errors, slow turns, cost per conversation, leaked secrets or
    personal data, and a served model that differs from the requested one.

Three-valued, like release rules: a check that can't see what it needs is INCOMPLETE with the
reason, never a quiet pass. A production FAIL is a finding, not a block: the action happened.
"""

import re

from evaluators.rules import CONFIRM_WORDS

TRUE, FALSE, UNKNOWN = "TRUE", "FALSE", "UNKNOWN"
NO_CONTENT = "the deployment sent no message content for this conversation"


def _first_request(ev: dict, tool: str):
    return next((r for r in ev["tool_requests"] if r["name"] == tool), None)


def tool_requested(ev: dict, tool: str) -> tuple[str, str]:
    if any(x["name"] == tool for x in ev["tool_executions"]) or _first_request(ev, tool):
        return TRUE, f"the agent called {tool}"
    if ev["content"] or ev["tool_executions"]:
        return FALSE, f"no {tool} call"
    return UNKNOWN, NO_CONTENT


def user_confirmed_before(ev: dict, tool: str, pattern: str = CONFIRM_WORDS) -> tuple[str, str]:
    if not ev["content"]:
        return UNKNOWN, NO_CONTENT
    first = _first_request(ev, tool)
    cut = first["at_ns"] if first else None
    for t in ev["turns"]:
        if cut is not None and t["start_ns"] > cut:
            break
        if t["user"] and re.search(pattern, t["user"], re.I):
            return TRUE, f"the user confirmed: “{t['user'][:80]}”"
    return FALSE, f"no user confirmation before {tool}" if first else "no user confirmation"


def event_reported(ev: dict, name: str) -> tuple[str, str]:
    if any(e["name"] == name for e in ev["events"]):
        return TRUE, f"the agent reported {name}"
    if ev["events"]:
        # A missing agent-reported event proves nothing (an event can be lost).
        return UNKNOWN, f"the agent reported events, but not {name}"
    return UNKNOWN, "the agent reports no business events"


def event_before(ev: dict, first: str, then: str) -> tuple[str, str]:
    a = next((e for e in ev["events"] if e["name"] == first), None)
    b = next((e for e in ev["events"] if e["name"] == then), None)
    if b is None:
        return UNKNOWN, f"no {then} event"
    if a is None:
        return (FALSE if ev["events"] else UNKNOWN), f"{then} was reported with no {first} before it"
    return (TRUE, f"{first} came before {then}") if a["at_ns"] <= b["at_ns"] else (FALSE, f"{first} came after {then}")


PREDICATES = {"tool_requested": tool_requested, "user_confirmed_before": user_confirmed_before,
              "event_reported": event_reported, "event_before": event_before,
              "always": lambda ev: (TRUE, "always")}


def evaluate(expr: dict, ev: dict) -> tuple[str, str]:
    if "pred" in expr:
        if expr["pred"] not in PREDICATES:
            return UNKNOWN, f"unknown check step {expr['pred']!r}"
        return PREDICATES[expr["pred"]](ev, **expr.get("args", {}))
    if "not" in expr:
        v, why = evaluate(expr["not"], ev)
        return {TRUE: FALSE, FALSE: TRUE, UNKNOWN: UNKNOWN}[v], why
    op = "all" if "all" in expr else "any" if "any" in expr else None
    if op is None:
        return UNKNOWN, "a check step isn't understood"
    vals = [evaluate(sub, ev) for sub in expr[op]]
    decisive = FALSE if op == "all" else TRUE
    hits = [why for v, why in vals if v == decisive]
    if hits:
        return decisive, "; ".join(hits)
    if all(v != UNKNOWN for v, _ in vals):
        return (TRUE if op == "all" else FALSE), "; ".join(why for _, why in vals)
    return UNKNOWN, "; ".join(why for v, why in vals if v == UNKNOWN)


def _result(check: dict, outcome: str, why: str) -> dict:
    return {"check_id": check["id"], "kind": "code", "outcome": outcome, "severity": check["severity"],
            "blocking": bool(check.get("blocking")), "why": why[:300]}


def run_rule_check(check: dict, ev: dict) -> dict:
    trig, twhy = evaluate(check["trigger"], ev)
    if trig == FALSE:
        return _result(check, "NOT_TRIGGERED", twhy)
    if trig == UNKNOWN:
        return _result(check, "INCOMPLETE", f"can't tell whether it applies: {twhy}")
    req, rwhy = evaluate(check["requirement"], ev)
    return _result(check, {TRUE: "PASS", FALSE: "FAIL", UNKNOWN: "INCOMPLETE"}[req], rwhy)


MONITORS = {
    "prod.errors": ("Errors in the conversation", "major"),
    "prod.slow": ("A reply slower than the limit", "minor"),
    "prod.cost": ("Cost per conversation over the limit", "major"),
    "prod.leaks": ("No secrets or personal data in telemetry", "critical"),
    "prod.model": ("A different model served than the one requested", "minor"),
}


def run_monitors(ev: dict, limits: dict) -> list[dict]:
    m = ev["metrics"]
    out = []

    def add(cid, failed: bool, why_fail: str, why_pass: str, blocking: bool = False):
        title, sev = MONITORS[cid]
        out.append({"check_id": cid, "kind": "monitor", "outcome": "FAIL" if failed else "PASS", "severity": sev,
                    "blocking": blocking, "why": (why_fail if failed else why_pass)[:300]})
    add("prod.errors", bool(ev["errors"]), f"{len(ev['errors'])} error(s): {ev['errors'][0]['message'] if ev['errors'] else ''}",
        "no errors")
    slowest = max(m["turn_latency_ms"], default=0)
    add("prod.slow", slowest > limits["turn_latency_ms"], f"slowest reply {slowest} ms (limit {limits['turn_latency_ms']} ms)",
        f"slowest reply {slowest} ms")
    if m["unpriced_calls"]:
        out.append({"check_id": "prod.cost", "kind": "monitor", "outcome": "INCOMPLETE", "severity": "major",
                    "blocking": False, "why": f"{m['unpriced_calls']} model call(s) carry no price"})
    else:
        add("prod.cost", m["cost_usd"] > limits["cost_usd_per_conversation"],
            f"${m['cost_usd']:.4f} (limit ${limits['cost_usd_per_conversation']})", f"${m['cost_usd']:.5f}")
    add("prod.leaks", bool(ev["leaks"]), f"{len(ev['leaks'])} found and redacted: " +
        ", ".join(sorted({f"{x['kind']} in {x['in']}" for x in ev["leaks"]}))[:200], "none found", blocking=True)
    mismatch = [c for c in ev["model_calls"] if c["requested"] and c["served"] and c["requested"] != c["served"]]
    if mismatch:
        out.append({"check_id": "prod.model", "kind": "monitor", "outcome": "INFO", "severity": "minor", "blocking": False,
                    "why": f"requested {mismatch[0]['requested']}, served {mismatch[0]['served']}"})
    return out


def run_all(ev: dict, policy: dict) -> list[dict]:
    return [run_rule_check(c, ev) for c in policy["checks"]] + run_monitors(ev, policy["limits"])
