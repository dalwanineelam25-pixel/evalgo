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
from gate.decide import aggregate, trial_issues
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


class Stopped(Exception):
    """The run was stopped between trials (cancel, timeout or the job's cost ceiling).
    Nothing is signed: a stopped run can't be certified (UX §7.1)."""


def run_release(profile: AgentProfile, mode: str = "sim", trials: int = 1, scenarios: list[str] | None = None,
                mutant: str | None = None, budget_usd: float = 0.25, index_base: int = 80,
                progress=None, should_stop=None, max_total_usd: float | None = None) -> Path:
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
            run = sandbox.create(uuid.uuid4().hex[:8], index=index_base, mode=mode,
                                 served_model=sandbox.LIVE_MODEL if mode == "live" else "claude-haiku-5-5",
                                 budget_usd=trial_budget, agent_override=profile.adapter / "compose.agent.yaml",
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
            spent += budget["spent_usd"]
            tid = f"{sc_id}-{n + 1}"
            (out / "trials" / tid).mkdir()
            (out / "trials" / tid / "trial.json").write_text(json.dumps(bundle, indent=1, default=str))
            evidence_sets.append(ev)
            index[tid] = None
            rules_by_trial.append(bind_rules(pkg, sc))
            report("running", done=len(evidence_sets), total=total, spent_usd=round(spent, 6), release_id=release_id)

    report("scoring", done=total, total=total, spent_usd=round(spent, 6), release_id=release_id)
    if mode == "live" and pkg["judges"]:
        from evalgo.judge import run_judges
        run_judges(pkg["judges"], evidence_sets)
    for ev, tid in zip(evidence_sets, list(index), strict=True):
        (out / "trials" / tid / "evidence.json").write_text(json.dumps(ev, indent=1))
        index[tid] = address(ev)

    # Each trial's rules are bound to its own scenario (e.g. its incident id).
    outcomes, issues = [], []
    for ev, rules, tid in zip(evidence_sets, rules_by_trial, list(index), strict=True):
        issues += trial_issues(ev)
        outcomes += [{"scenario": ev["scenario"], "trial": tid, **rule_outcome(rule, ev)} for rule in rules]
    result = aggregate(outcomes, issues, rules_by_trial[0], pkg["release_policy"])
    report("deciding", done=total, total=total, spent_usd=round(spent, 6), release_id=release_id)
    (out / "gate-result.json").write_text(json.dumps(result, indent=1))

    # What this decision is for (decision 008a): the exact code that was built, and the
    # exact rules, scenarios and model it was judged with.
    commit, patched = _built_from(digest)
    tree = profile.source_tree(commit) if commit and not patched else None
    served = sandbox.LIVE_MODEL if mode == "live" else "scripted"
    inputs = {"package_sha256": content_digest(pkg), "model": served,
              "scenarios": {sc: content_digest(json.loads(profile.scenarios[sc].read_text())) for sc in chosen}}
    st = attest.statement(image, digest, result, pkg, _harness_commit(), index, mode=mode,
                          source_tree=tree, inputs=inputs)
    st_path = out / "statement.json"
    st_path.write_text(json.dumps(st, indent=1))
    attest.sign(st_path, SIGNING_KEY)
    # release.json is convenience metadata; the signed statement is the record.
    (out / "release.json").write_text(json.dumps({
        "release_id": release_id, "agent": profile.name, "title": profile.title, "image": image,
        "digest": digest, "mutant": mutant, "mode": mode, "source_ref": None if mutant else profile.ref,
        "source_commit": commit, "source_tree": tree, "inputs": inputs,
        "served_model": sandbox.LIVE_MODEL if mode == "live" else "scripted (fixture model decisions)",
        "scenarios": chosen, "trials_per_scenario": trials, "package": pkg["package"],
        # Only live runs spend money; scripted runs price made-up token counts.
        ("spent_usd" if mode == "live" else "simulated_cost_usd"): round(spent, 6),
        "decision": result["decision"], "created_at": time.time()}, indent=1))
    return out
