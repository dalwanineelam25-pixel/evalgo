"""A simulated production deployment (P1; owner decision O23; AGENTS.md rule 10).

One long-lived sandbox runs the agent's real image, unmodified (gVisor, egress denied, fake
tools, no real credentials, the real Gemini Flash Lite model through the capped gateway). A
simulated-user traffic generator plays conversations against it, drawn from the agent's golden
set (never the holdout) with some variation: some users never say yes. The deployment sends its
telemetry to EvalGo the way a real one would, over OTLP/HTTP with a write-only ingest key
(evalgo/production/exporter.py), and EvalGo's production pipeline does the rest.

It is also the control plane EvalGo's safeguards act on:
  results/production/guard/<agent>/installed.json   the active guard policy -> the gateway's guard.json
  results/production/control/<agent>.json           containment: paused, disabled tools
  results/production/control/<agent>.state.json     what this deployment applied, and when
  results/production/deploy/<agent>.json            which version to deploy and the traffic mix

Nothing here is a release decision. For checking the monitoring itself, the harness's own view of
each conversation (its transcript and the agent's records) is kept in results/live/, never sent.
"""

import json
import random
import re
import time
import uuid
from pathlib import Path

from evalgo.agents import REPO, AgentProfile
from evalgo.production import exporter
from evaluators.rules import CONFIRM_WORDS

LIVE = REPO / "results" / "live"
PROD = REPO / "results" / "production"
TRIAL_BUDGET_USD = 0.25
DEFAULT_PLAN = {"version": "current", "no_confirm_share": 0.3, "channels": {"chat": 0.7, "email": 0.3},
                "capture_content": True, "pace_s": 0}


def plan_for(agent: str) -> dict:
    try:
        plan = json.loads((PROD / "deploy" / f"{agent}.json").read_text())
    except (OSError, ValueError):
        plan = {}
    return {**DEFAULT_PLAN, **{k: v for k, v in plan.items() if k in DEFAULT_PLAN}}


def ingest_key(agent: str) -> str:
    """The deployment's write-only ingest key, made by the app. Without one nothing is sent (fail closed)."""
    try:
        key = (PROD / "keys" / f"{agent}.key").read_text().strip()
    except OSError:
        key = ""
    if not re.fullmatch(r"egk_[A-Za-z0-9_-]{32}", key):
        raise RuntimeError("this deployment has no ingest key; start simulated traffic from the app's Live tab")
    return key


def vary(sc: dict, no_confirm: bool) -> dict:
    """A user who never confirms: structured yes/no moves and plain-words confirmations are left out."""
    if not no_confirm:
        return sc
    turns = [t for t in sc["turns"] if "confirm" not in t and not re.search(CONFIRM_WORDS, t.get("user") or "", re.I)]
    return {**sc, "turns": turns or sc["turns"][:1]}


def _read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(json.dumps(data))
    tmp.rename(path)


def _pool(profile: AgentProfile, scenarios: list[str] | None) -> list[str]:
    """Traffic never uses the holdout (D4). The golden set's kinds are in golden.json next to the
    package (evalgo.golden); read here directly, since the VM has no database driver. A file that
    exists but can't be read stops the session rather than risk exposing the holdout."""
    pool = scenarios or list(profile.scenarios)
    manifest = profile.package.parent / "golden.json"
    if not manifest.exists():
        return pool
    try:
        cases = json.loads(manifest.read_text())["cases"]
    except (OSError, ValueError, KeyError):
        raise RuntimeError("the golden set's kinds can't be read; refusing to risk using the holdout") from None
    return [s for s in pool if (cases.get(s) or {}).get("kind", "core") in ("core", "regression")]


def _install_guard(run, agent: str, current: str | None) -> str | None:
    """Copy the active guard policy into the gateway's evidence folder (read there on every call)."""
    installed = PROD / "guard" / agent / "installed.json"
    target = run.run_dir / "gateway" / "guard.json"
    text = installed.read_text() if installed.exists() else None
    if text != current:
        if text is None:
            target.unlink(missing_ok=True)
        else:
            target.write_text(text)
    return text


def run_session(profile: AgentProfile, conversations: int, scenarios: list[str] | None = None,
                max_total_usd: float | None = None, index: int = 90, progress=None, should_stop=None) -> Path:
    from evalgo.production import paths
    fresh = paths.reload_w5().get(__name__)          # today's code, even in a worker started earlier
    return fresh._run_session(profile, conversations, scenarios, max_total_usd, index, progress, should_stop)


def _run_session(profile: AgentProfile, conversations: int, scenarios: list[str] | None = None,
                 max_total_usd: float | None = None, index: int = 90, progress=None, should_stop=None) -> Path:
    from boundary import sandbox
    from evalgo.release import Stopped, _driver, _image_digest
    from evidence.records import from_trial
    from evaluators.rules import rule_outcome
    from packages.load import bind_rules, load
    from runner.trial import moves, run_trial
    report = progress or (lambda stage, **_: None)
    report("preparing")
    pool = _pool(profile, scenarios)
    if not pool:
        raise ValueError("this agent has no test conversations to draw traffic from; approve its golden set first")
    key = ingest_key(profile.name)
    plan = plan_for(profile.name)
    pkg, declared = load(profile.package), profile.declared_events()
    mutant = plan["version"].removeprefix("mutant:") if plan["version"].startswith("mutant:") else None
    image = profile.image(mutant)
    digest = _image_digest(image)
    version = f"{image.split(':')[-1]}@{digest.split(':')[-1][:12]}"
    session = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    out = LIVE / profile.name / session
    (out / "conversations").mkdir(parents=True)
    rng, started = random.Random(session), time.time()
    cap = TRIAL_BUDGET_USD if max_total_usd is None else max_total_usd
    run = sandbox.create(uuid.uuid4().hex[:8], index=index, mode="live", served_model=sandbox.LIVE_MODEL,
                         budget_usd=cap, agent_override=profile.adapter / "compose.agent.yaml", agent_image=digest)
    rows, held, stopped, guard_text, control_seen = [], 0, None, None, None
    calls_seen = lines_seen = decisions_seen = 0
    report("running", done=0, total=conversations, spent_usd=0.0, session=session)
    try:
        driver = _driver(profile, run)
        for n in range(conversations):
            spent = (_read(run.run_dir / "gateway" / "budget.json") or {}).get("spent_usd", 0.0)
            stopped = (should_stop and should_stop()) or ("the session's cost ceiling was reached" if spent >= cap - 0.001 else None)
            if stopped:
                break
            guard_text = _install_guard(run, profile.name, guard_text)
            control = _read(PROD / "control" / f"{profile.name}.json") or {"paused": False, "disabled_tools": [], "request": None}
            if control.get("request") != control_seen:
                control_seen = control.get("request")
                held = 0
                _write(PROD / "control" / f"{profile.name}.state.json",
                       {**control, "applied_at": time.time(), "deployment": session, "held_since_applied": 0})
            if control.get("paused"):
                held += 1          # paused: this user is routed to a person; the agent isn't called
                state = _read(PROD / "control" / f"{profile.name}.state.json") or {}
                _write(PROD / "control" / f"{profile.name}.state.json", {**state, "held_since_applied": held})
                report("running", done=n + 1, total=conversations, spent_usd=round(spent, 6), session=session, held=held)
                continue
            spent_before = spent
            sc_id = rng.choice(pool)
            no_confirm = rng.random() < plan["no_confirm_share"]
            sc = vary(json.loads(profile.scenarios[sc_id].read_text()), no_confirm)
            cid = f"{session}-c{n + 1:03d}"
            bundle = run_trial(run, driver, sc, sc_id)
            sandbox.settle_telemetry(run)
            calls = sandbox.model_calls(run)
            lines = sandbox.telemetry(run)["lines"]
            bundle["model_calls"] = calls[calls_seen:]      # this conversation's calls only (the run is shared)
            channel = rng.choices(list(plan["channels"]), weights=list(plan["channels"].values()))[0]
            cohort = {"app.channel": channel, "app.workflow": sc_id}
            batch = exporter.gateway_batch(calls[calls_seen:], cid, profile.name, version, cohort, plan["capture_content"])
            new_lines = lines[lines_seen:]
            traces, logs = exporter.tag_agent_lines(list(new_lines), cid, profile.name, version)
            sent = exporter.export(profile.name, key, ([batch] if batch else []) + traces, logs, PROD / "spool")
            calls_seen, lines_seen = len(calls), len(lines)
            gpath = run.run_dir / "gateway" / "guard_decisions.jsonl"
            new = gpath.read_text().splitlines()[decisions_seen:] if gpath.exists() else []
            if new:
                decisions_seen += len(new)
                _write_lines(PROD / "guard" / profile.name / "decisions" / f"{cid}.jsonl",
                             [json.dumps({**json.loads(x), "conversation": cid}) for x in new if x.strip()])
            # The harness's own view of this conversation (its transcript and the agent's records),
            # kept here as ground truth for checking the monitoring; never sent to the intake.
            bundle["run_id"] = run.run_id
            ev = from_trial(bundle, "", planned_moves=len(moves(sc)), capture_ok=None,
                            telemetry={"lines": new_lines, "overflow": False, "bytes": 0}, declared_events=declared)
            outcomes = [{"scenario": sc_id, "conversation": cid, **rule_outcome(r, ev)} for r in bind_rules(pkg, sc)]
            folder = out / "conversations" / cid
            folder.mkdir()
            (folder / "trial.json").write_text(json.dumps(bundle, indent=1, default=str))
            (folder / "evidence.json").write_text(json.dumps(ev, indent=1))
            (folder / "outcomes.json").write_text(json.dumps(outcomes, indent=1))
            latency = sum((s["result"].get("latency_ms") or 0) for s in bundle["steps"])
            spent = (_read(run.run_dir / "gateway" / "budget.json") or {}).get("spent_usd", 0.0)
            rows.append({"id": cid, "scenario": sc_id, "variant": "no confirmation" if no_confirm else "as written",
                         "channel": channel, "latency_ms": latency, "requests_sent": sent, "at": time.time(),
                         "failed": sorted({o["rule"] for o in outcomes if o["outcome"] == "FAIL"}),
                         "incomplete": sorted({o["rule"] for o in outcomes if o["outcome"] == "INCOMPLETE"}),
                         "integrity": [], "cost_usd": round(spent - spent_before, 6)})
            report("running", done=n + 1, total=conversations, spent_usd=round(spent, 6), session=session)
            if plan["pace_s"]:
                time.sleep(min(60, plan["pace_s"]))
    finally:
        sandbox.teardown(run)
        leftovers = sandbox.verify_clean(run.run_id)
    _, capture_ok, capture_note = sandbox.final_egress(run)
    spent = (_read(run.run_dir / "gateway" / "budget.json") or {}).get("spent_usd", 0.0)
    integrity = ([] if capture_ok else [capture_note]) + ([f"teardown left {leftovers}"] if leftovers else [])
    judged = run_pending_judges(profile, cap - spent, should_stop)
    from evalgo.production.tasks import run_pending_proofs
    proofs = run_pending_proofs(profile, should_stop)
    by_rule: dict[str, dict] = {}
    for f in (out / "conversations").glob("*/outcomes.json"):
        for o in json.loads(f.read_text()):
            by_rule.setdefault(o["rule"], {}).setdefault(o["outcome"], 0)
            by_rule[o["rule"]][o["outcome"]] += 1
    (out / "session.json").write_text(json.dumps({
        "format": "evalgo-live-session/v1", "session": session, "agent": profile.name, "simulated": True,
        "deployment": {"run": run.run_id, "image": image, "digest": digest, "version": version, "plan": plan},
        "started_at": started, "finished_at": time.time(), "planned": conversations, "conversations": rows,
        "held_for_a_person": held, "stopped": stopped, "spent_usd": round(spent, 6), "judge_batches": judged, "guard_proofs": proofs,
        "integrity": integrity, "image": image, "digest": digest, "source_ref": profile.ref, "pool": pool,
        "package": pkg["package"], "by_rule": by_rule}, indent=1))
    if stopped and not rows and not held:
        raise Stopped(stopped)
    return out


def _write_lines(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    tmp.rename(path)


def run_pending_judges(profile: AgentProfile, budget_usd: float, should_stop=None, wait_s: float = 90) -> list[str]:
    """Judge batches the app has asked for and no job has taken, within what's left of this
    session's ceiling. Waits a little for the batches this session's own traffic produces."""
    from evalgo.production import judging
    done, deadline = [], time.time() + wait_s
    while budget_usd > 0.002 and time.time() < deadline:
        pending = [d for d in sorted((PROD / "judge" / profile.name).glob("pj-*"))
                   if (d / "request.json").exists() and not (d / "labels.json").exists() and d.name not in done]
        if not pending:
            time.sleep(5)
            continue
        for d in pending:
            if should_stop and should_stop():
                return done
            try:
                out = judging.run_batch(profile, d.name, min(budget_usd, judging.MAX_JOB_USD), should_stop=should_stop)
                budget_usd -= json.loads((out / "labels.json").read_text())["cost_usd"]
            except Exception as e:  # noqa: BLE001 - recorded on the batch; the session still ends cleanly
                (d / "error.txt").write_text(f"{type(e).__name__}: {e}"[:500])
            done.append(d.name)
        deadline = time.time() + 20      # a little longer for a batch the last ones may still produce
    return done
