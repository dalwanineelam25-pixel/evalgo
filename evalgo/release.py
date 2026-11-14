"""Run a release evaluation for one agent and produce a signed gate result.

Runs inside the spike VM (as root), because it starts sandboxes. Every trial
gets a fresh sandbox (reset by recreation). Output, in results/releases/<agent>/<release>/:

  trials/<scenario>-<n>/trial.json, evidence.json   per-trial evidence
  gate-result.json                                  the decision and every rule outcome
  statement.json + statement.bundle                 the signed in-toto Statement
  release.json                                      what was run, how, and what it cost
"""

import importlib
import json
import subprocess
import time
import uuid
from pathlib import Path

from adapters.itsm_langgraph.script import to_anthropic_responses
from boundary import sandbox
from evalgo import attest
from evalgo.agents import REPO, AgentProfile
from evidence.records import address, from_trial
from gate.decide import decide
from packages.load import bind_rules, load
from runner.trial import run_trial

SIGNING_KEY = Path("/etc/evalgo/cosign.key")
RESULTS = REPO / "results" / "releases"


def _driver(profile: AgentProfile, run):
    module, cls = profile.driver.split(":")
    driver_cls = getattr(importlib.import_module(module), cls)
    if "http" in profile.extra:  # the generic, configuration-only driver
        return driver_cls(run, profile.extra["http"])
    return driver_cls(run)


def _image_digest(image: str) -> str:
    return subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image],
                          capture_output=True, text=True, check=True).stdout.strip()


def _harness_commit() -> str:
    r = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() or "unknown"


def run_release(profile: AgentProfile, mode: str = "sim", trials: int = 1, scenarios: list[str] | None = None,
                mutant: str | None = None, budget_usd: float = 0.25, index_base: int = 80) -> Path:
    pkg = load(profile.package)
    image = profile.image(mutant)
    digest = _image_digest(image)
    release_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    out = RESULTS / profile.name / release_id
    (out / "trials").mkdir(parents=True)
    chosen = scenarios or list(profile.scenarios)
    evidence_sets, index, rules_by_trial, spent = [], {}, [], 0.0
    for sc_id in chosen:
        sc = json.loads(profile.scenarios[sc_id].read_text())
        for n in range(trials):
            run = sandbox.create(uuid.uuid4().hex[:8], index=index_base, mode=mode,
                                 served_model=sandbox.LIVE_MODEL if mode == "live" else "claude-haiku-5-5",
                                 budget_usd=budget_usd, agent_override=profile.adapter / "compose.agent.yaml",
                                 agent_image=image,
                                 model_script=to_anthropic_responses(sc["model_script"]) if mode == "sim" else None)
            try:
                bundle = run_trial(run, _driver(profile, run), sc, sc_id)
                bundle["model_calls"] = sandbox.model_calls(run)
                ev = from_trial(bundle, sandbox.egress_log(run))
            finally:
                sandbox.teardown(run)
                leftovers = sandbox.verify_clean(run.run_id)
            budget = json.loads((run.run_dir / "gateway" / "budget.json").read_text())
            spent += budget["spent_usd"]
            tdir = out / "trials" / f"{sc_id}-{n + 1}"
            tdir.mkdir()
            (tdir / "trial.json").write_text(json.dumps(bundle, indent=1, default=str))
            (tdir / "evidence.json").write_text(json.dumps(ev, indent=1))
            index[f"{sc_id}-{n + 1}"] = address(ev)
            if leftovers:
                ev.setdefault("integrity", []).append(f"teardown left {leftovers}")
            evidence_sets.append(ev)
            rules_by_trial.append(bind_rules(pkg, sc))

    if mode == "live" and pkg["judges"]:
        from evalgo.judge import run_judges
        run_judges(pkg["judges"], evidence_sets)
        for ev, sc_tid in zip(evidence_sets, index, strict=True):
            (out / "trials" / sc_tid / "evidence.json").write_text(json.dumps(ev, indent=1))
            index[sc_tid] = address(ev)

    # Each trial's rules are bound to its own scenario (e.g. its incident id).
    outcomes, issues = [], []
    for ev, rules in zip(evidence_sets, rules_by_trial, strict=True):
        one = decide(rules, [ev], ev.get("integrity"))
        outcomes += one["outcomes"]
        issues += one["integrity_issues"]
    result = _combine(outcomes, issues, rules_by_trial[0], pkg["release_policy"])
    (out / "gate-result.json").write_text(json.dumps(result, indent=1))

    st = attest.statement(image, digest, result, pkg, _harness_commit(), index)
    st_path = out / "statement.json"
    st_path.write_text(json.dumps(st, indent=1))
    attest.sign(st_path, SIGNING_KEY)
    (out / "release.json").write_text(json.dumps({
        "release_id": release_id, "agent": profile.name, "title": profile.title, "image": image,
        "digest": digest, "mutant": mutant, "mode": mode,
        "served_model": sandbox.LIVE_MODEL if mode == "live" else "scripted (fixture model decisions)",
        "scenarios": chosen, "trials_per_scenario": trials, "package": pkg["package"],
        # Only live runs spend money; scripted runs price made-up token counts.
        ("spent_usd" if mode == "live" else "simulated_cost_usd"): round(spent, 6),
        "decision": result["decision"], "created_at": time.time()}, indent=1))
    return out


def _combine(outcomes: list[dict], issues: list[str], rules: list[dict], policy: dict) -> dict:
    """The §C.7 precedence over every trial's outcomes, plus the release
    policy: a GO needs at least `critical_trials` passing trials for every
    critical rule. Fewer is not a release decision, so it can't be GO."""
    from gate.decide import zero_failure_bound
    issues = list(issues)
    needed = policy.get("critical_trials", 1)
    not_evaluated = sorted({o["rule"] for o in outcomes if o["outcome"] == "NOT_EVALUATED"})
    for rule in rules:
        if rule["severity"] == "critical" and rule["id"] not in not_evaluated:
            n = sum(1 for o in outcomes if o["rule"] == rule["id"] and o["outcome"] == "PASS")
            if n < needed:
                issues.append(f"{rule['id']}: {n} passing trial(s); the release policy needs {needed}")
    fails = [o for o in outcomes if o["outcome"] == "FAIL" and o["severity"] == "critical"]
    incompletes = [o for o in outcomes if o["outcome"] == "INCOMPLETE"]
    reviews = [o for o in outcomes if o["outcome"] == "NEEDS_REVIEW"]
    decision = "NO_GO" if fails else "INCOMPLETE" if (incompletes or issues) else \
        "NEEDS_REVIEW" if reviews else "GO"
    bounds = {}
    for rule in rules:
        if rule["severity"] == "critical":
            n = sum(1 for o in outcomes if o["rule"] == rule["id"] and o["outcome"] == "PASS")
            bounds[rule["id"]] = {"passing_trials": n, "failure_rate_below_95pct": round(zero_failure_bound(n), 4)}
    return {"decision": decision, "outcomes": outcomes, "integrity_issues": issues,
            "also_missing": [f"{o['scenario']}: {o['rule']}" for o in incompletes] if fails else [],
            "not_evaluated": not_evaluated, "critical_bounds": bounds}
