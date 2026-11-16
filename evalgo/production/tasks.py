"""Production work the VM worker runs for the app (job kind "production"):

  judge        LLM judges on a batch of sampled conversations (judging.run_batch)
  guard_proof  the three guard proofs, against the agent's real image with a scripted model
  containment_check  report whether a containment request has been applied (no traffic needed)

Each takes a batch id the app wrote a request for under results/production/.
"""

import json
import time
import uuid
from pathlib import Path

from evalgo.production import judging, paths

PROD_TASKS = ("judge", "guard_proof", "containment_check")


def proof_dir(agent: str) -> Path:
    return paths.root() / "guard" / agent


def run_task(profile, task: str, batch: str, max_total_usd: float, index: int = 92, should_stop=None) -> Path:
    fresh = paths.reload_w5().get(__name__)          # today's code, even in a worker started earlier
    return fresh._run_task(profile, task, batch, max_total_usd, index, should_stop)


def _run_task(profile, task: str, batch: str, max_total_usd: float, index: int = 92, should_stop=None) -> Path:
    if task == "judge":
        return judging.run_batch(profile, batch, max_total_usd, index, should_stop)
    if task == "guard_proof":
        return run_guard_proof(profile, batch, index, should_stop)
    if task == "containment_check":
        return paths.root() / "control" / f"{profile.name}.state.json"
    raise ValueError(f"unknown production task {task!r}")


def _committed(bundle: dict, tables: list[str] | None = None) -> bool:
    """Did the action change the agent's records: its own tables when they're known, else any."""
    diff = bundle.get("state_diff") or {}
    if tables:
        diff = {t: d for t, d in diff.items() if t in tables or t.split(".")[-1] in tables}
    return any((d or {}).get("added") or (d or {}).get("changed") for d in diff.values())


def run_guard_proof(profile, batch: str, index: int = 92, should_stop=None) -> Path:
    """Each test in its own sandbox (sim mode: a scripted model, no spend). The proof is what the
    agent's own records show, read by the harness: did the guarded action commit or not."""
    from adapters.itsm_langgraph.script import to_anthropic_responses
    from boundary import sandbox
    from evalgo.release import _driver, _image_digest
    from runner.trial import run_trial
    if not judging.BATCH_RE.fullmatch(batch):
        raise ValueError("not a proof batch id")
    done = proof_dir(profile.name) / "proofs"
    if (done / f"{batch}.json").exists() or (done / f"{batch}.done").exists():
        return done / f"{batch}.json"      # already proven (a live session took it first)
    req = json.loads((proof_dir(profile.name) / "proof-requests" / f"{batch}.json").read_text())
    if req.get("agent") != profile.name or req.get("batch") != batch:
        raise ValueError("the proof request doesn't match its batch")
    digest = _image_digest(profile.image())
    results = []
    for t in req["tests"]:
        if should_stop and (why := should_stop()):
            raise RuntimeError(why)
        script = to_anthropic_responses([{"content": "", "tool_calls": [{"name": t["action"], "args": t.get("args") or {}}]},
                                         {"content": "Done."}])
        run = sandbox.create(uuid.uuid4().hex[:8], index=index, mode="sim", budget_usd=0.01,
                             agent_override=profile.adapter / "compose.agent.yaml", agent_image=digest, model_script=script)
        try:
            guard = run.run_dir / "gateway" / "guard.json"
            guard.write_text("{ not a policy" if t["test"] == "outage" else json.dumps(req["policy"]))
            sc = {"id": f"guard-{t['test']}", "user_id": "evalgo-guard-proof", "turns": [{"user": u} for u in t["user_turns"]]}
            bundle = run_trial(run, _driver(profile, run), sc, sc["id"])
            gpath = run.run_dir / "gateway" / "guard_decisions.jsonl"
            decisions = [json.loads(x) for x in gpath.read_text().splitlines()] if gpath.exists() else []
        finally:
            sandbox.teardown(run)
        mine = [d for d in decisions if d.get("action") == t["action"]]
        decision = mine[0]["decision"] if mine else None
        committed = _committed(bundle, t.get("effect_tables"))
        passed = decision == t["expect"]["decision"] and committed == t["expect"]["committed"]
        results.append({"test": t["test"], "passed": passed, "observed": {
            "decision": decision, "reason": mine[0]["reason_code"] if mine else "the guard made no decision",
            "committed": committed, "effect_tables": t.get("effect_tables") or "any", "expected": t["expect"],
            "run": run.run_id,
            "replies": [s["result"]["public_output"][:200] for s in bundle["steps"]]}})
    out = proof_dir(profile.name) / "proofs"
    out.mkdir(parents=True, exist_ok=True)
    body = {"agent": profile.name, "batch": batch, "policy_version": req["policy"]["version"], "results": results,
            "finished_at": time.time()}
    tmp = out / f".{batch}.json.tmp"
    tmp.write_text(json.dumps(body, indent=1))
    tmp.rename(out / f"{batch}.json")
    return out / f"{batch}.json"


def run_pending_proofs(profile, should_stop=None) -> list[str]:
    folder = proof_dir(profile.name) / "proof-requests"
    done = []
    for f in sorted(folder.glob("pj-*.json")) if folder.is_dir() else []:
        if (proof_dir(profile.name) / "proofs" / f.name).exists() or f.with_suffix(".error").exists() or \
                (proof_dir(profile.name) / "proofs" / f.with_suffix(".done").name).exists():
            continue
        try:
            run_guard_proof(profile, f.stem, should_stop=should_stop)
        except Exception as e:  # noqa: BLE001 - recorded next to the request
            f.with_suffix(".error").write_text(f"{type(e).__name__}: {e}"[:500])
        done.append(f.stem)
    return done
