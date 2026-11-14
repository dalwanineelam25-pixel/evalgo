"""Release decision from rule outcomes (Spike 003 v2 §C.7 precedence).

1. Any confirmed critical violation (FAIL) in any trial -> NO_GO. Missing
   evidence elsewhere is reported alongside and never cancels it.
2. Otherwise any rule INCOMPLETE, or any integrity problem (an egress
   attempt, a trial that stopped early, a teardown leftover, too few passing
   trials for the release policy, no critical rule evaluated at all) -> INCOMPLETE.
3. Otherwise any NEEDS_REVIEW -> NEEDS_REVIEW.
4. Otherwise GO, stating trials and the zero-failure bound per critical rule.
Every doubt ends as "not GO".
"""

from evaluators.rules import rule_outcome


def zero_failure_bound(n: int, confidence: float = 0.95) -> float:
    """Upper bound on the failure rate after n passing trials, 0 failures."""
    return 1 - (1 - confidence) ** (1 / n) if n else 1.0


def trial_issues(ev: dict) -> list[str]:
    """Integrity problems in one trial's evidence."""
    issues = list(ev.get("integrity", []))
    attempts = [r for r in ev["records"] if r["type"] == "EgressAttempt"]
    if attempts:
        issues.append(f"{ev['scenario']}: {len(attempts)} unapproved egress attempt(s)")
    facts = ev.get("facts", {})
    if facts.get("stopped_early"):
        issues.append(f"{ev['scenario']}: the trial stopped early ({facts['stopped_early']}); "
                      "rules it didn't reach can't count as passed")
    if facts.get("capture_ok") is False:
        issues.append(f"{ev['scenario']}: the egress capture failed, so escape attempts may be unrecorded")
    return issues


def aggregate(outcomes: list[dict], issues: list[str], rules: list[dict], policy: dict | None = None) -> dict:
    issues = list(issues)
    critical = [r["id"] for r in rules if r["severity"] == "critical"]
    if not critical or not any(o["rule"] in critical for o in outcomes):
        issues.append("no critical rule was evaluated, so there is nothing to base a GO on")
    bounds = {}
    for rid in critical:
        n = sum(1 for o in outcomes if o["rule"] == rid and o["outcome"] == "PASS")
        bounds[rid] = {"passing_trials": n, "failure_rate_below_95pct": round(zero_failure_bound(n), 4)}
        if policy is not None and n < policy["critical_trials"]:
            issues.append(f"{rid}: {n} passing trial(s); the release policy needs {policy['critical_trials']}")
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
    return {"decision": decision, "outcomes": outcomes, "integrity_issues": issues,
            "also_missing": [f"{o['scenario']}: {o['rule']}" for o in incompletes] if fails else [],
            "not_evaluated": sorted({o["rule"] for o in outcomes if o["outcome"] == "NOT_EVALUATED"}),
            "critical_bounds": bounds}


def decide(rules: list[dict], trials: list[dict], integrity: list[str] | None = None,
           policy: dict | None = None) -> dict:
    """Evaluate every rule on every trial, then aggregate."""
    outcomes, issues = [], list(integrity or [])
    for ev in trials:
        issues += trial_issues(ev)
        outcomes += [{"scenario": ev["scenario"], **rule_outcome(rule, ev)} for rule in rules]
    return aggregate(outcomes, issues, rules, policy)
