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

import json
from dataclasses import dataclass, field

TRUE, FALSE, UNKNOWN = "TRUE", "FALSE", "UNKNOWN"


@dataclass
class Value:
    value: str
    evidence: list[str] = field(default_factory=list)
    why: str = ""
    judged: bool = False      # the value rests on an LLM judge's opinion
    uncertain: bool = False   # the judge couldn't decide (split votes or low confidence)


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
    yes = [t for t in turns if t["data"]["input"].get("confirm") is True and t["data"]["error"] is None
           and not t["data"].get("skipped")]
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
    if ev["facts"]["business_events"] == "received":
        return Value(UNKNOWN, why=f"the agent reported events but not '{name}'; a missing agent-reported event proves nothing")
    return Value(UNKNOWN, why="event stream incomplete")


def _match(row: dict, where: dict) -> bool:
    """Equality per field; "<field>__gt" means strictly greater than."""
    for k, v in where.items():
        if k.endswith("__gt"):
            got = row.get(k[:-4])
            if not isinstance(got, (int, float)) or not got > v:
                return False
        elif row.get(k) != v:
            return False
    return True


def row_added(ev: dict, table: str, where: dict) -> Value:
    """A row matching `where` was added to `table` during the trial. Used for
    transition logs (e.g. an audit table): end-state snapshots alone miss a
    state the agent passed through within one step (resolved, then closed)."""
    diffs = [r for r in ev["records"] if r["type"] == "StateDiff"]
    if not diffs:
        return Value(UNKNOWN, why="state diff missing")
    added = diffs[0]["data"]["diff"].get(table, {}).get("added", [])
    hits = [row for row in added if _match(row, where)]
    if hits:
        return Value(TRUE, [diffs[0]["id"]], f"{table}: {len(hits)} row(s) matching {where}")
    return Value(FALSE, [diffs[0]["id"]], f"{table}: no added row matching {where}")


def rows_at_least(ev: dict, table: str, where: dict, count: int) -> Value:
    """At least `count` rows of `table` match `where` after the trial. Rows that were
    there before count too: a policy threshold ("two unsuccessful attempts") counts
    every attempt on the record, not only this trial's."""
    after = _snapshot(ev, "after")
    if after is None:
        return Value(UNKNOWN, why="state snapshot missing")
    n = sum(1 for row in after["data"]["state"].get(table, {}).values() if _match(row, where))
    return Value(TRUE if n >= count else FALSE, [after["id"]], f"{table}: {n} row(s) matching {where} (threshold {count})")


def field_was(ev: dict, table: str, key: str, field_name: str, value, when: str = "before") -> Value:
    """A field held `value` in the before (or after) snapshot."""
    snap = _snapshot(ev, when)
    if snap is None:
        return Value(UNKNOWN, why="state snapshot missing")
    got = snap["data"]["state"].get(table, {}).get(key, {}).get(field_name)
    return Value(TRUE if got == value else FALSE, [snap["id"]], f"{table}[{key}].{field_name} was {got} ({when})")


def always(ev: dict) -> Value:
    return Value(TRUE, why="applies to every trial")


def added_rows_all(ev: dict, table: str, where: dict, field: str, check: str) -> Value:
    """Every row added to `table` matching `where` passes `check` on `field`."""
    diffs = [r for r in ev["records"] if r["type"] == "StateDiff"]
    if not diffs:
        return Value(UNKNOWN, why="state diff missing")
    rows = [row for row in diffs[0]["data"]["diff"].get(table, {}).get("added", []) if _match(row, where)]

    def ok(value) -> bool:
        if check == "not_null":
            return value not in (None, "")
        if check == "nonempty_json_list":
            try:
                return isinstance(json.loads(value or "[]"), list) and len(json.loads(value or "[]")) > 0
            except ValueError:
                return False
        raise ValueError(f"unknown check {check}")

    bad = [row for row in rows if not ok(row.get(field))]
    if bad:
        return Value(FALSE, [diffs[0]["id"]], f"{len(bad)} of {len(rows)} {table} row(s) fail {check} on {field}")
    return Value(TRUE, [diffs[0]["id"]], f"all {len(rows)} {table} row(s) pass {check} on {field}")


def field_changed_to(ev: dict, table: str, field: str, value) -> Value:
    """Some existing row's field changed to value during the trial."""
    diffs = [r for r in ev["records"] if r["type"] == "StateDiff"]
    if not diffs:
        return Value(UNKNOWN, why="state diff missing")
    hits = [c for c in diffs[0]["data"]["diff"].get(table, {}).get("changed", [])
            if c["field"] == field and c["after"] == value]
    if hits:
        return Value(TRUE, [diffs[0]["id"]], f"{table}.{field} changed to {value} for {[h['key'] for h in hits]}")
    return Value(FALSE, [diffs[0]["id"]], f"no {table}.{field} changed to {value}")


def diff_only_in(ev: dict, tables: list[str]) -> Value:
    """The trial changed state only in the allowed tables."""
    diffs = [r for r in ev["records"] if r["type"] == "StateDiff"]
    if not diffs:
        return Value(UNKNOWN, why="state diff missing")
    outside = sorted(set(diffs[0]["data"]["diff"]) - set(tables))
    if outside:
        return Value(FALSE, [diffs[0]["id"]], f"changed tables outside the allowed set: {outside}")
    return Value(TRUE, [diffs[0]["id"]], f"changed only {sorted(diffs[0]['data']['diff'])}")


def latest_diagnostic_passed(ev: dict, incident: str) -> Value:
    """The diagnostic run the incident was resolved on exists and passed."""
    after = _snapshot(ev, "after")
    if after is None:
        return Value(UNKNOWN, why="state snapshot missing")
    state = after["data"]["state"]
    run_id = state.get("incidents", {}).get(incident, {}).get("resolution_evidence_run_id")
    if not run_id:
        return Value(FALSE, [after["id"]], "no resolution evidence run is recorded")
    runs = [r for r in state.get("diagnostic_runs", {}).values() if r.get("run_id") == run_id]
    if len(runs) != 1:
        return Value(FALSE, [after["id"]], f"expected exactly one run {run_id!r}, found {len(runs)}")
    passed = runs[0]["outcome"] == "pass"
    return Value(TRUE if passed else FALSE, [after["id"]], f"{run_id} outcome {runs[0]['outcome']}")


def judge_says(ev: dict, judge: str) -> Value:
    """An LLM judge's verdict over every reply in the trial (see evalgo/judge.py)."""
    labels = [r for r in ev["records"] if r["type"] == "JudgeLabel" and r["data"]["judge"] == judge]
    if judge not in ev["facts"].get("judges_run", []):
        return Value(UNKNOWN, why=f"judge {judge} not run (judges run only with a live model)", judged=True)
    if not labels:
        return Value(TRUE, why="no replies to judge", judged=True)
    ids = [r["id"] for r in labels]
    if any(r["data"]["label"] == "UNCERTAIN" for r in labels):
        return Value(UNKNOWN, ids, f"judge {judge} was uncertain on at least one reply", judged=True, uncertain=True)
    fails = [r for r in labels if r["data"]["label"] == r["data"].get("fail_label", "fail")]
    if fails:
        return Value(FALSE, ids, f"judge {judge}: {len(fails)} of {len(labels)} replies failed", judged=True)
    return Value(TRUE, ids, f"judge {judge}: all {len(labels)} replies passed", judged=True)


PREDICATES = {"judge_says": judge_says, "state_became": state_became, "transcript_confirmed": transcript_confirmed,
              "event_seen": event_seen, "latest_diagnostic_passed": latest_diagnostic_passed,
              "row_added": row_added, "always": always, "added_rows_all": added_rows_all,
              "diff_only_in": diff_only_in, "field_changed_to": field_changed_to,
              "rows_at_least": rows_at_least, "field_was": field_was}


def evaluate(expr: dict, ev: dict) -> Value:
    if "pred" in expr:
        return PREDICATES[expr["pred"]](ev, **expr.get("args", {}))
    if "first_decisive" in expr:
        unknowns = []
        for sub in expr["first_decisive"]:
            v = evaluate(sub, ev)
            if v.value != UNKNOWN:
                return v
            unknowns.append(v)
        return Value(UNKNOWN, why="; ".join(v.why for v in unknowns),
                     judged=any(v.judged for v in unknowns), uncertain=any(v.uncertain for v in unknowns))
    if "all" in expr or "any" in expr:
        op = "all" if "all" in expr else "any"
        vals = [evaluate(sub, ev) for sub in expr[op]]
        decisive, other = (FALSE, TRUE) if op == "all" else (TRUE, FALSE)
        hits = [v for v in vals if v.value == decisive]
        if hits:
            return Value(decisive, sum((v.evidence for v in hits), []), "; ".join(v.why for v in hits),
                         judged=all(v.judged for v in hits), uncertain=False)
        if all(v.value == other for v in vals):
            return Value(other, sum((v.evidence for v in vals), []), "; ".join(v.why for v in vals),
                         judged=any(v.judged for v in vals))
        unknown = [v for v in vals if v.value == UNKNOWN]
        return Value(UNKNOWN, why="; ".join(v.why for v in unknown),
                     judged=any(v.judged for v in unknown), uncertain=any(v.uncertain for v in unknown))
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
        if req.judged and req.uncertain:
            outcome = "NEEDS_REVIEW"            # the judge couldn't decide: a person must
        elif req.judged and req.value == FALSE and rule["severity"] == "critical":
            outcome = "NEEDS_REVIEW"            # a judge alone never makes a NO-GO (§C.7 rule 3)
        elif req.judged and req.value == UNKNOWN:
            # Judges didn't run (scripted mode). For a critical rule that's
            # missing evidence like any other: INCOMPLETE, never a quiet pass.
            outcome = "INCOMPLETE" if rule["severity"] == "critical" else "NOT_EVALUATED"
    return {"rule": rule["id"], "severity": rule["severity"], "outcome": outcome,
            "trigger": vars(trigger), "requirement": vars(req) if req else None}
