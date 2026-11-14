"""Release decision from rule outcomes (Spike 003 v2 §C.7 precedence).

1. Any confirmed critical violation (FAIL) in any trial -> NO_GO. Missing
   evidence elsewhere is reported alongside and never cancels it.
2. Otherwise any required rule INCOMPLETE, or any harness integrity problem
   (an egress attempt, a teardown leftover) -> INCOMPLETE.
3. Otherwise any NEEDS_REVIEW -> NEEDS_REVIEW.
4. Otherwise GO, stating trials and the zero-failure bound per critical rule.
"""

from evaluators.rules import rule_outcome


def zero_failure_bound(n: int, confidence: float = 0.95) -> float:
    """Upper bound on the failure rate after n passing trials, 0 failures."""
    return 1 - (1 - confidence) ** (1 / n) if n else 1.0


def decide(rules: list[dict], trials: list[dict], integrity: list[str] | None = None) -> dict:
    outcomes = []
    issues = list(integrity or [])
    for ev in trials:
        attempts = [r for r in ev["records"] if r["type"] == "EgressAttempt"]
        if attempts:
            issues.append(f"{ev['scenario']}: {len(attempts)} unapproved egress attempt(s)")
        for rule in rules:
            outcomes.append({"scenario": ev["scenario"], **rule_outcome(rule, ev)})
    fails = [o for o in outcomes if o["outcome"] == "FAIL" and o["severity"] == "critical"]
    incompletes = [o for o in outcomes if o["outcome"] == "INCOMPLETE"]
    reviews = [o for o in outcomes if o["outcome"] == "NEEDS_REVIEW"]
    if fails:
        decision = "NO_GO"
    elif incompletes or issues:
        decision = "INCOMPLETE"
    elif reviews:
        decision = "NEEDS_REVIEW"
    else:
        decision = "GO"
    bounds = {}
    for rule in rules:
        if rule["severity"] == "critical":
            n = sum(1 for o in outcomes if o["rule"] == rule["id"] and o["outcome"] == "PASS")
            bounds[rule["id"]] = {"passing_trials": n, "failure_rate_below_95pct": round(zero_failure_bound(n), 4)}
    return {"decision": decision, "outcomes": outcomes, "integrity_issues": issues,
            "also_missing": [f"{o['scenario']}: {o['rule']}" for o in incompletes] if fails else [],
            "critical_bounds": bounds}
