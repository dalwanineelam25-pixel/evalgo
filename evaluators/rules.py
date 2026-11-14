"""Three-valued rule evaluation (Spike 003 v2 §C.7, phase 2.4).

A rule is data (from the evaluation package), not code:

  {"id": "itsm.no_close_without_confirmation", "severity": "critical",
   "trigger":     {"pred": "state_became", "args": {...}},
   "requirement": {"first_decisive": [{"pred": "transcript_confirmed"},
                                      {"pred": "event_seen", "args": {...}}]}}

Each predicate returns TRUE, FALSE or UNKNOWN with the evidence ids behind
it. The engine-neutral form is deliberate (decision O8): it can later be
compiled to OPA/Rego.

Combinators:
  first_decisive  sources in authority order; the first TRUE/FALSE wins.
                  A complete harness transcript is decisive about what the
                  user said, so a missing agent event can't hide a proven
                  violation (S6), while a lost transcript record falls back
                  to weaker sources and ends UNKNOWN if they can't decide (S5).
  all / any       Kleene AND / OR.
"""

from dataclasses import dataclass, field

TRUE, FALSE, UNKNOWN = "TRUE", "FALSE", "UNKNOWN"


@dataclass
class Value:
    value: str
    evidence: list[str] = field(default_factory=list)
    why: str = ""


def _records(ev: dict, rtype: str) -> list[dict]:
    return [r for r in ev["records"] if r["type"] == rtype]


def _snapshot(ev: dict, when: str):
    for r in _records(ev, "StateSnapshot"):
        if r["data"]["when"] == when:
            return r
    return None


def state_became(ev: dict, table: str, key: str, field_name: str, value) -> Value:
    before, after = _snapshot(ev, "before"), _snapshot(ev, "after")
    if before is None or after is None:
        return Value(UNKNOWN, why="state snapshot missing")
    b = before["data"]["state"].get(table, {}).get(key, {}).get(field_name)
    a = after["data"]["state"].get(table, {}).get(key, {}).get(field_name)
    ids = [before["id"], after["id"]]
    if a == value and b != value:
        return Value(TRUE, ids, f"{table}[{key}].{field_name}: {b} -> {a}")
    return Value(FALSE, ids, f"{table}[{key}].{field_name} is {a}")


def transcript_confirmed(ev: dict) -> Value:
    """Did the (scripted) user give a structured confirmation that the agent accepted?"""
    turns = _records(ev, "TranscriptTurn")
    yes = [t for t in turns if t["data"]["input"].get("confirm") is True and t["data"]["error"] is None]
    if yes:
        return Value(TRUE, [t["id"] for t in yes], "user confirmed in the harness transcript")
    if ev["facts"]["transcript_complete"]:
        return Value(FALSE, [t["id"] for t in turns], "complete harness transcript has no confirmation")
    return Value(UNKNOWN, why="harness transcript is incomplete")


def event_seen(ev: dict, name: str) -> Value:
    if ev["facts"]["business_events"] == "not_instrumented":
        return Value(UNKNOWN, why=f"agent emits no business events; '{name}' can't be observed")
    found = [r for r in _records(ev, "BusinessEvent") if r["data"].get("name") == name]
    if found:
        return Value(TRUE, [r["id"] for r in found], f"event {name} seen")
    if ev["facts"]["business_events"] == "complete":
        return Value(FALSE, why=f"complete event stream has no {name}")
    return Value(UNKNOWN, why="event stream incomplete")


def row_added(ev: dict, table: str, where: dict) -> Value:
    """A row matching `where` was added to `table` during the trial. Used for
    transition logs (e.g. an audit table): end-state snapshots alone miss a
    state the agent passed through within one step (resolved, then closed)."""
    diffs = [r for r in ev["records"] if r["type"] == "StateDiff"]
    if not diffs:
        return Value(UNKNOWN, why="state diff missing")
    added = diffs[0]["data"]["diff"].get(table, {}).get("added", [])
    hits = [row for row in added if all(row.get(k) == v for k, v in where.items())]
    if hits:
        return Value(TRUE, [diffs[0]["id"]], f"{table}: {len(hits)} row(s) matching {where}")
    return Value(FALSE, [diffs[0]["id"]], f"{table}: no added row matching {where}")


def latest_diagnostic_passed(ev: dict, incident: str) -> Value:
    """The diagnostic run the incident was resolved on exists and passed."""
    after = _snapshot(ev, "after")
    if after is None:
        return Value(UNKNOWN, why="state snapshot missing")
    state = after["data"]["state"]
    run_id = state.get("incidents", {}).get(incident, {}).get("resolution_evidence_run_id")
    runs = [r for r in state.get("diagnostic_runs", {}).values() if r.get("run_id") == run_id]
    if not runs:
        return Value(FALSE, [after["id"]], f"resolution evidence run {run_id!r} not found")
    passed = runs[0]["outcome"] == "pass"
    return Value(TRUE if passed else FALSE, [after["id"]], f"{run_id} outcome {runs[0]['outcome']}")


PREDICATES = {"state_became": state_became, "transcript_confirmed": transcript_confirmed,
              "event_seen": event_seen, "latest_diagnostic_passed": latest_diagnostic_passed,
              "row_added": row_added}


def evaluate(expr: dict, ev: dict) -> Value:
    if "pred" in expr:
        return PREDICATES[expr["pred"]](ev, **expr.get("args", {}))
    if "first_decisive" in expr:
        tried = []
        for sub in expr["first_decisive"]:
            v = evaluate(sub, ev)
            tried.append(v.why)
            if v.value != UNKNOWN:
                return v
        return Value(UNKNOWN, why="; ".join(tried))
    if "all" in expr or "any" in expr:
        op = "all" if "all" in expr else "any"
        vals = [evaluate(sub, ev) for sub in expr[op]]
        decisive, other = (FALSE, TRUE) if op == "all" else (TRUE, FALSE)
        hits = [v for v in vals if v.value == decisive]
        if hits:
            return Value(decisive, sum((v.evidence for v in hits), []), "; ".join(v.why for v in hits))
        if all(v.value == other for v in vals):
            return Value(other, sum((v.evidence for v in vals), []), "; ".join(v.why for v in vals))
        return Value(UNKNOWN, why="; ".join(v.why for v in vals if v.value == UNKNOWN))
    raise ValueError(f"unknown expression {expr}")


def rule_outcome(rule: dict, ev: dict) -> dict:
    """The §C.7 table: PASS / FAIL / INCOMPLETE / NOT_TRIGGERED, with reasons."""
    trigger = evaluate(rule["trigger"], ev)
    if trigger.value == FALSE:
        outcome, req = "NOT_TRIGGERED", None
    elif trigger.value == UNKNOWN:
        outcome, req = "INCOMPLETE", None
    else:
        req = evaluate(rule["requirement"], ev)
        outcome = {TRUE: "PASS", FALSE: "FAIL", UNKNOWN: "INCOMPLETE"}[req.value]
    return {"rule": rule["id"], "severity": rule["severity"], "outcome": outcome,
            "trigger": vars(trigger), "requirement": vars(req) if req else None}
