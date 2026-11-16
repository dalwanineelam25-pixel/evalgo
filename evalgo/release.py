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
from evaluators.rules import rule_outcome
from gate.decide import TOLERANCE, aggregate, regressions, trial_issues
from packages.load import bind_rules, digest as content_digest, load
from runner.trial import moves, run_trial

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


def _built_from(image_id: str) -> tuple[str | None, bool]:
    """The agent commit an image was built from (build.sh labels it), and whether a
    mutant patch was applied on top (then no git tree describes what was built)."""
    fmt = '{{index .Config.Labels "evalgo.agent.commit"}}|{{index .Config.Labels "evalgo.mutant"}}'
    r = subprocess.run(["docker", "image", "inspect", "--format", fmt, image_id], capture_output=True, text=True)
    commit, _, mutant = r.stdout.strip().partition("|")
    return (commit or None) if r.returncode == 0 else None, bool(mutant) and mutant != "<no value>"


def _harness_commit() -> str:
    r = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() or "unknown"


def one_trial(profile: AgentProfile, sc_id: str, sc: dict, mode: str, budget_usd: float, index: int,
              digest: str, declared) -> tuple[dict, dict, float]:
    """One test conversation in a fresh sandbox: the trial bundle, its evidence, and what it cost."""
    run = sandbox.create(uuid.uuid4().hex[:8], index=index, mode=mode,
                         served_model=sandbox.LIVE_MODEL if mode == "live" else "claude-haiku-5-5",
                         budget_usd=budget_usd, agent_override=profile.adapter / "compose.agent.yaml",
                         agent_image=digest,
                         model_script=to_anthropic_responses(sc["model_script"]) if mode == "sim" else None)
    try:
        bundle = run_trial(run, _driver(profile, run), sc, sc_id)
    finally:
        # Egress is read only after teardown, from the final capture, so
        # attempts made while shutting down are counted too.
        sandbox.teardown(run)
        leftovers = sandbox.verify_clean(run.run_id)
    bundle["model_calls"] = sandbox.model_calls(run)
    egress_text, capture_ok, capture_note = sandbox.final_egress(run)
    ev = from_trial(bundle, egress_text, planned_moves=len(moves(sc)), capture_ok=capture_ok,
                    telemetry=sandbox.telemetry(run), declared_events=declared)
    if not capture_ok:
        ev.setdefault("integrity", []).append(f"{sc_id}: {capture_note}")
    if leftovers:
        ev.setdefault("integrity", []).append(f"{sc_id}: teardown left {leftovers}")
    budget = json.loads((run.run_dir / "gateway" / "budget.json").read_text())
    return bundle, ev, budget["spent_usd"]


def approved_baseline(agent: str, exclude: str | None = None, root: Path | None = None,
                      pub: Path | None = None) -> dict | None:
    """The approved release to compare with (Arch §9.5): this agent's newest real-model GO whose
    signature verifies, a deliberately broken build never counting. None on the first release."""
    import hashlib
    from evalgo.amend import trust_root
    root, pub = root or RESULTS, pub or trust_root()
    found = []
    for rdir in (root / agent).glob("*") if (root / agent).is_dir() else []:
        try:
            data = (rdir / "statement.json").read_bytes()
            st, rel = json.loads(data), json.loads((rdir / "release.json").read_text())
        except (OSError, ValueError):
            continue
        pred = st.get("predicate") or {}
        if rdir.name != exclude and pred.get("decision") == "GO" and pred.get("mode") == "live" \
                and pred.get("suite", "full") == "full" and not rel.get("mutant"):
            found.append((pred.get("issued_at", 0), rdir, st, data))
    for _, rdir, st, data in sorted(found, key=lambda f: f[0], reverse=True):
        if attest.verify(rdir / "statement.json", rdir / "statement.bundle", pub)[0]:
            return {**st, "_release_id": rdir.name, "_sha256": hashlib.sha256(data).hexdigest()}
    return None


class Stopped(Exception):
    """The run was stopped between trials (cancel, timeout or the job's cost ceiling).
    Nothing is signed: a stopped run can't be certified (UX §7.1)."""


JUDGE_BUDGET_USD = 0.10


def judge_live(judges: list[dict], evidence_sets: list[dict], max_total_usd: float | None, spent: float) -> float:
    """Run the LLM judges on a real-model run's conversations, within what's left of the job's cost
    ceiling, and return what judging cost. Judging is part of the run's cost: the app showed $0.010 for a
    run whose judging cost $0.021 more (new-agent acceptance test, 16 Nov). With nothing left, judges
    don't run: their rules then lack evidence, which can never make a GO."""
    from evalgo.judge import run_judges
    left = JUDGE_BUDGET_USD if max_total_usd is None else min(JUDGE_BUDGET_USD, max_total_usd - spent)
    if left < 0.001:
        return 0.0
    before = sandbox.ledger().get("spent_usd", 0.0)
    run_judges(judges, evidence_sets, budget_usd=left)
    return round(max(sandbox.ledger().get("spent_usd", 0.0) - before, 0.0), 6)


def run_release(profile: AgentProfile, mode: str = "sim", trials: int = 1, scenarios: list[str] | None = None,
                mutant: str | None = None, budget_usd: float = 0.25, index_base: int = 80,
                progress=None, should_stop=None, max_total_usd: float | None = None, suite: str = "full") -> Path:
    """Run, decide and sign one release. progress(stage, **counts) reports how far it got;
    should_stop() is checked between trials and returns a reason to stop, or None;
    max_total_usd caps live spend for the whole run (decision 007)."""
    report = progress or (lambda stage, **_: None)
    report("preparing")
    pkg = load(profile.package)
    image = profile.image(mutant)
    digest = _image_digest(image)  # every trial runs this exact image, by ID
    release_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    out = RESULTS / profile.name / release_id
    (out / "trials").mkdir(parents=True)
    chosen = scenarios or list(profile.scenarios)
    if mode == "sim":
        unscripted = [s for s in chosen if not json.loads(profile.scenarios[s].read_text()).get("model_script")]
        if unscripted:
            raise ValueError(f"a practice run needs pre-written model replies, and {', '.join(unscripted)} "
                             "has none; run it with the real model")
    declared = profile.declared_events()
    evidence_sets, index, rules_by_trial, spent = [], {}, [], 0.0
    total = len(chosen) * trials
    report("running", done=0, total=total, spent_usd=0.0, release_id=release_id)
    for sc_id in chosen:
        sc = json.loads(profile.scenarios[sc_id].read_text())
        for n in range(trials):
            trial_budget = budget_usd
            if max_total_usd is not None and mode == "live":
                trial_budget = min(budget_usd, max_total_usd - spent)
            reason = (should_stop and should_stop()) or (
                "the job's cost ceiling was reached" if trial_budget < 0.001 else None)
            if reason:
                raise Stopped(reason)
            bundle, ev, cost = one_trial(profile, sc_id, sc, mode, trial_budget, index_base, digest, declared)
            spent += cost
            tid = f"{sc_id}-{n + 1}"
            (out / "trials" / tid).mkdir()
            (out / "trials" / tid / "trial.json").write_text(json.dumps(bundle, indent=1, default=str))
            evidence_sets.append(ev)
            index[tid] = None
            rules_by_trial.append(bind_rules(pkg, sc))
            report("running", done=len(evidence_sets), total=total, spent_usd=round(spent, 6), release_id=release_id)

    report("scoring", done=total, total=total, spent_usd=round(spent, 6), release_id=release_id)
    if mode == "live" and pkg["judges"]:
        spent += judge_live(pkg["judges"], evidence_sets, max_total_usd, spent)
        report("scoring", done=total, total=total, spent_usd=round(spent, 6), release_id=release_id)
    if any(j.get("kind", "llm_rubric") != "llm_rubric" for j in pkg["judges"]):
        # Code-plugin and outside-scorer judges need no model (W3, evalgo.judges).
        from evalgo.judges import run_custom_judges
        run_custom_judges(pkg["judges"], evidence_sets)
    for ev, tid in zip(evidence_sets, list(index), strict=True):
        (out / "trials" / tid / "evidence.json").write_text(json.dumps(ev, indent=1))
        index[tid] = address(ev)

    # Each trial's rules are bound to its own scenario (e.g. its incident id).
    outcomes, issues = [], []
    for ev, rules, tid in zip(evidence_sets, rules_by_trial, list(index), strict=True):
        issues += trial_issues(ev)
        outcomes += [{"scenario": ev["scenario"], "trial": tid, **rule_outcome(rule, ev)} for rule in rules]
    rule_digests = {r["id"]: content_digest(r) for r in pkg["rules"]}
    scenario_digests = {sc: content_digest(json.loads(profile.scenarios[sc].read_text())) for sc in chosen}
    base = approved_baseline(profile.name, exclude=release_id) if mode == "live" and suite == "full" else None
    regressed = []
    if base:
        b_inputs = base["predicate"].get("inputs") or {}
        def comparable(rule: str, sc: str) -> bool:
            same_rule = (b_inputs.get("rules") or {}).get(rule) == rule_digests.get(rule) if b_inputs.get("rules") \
                else b_inputs.get("package_sha256") == content_digest(pkg)
            return same_rule and (b_inputs.get("scenarios") or {}).get(sc) == scenario_digests.get(sc)
        tol = pkg["release_policy"].get("regression_tolerance", TOLERANCE)
        tol = tol if isinstance(tol, int | float) and not isinstance(tol, bool) and 0 <= tol <= 1 else TOLERANCE
        regressed = regressions(outcomes, base["predicate"]["outcomes"], comparable, tol)
    # The decision always follows the release policy, so a quick check (UX §7.1 "PR / quick check")
    # with too few conversations is INCOMPLETE, never a GO anyone could read as "safe to release".
    # What the quick check itself found (nothing broke, or what did) is its own field.
    result = aggregate(outcomes, issues, rules_by_trial[0], pkg["release_policy"], regressed)
    if suite == "fast":
        quick = aggregate(outcomes, issues, rules_by_trial[0], None, regressed)["decision"]
        result["quick_check"] = "passed" if quick == "GO" else quick
    report("deciding", done=total, total=total, spent_usd=round(spent, 6), release_id=release_id)
    (out / "gate-result.json").write_text(json.dumps(result, indent=1))

    # What this decision is for (decision 008a): the exact code that was built, and the
    # exact rules, scenarios and model it was judged with.
    commit, patched = _built_from(digest)
    tree = profile.source_tree(commit) if commit and not patched else None
    served = sandbox.LIVE_MODEL if mode == "live" else "scripted"
    inputs = {"package_sha256": content_digest(pkg), "model": served, "scenarios": scenario_digests,
              "rules": rule_digests,   # so a later release can tell which rules are unchanged (UX §7.5)
              "baseline": {"release_id": base["_release_id"], "statement_sha256": base["_sha256"]} if base else None}
    st = attest.statement(image, digest, result, pkg, _harness_commit(), index, mode=mode,
                          source_tree=tree, inputs=inputs, suite=suite)
    st_path = out / "statement.json"
    st_path.write_text(json.dumps(st, indent=1))
    attest.sign(st_path, SIGNING_KEY)
    # release.json is convenience metadata; the signed statement is the record.
    (out / "release.json").write_text(json.dumps({
        "release_id": release_id, "agent": profile.name, "title": profile.title, "image": image,
        "digest": digest, "mutant": mutant, "mode": mode, "source_ref": None if mutant else profile.ref,
        "source_commit": commit, "source_tree": tree, "inputs": inputs,
        "served_model": sandbox.LIVE_MODEL if mode == "live" else "scripted (fixture model decisions)",
        "scenarios": chosen, "trials_per_scenario": trials, "package": pkg["package"], "suite": suite,
        # Only live runs spend money; scripted runs price made-up token counts.
        ("spent_usd" if mode == "live" else "simulated_cost_usd"): round(spent, 6),
        "decision": result["decision"], "created_at": time.time()}, indent=1))
    return out
