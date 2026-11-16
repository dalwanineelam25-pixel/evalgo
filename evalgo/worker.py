"""The harness worker (decision 007): runs the app's requests, one at a time, in the VM.

It pulls work from the shared results/jobs/ folder the way self-hosted CI runners
pull theirs: nothing outside the VM can push a command in. Every request is
checked here as untrusted input, against this VM's own agent registry, the job
limits, and the spend ledger the app can't change. The run is the same
run_release the CLI uses; progress goes back next to the request, and the signed
result lands in results/releases/ as always. A stopped or failed run is never
signed: what it produced is kept under the job folder for debugging.

    evalgo worker            (systemd service evalgo-worker, installed by setup-vm.sh)
"""

import json
import shutil
import time
import traceback
from pathlib import Path

from evalgo import jobs

TIMEOUT_S = 45 * 60             # the least time any job gets
PER_TRIAL_S = 3 * 60            # a real-model conversation takes about a minute; allow three
MAX_TIMEOUT_S = 6 * 60 * 60


def time_limit(req: dict) -> float:
    """A stuck job is stopped; a big one gets time in proportion to its size."""
    trials = req.get("trials", 1) * max(len(req.get("scenarios") or []), 1)
    return min(MAX_TIMEOUT_S, max(TIMEOUT_S, PER_TRIAL_S * trials))
INDEX = 90                      # this worker's sandbox subnets; the CLI defaults to 80
MIN_TRIAL_USD = 0.002           # a live job that can't cover one trial is refused before it starts
TRIAL_BUDGET_USD = 0.25         # the gateway's cap per trial, as for the CLI


def registry() -> dict[str, list[str]]:
    from evalgo.agents import refresh
    return {name: list(p.scenarios) for name, p in refresh().items()}   # connected agents appear while it runs


def snapshot_ledger(root: Path | None = None) -> dict:
    """The app's read-only view of what's left of the live budget."""
    root = root or jobs.JOBS
    from boundary import sandbox
    book = sandbox.ledger()
    snap = {"cap_usd": book.get("cap_usd", sandbox.TOTAL_CAP_USD), "spent_usd": book.get("spent_usd", 0.0),
            "model": sandbox.LIVE_MODEL, "updated_at": time.time()}
    snap["left_usd"] = round(max(0.0, snap["cap_usd"] - snap["spent_usd"]), 6)
    root.mkdir(parents=True, exist_ok=True)
    jobs._write_atomic(root / "ledger.json", json.dumps(snap, indent=1))
    return snap


def run_job(folder: Path, root: Path | None = None) -> str:
    """Check and run one claimed request. Returns the final state."""
    root = root or jobs.JOBS
    try:
        req = jobs.check(json.loads((folder / "request.json").read_text()), registry())
        if req["id"] != folder.name:
            raise jobs.Refused("the request's ID doesn't match its file")
    except (jobs.Refused, ValueError) as e:
        return _finish(folder, "refused", error=str(e))
    if jobs.cancel_requested(folder):
        return _finish(folder, "canceled")
    started = time.time()
    jobs.write_status(folder, state="preparing", stage="preparing", started_at=started)
    jobs.event(folder, "preparing")

    if req["kind"] == "connect":
        try:
            from evalgo.connect import Invalid, run as connect

            def stage(name, **counts):
                jobs.write_status(folder, state=name, stage=name, started_at=started, **counts)
                jobs.event(folder, name, **counts)
            report = connect(req["connect"], progress=stage)
            return _finish(folder, "completed", conformance=report["conformance"])
        except Invalid as e:
            return _finish(folder, "failed", error=str(e))
        except Exception as e:  # noqa: BLE001 - any failure is reported, never hidden
            return _finish(folder, "failed", error=f"{type(e).__name__}: {e}"[:500])

    if req["kind"] == "discover":
        # One real-model call through a capped gateway (about a cent); drafts the brief, rules and scenarios.
        try:
            from evalgo.discover import discover
            if snapshot_ledger(root)["left_usd"] < 0.02:
                return _finish(folder, "refused", error="not enough real-model budget left to draft the rules")
            discover(req["agent"])
            return _finish(folder, "completed")
        except Exception as e:  # noqa: BLE001 - any failure is reported, never hidden
            return _finish(folder, "failed", error=f"{type(e).__name__}: {e}"[:500])

    if req["kind"] in ("release", "live") and (unsafe := _unsafe(req["agent"])):
        return _finish(folder, "refused", error=unsafe)

    if req["kind"] == "live":
        from evalgo.agents import AGENTS
        from evalgo.live import run_session
        left = snapshot_ledger(root)["left_usd"]
        cap = min(req["max_cost_usd"], left)
        if cap < MIN_TRIAL_USD:
            return _finish(folder, "refused", error=f"only ${left:.3f} of the real-model budget is left")
        limit = time_limit(req)

        def live_stage(stage, **counts):
            jobs.write_status(folder, state=stage, stage=stage, started_at=started, **counts)
            jobs.event(folder, stage, **counts)

        def live_stop():
            if jobs.cancel_requested(folder):
                return "canceled"
            return "timed_out" if time.time() - started > limit else None
        try:
            out = run_session(AGENTS[req["agent"]], req["trials"], req.get("scenarios"), max_total_usd=cap,
                              index=INDEX, progress=live_stage, should_stop=live_stop)
            return _finish(folder, "completed", session=out.name)
        except Exception as e:  # noqa: BLE001 - any failure is reported, never hidden
            return _finish(folder, "failed", error=f"{type(e).__name__}: {e}"[:500])

    if req["kind"] == "decide":
        # People's decisions on a finished run: re-decided from its signed outcomes and signed
        # anew (evalgo.amend). Nothing runs and nothing is spent.
        from evalgo import amend as amend_mod
        from evalgo.agents import AGENTS
        from evalgo.amend import Refused, amend
        from evalgo.release import RESULTS, SIGNING_KEY
        from packages.load import load
        original = RESULTS / req["agent"] / req["release_id"]
        if not (original / "statement.json").is_file():
            return _finish(folder, "refused", error="there's no such release for this agent")
        try:
            out = amend(original, req["decisions"], load(AGENTS[req["agent"]].package), SIGNING_KEY,
                        amend_mod.trust_root(), RESULTS)
            return _finish(folder, "completed", release_id=out.name)
        except Refused as e:
            return _finish(folder, "refused", error=str(e))
        except Exception as e:  # noqa: BLE001 - any failure is reported, never hidden
            return _finish(folder, "failed", error=f"{type(e).__name__}: {e}"[:500])

    def stage(name, **counts):
        jobs.write_status(folder, state=name, stage=name, started_at=started, **counts)
        jobs.event(folder, name, **counts)

    def stop() -> str | None:
        if jobs.cancel_requested(folder):
            return "canceled"
        return "timed_out" if time.time() - started > TIMEOUT_S else None

    if req["kind"] in ("promote", "deploy"):
        # The deploy gate, local stand-in (evalgo.deploy_gate).
        from evalgo import amend as amend_mod
        from evalgo import deploy_gate
        from evalgo.release import RESULTS, SIGNING_KEY
        try:
            if req["kind"] == "promote":
                out = deploy_gate.promote(RESULTS / req["agent"] / req["release_id"], SIGNING_KEY, amend_mod.trust_root())
            else:
                out = deploy_gate.deploy(req["image"], amend_mod.trust_root(), agent=req["agent"])
                if not out["allowed"]:
                    return _finish(folder, "refused", error=out["reason"])
            return _finish(folder, "completed", **{k: v for k, v in out.items() if k in ("image", "release_id")})
        except deploy_gate.Refused as e:
            return _finish(folder, "refused", error=str(e))
        except Exception as e:  # noqa: BLE001 - any failure is reported, never hidden
            return _finish(folder, "failed", error=f"{type(e).__name__}: {e}"[:500])

    if req["kind"] == "attest_pack":
        # Sign an audit pack's list of file hashes (evalgo.audit_pack), after re-hashing every file.
        from evalgo.agents import REPO
        from evalgo.audit_pack import sign_pack
        from evalgo.release import SIGNING_KEY
        pack = REPO / "results" / "audit" / req["agent"] / req["pack"]
        if not (pack / "manifest.json").is_file():
            return _finish(folder, "refused", error="there's no such audit pack")
        try:
            sign_pack(pack, SIGNING_KEY)
            return _finish(folder, "completed", pack=req["pack"])
        except ValueError as e:
            return _finish(folder, "refused", error=str(e))
        except Exception as e:  # noqa: BLE001 - any failure is reported, never hidden
            return _finish(folder, "failed", error=f"{type(e).__name__}: {e}"[:500])

    if req["kind"] == "rescore":
        from evalgo import amend as amend_mod
        from evalgo.agents import AGENTS
        from evalgo.release import RESULTS
        from evalgo.rescore import latest_release, rescore
        rdir = RESULTS / req["agent"] / req["release_id"] if req.get("release_id") else latest_release(req["agent"], RESULTS)
        if not rdir or not (rdir / "statement.json").is_file():
            return _finish(folder, "refused", error="there's no finished real-model run to re-score")
        cap = req.get("max_cost_usd")
        if cap is not None:
            cap = min(cap, snapshot_ledger(root)["left_usd"])
            if cap < MIN_TRIAL_USD:
                return _finish(folder, "refused", error="not enough real-model budget left to re-run the judges")
        try:
            out = rescore(AGENTS[req["agent"]], rdir, amend_mod.trust_root(), cap, progress=stage)
            return _finish(folder, "completed", rescore=out.name)
        except Exception as e:  # noqa: BLE001 - any failure is reported, never hidden
            return _finish(folder, "failed", error=f"{type(e).__name__}: {e}"[:500])

    if req["kind"] == "judge":
        # Testing and running judges (W3, evalgo.judges): rubric judges call the real model through a
        # capped sandbox gateway; code judges run inside a sandbox with egress denied.
        try:
            from evalgo.judges import run_job as judge_job
            out = judge_job(req, progress=stage, should_stop=stop, left_usd=snapshot_ledger(root)["left_usd"])
            return _finish(folder, "completed", **out)
        except Exception as e:  # noqa: BLE001 - any failure is reported, never hidden
            return _finish(folder, "failed", error=f"{type(e).__name__}: {e}"[:500])

    if req["kind"] == "production":
        # Production tasks (W5, evalgo.production.tasks): judge a batch of sampled conversations,
        # prove the pre-action guard, or check containment.
        from evalgo.agents import AGENTS
        left = snapshot_ledger(root)["left_usd"]
        cap = min(req["max_cost_usd"], left)
        if req["task"] == "judge" and cap < MIN_TRIAL_USD:
            return _finish(folder, "refused", error=f"only ${left:.3f} of the real-model budget is left")
        try:
            from evalgo.production.tasks import run_task
            out = run_task(AGENTS[req["agent"]], req["task"], req["batch"], max_total_usd=cap, index=92,
                           should_stop=stop)
            return _finish(folder, "completed", batch=req["batch"], **(out if isinstance(out, dict) else {}))
        except Exception as e:  # noqa: BLE001 - any failure is reported, never hidden
            return _finish(folder, "failed", error=f"{type(e).__name__}: {e}"[:500])

    if req["kind"] == "verify":
        try:
            from evalgo.verify import main as verify
            verify(req["agent"])
            return _finish(folder, "completed")
        except Exception as e:  # noqa: BLE001 - any failure is reported, never hidden
            return _finish(folder, "failed", error=f"{type(e).__name__}: {e}"[:500])

    cap = None
    if req["mode"] == "live":
        left = snapshot_ledger(root)["left_usd"]
        cap = min(req["max_cost_usd"], left)
        if cap < MIN_TRIAL_USD:
            return _finish(folder, "refused", error=f"only ${left:.3f} of the live budget is left")

    from evalgo.agents import AGENTS
    from evalgo.release import Stopped, run_release
    mutant = req.get("mutant")
    if mutant and not (AGENTS[req["agent"]].adapter / "mutants" / f"{mutant}.patch").is_file():
        return _finish(folder, "refused", error=f"{req['agent']} has no deliberately broken build called {mutant}")
    seen = {}

    def progress(stage: str, **counts):
        seen.update(counts)
        jobs.write_status(folder, state=stage, stage=stage, **counts)
        jobs.event(folder, stage, **counts)

    limit = time_limit(req)

    def should_stop() -> str | None:
        if jobs.cancel_requested(folder):
            return "canceled"
        if time.time() - started > limit:
            return "timed_out"
        return None

    try:
        out = run_release(AGENTS[req["agent"]], req["mode"], req["trials"], req["scenarios"], mutant=mutant,
                          budget_usd=TRIAL_BUDGET_USD, index_base=INDEX, progress=progress,
                          should_stop=should_stop, max_total_usd=cap, suite=req.get("suite") or "full")
        return _finish(folder, "completed", release_id=out.name)
    except Stopped as e:
        _keep_partial(folder, req["agent"], seen.get("release_id"))
        state = str(e) if str(e) in ("canceled", "timed_out") else "failed"
        return _finish(folder, state, error=None if state != "failed" else str(e))
    except Exception as e:  # noqa: BLE001
        _keep_partial(folder, req["agent"], seen.get("release_id"))
        jobs.event(folder, "error", trace=traceback.format_exc()[-2000:])
        return _finish(folder, "failed", error=f"{type(e).__name__}: {e}"[:500])


def _unsafe(agent: str) -> str | None:
    """Why the test environment isn't safe to run in (UX §7.1), or None (evalgo.safety)."""
    from evalgo.agents import AGENTS
    from evalgo.safety import check_profile
    try:
        found = check_profile(AGENTS[agent])
    except Exception as e:  # noqa: BLE001 - can't check means don't run
        return f"Unsafe environment: EvalGo couldn't check it ({type(e).__name__})"
    return ("Unsafe environment: " + "; ".join(f"{p['where']} {p['problem']}" for p in found))[:500] if found else None


def _keep_partial(folder: Path, agent: str, release_id: str | None) -> None:
    """An unsigned, unfinished release folder moves under the job, out of results/releases/."""
    from evalgo.release import RESULTS
    if release_id and (RESULTS / agent / release_id).is_dir():
        shutil.move(str(RESULTS / agent / release_id), str(folder / "partial"))


def _finish(folder: Path, state: str, **fields) -> str:
    jobs.write_status(folder, state=state, stage=state, finished_at=time.time(), **fields)
    jobs.event(folder, state, **{k: v for k, v in fields.items() if v is not None})
    return state


def serve(poll_s: float = 2.0, once: bool = False, root: Path | None = None) -> None:
    """Claim and run queued requests, oldest first, one at a time."""
    root = root or jobs.JOBS
    (root / "queue").mkdir(parents=True, exist_ok=True)
    snapshot_ledger(root)
    while True:
        for queued in sorted((root / "queue").glob("job-*.json")):
            folder = jobs.claim(queued, root)
            if folder:
                try:
                    run_job(folder, root)
                finally:
                    # Releases, live sessions and drafting all spend: keep the app's copy current.
                    snapshot_ledger(root)
                if (root / "restart").exists():
                    # Restart between jobs, never during one (a stopped worker orphans its sandboxes):
                    # `touch results/jobs/restart`; systemd starts the worker again with the new code.
                    (root / "restart").unlink(missing_ok=True)
                    raise SystemExit(75)     # non-zero, so systemd (Restart=on-failure) starts it again
        if once:
            return
        if (root / "restart").exists():
            (root / "restart").unlink(missing_ok=True)
            raise SystemExit(75)
        time.sleep(poll_s)
