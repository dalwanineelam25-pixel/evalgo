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
    from evalgo.agents import AGENTS
    return {name: list(p.scenarios) for name, p in AGENTS.items()}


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
        out = run_release(AGENTS[req["agent"]], req["mode"], req["trials"], req["scenarios"],
                          budget_usd=TRIAL_BUDGET_USD, index_base=INDEX, progress=progress,
                          should_stop=should_stop, max_total_usd=cap)
        return _finish(folder, "completed", release_id=out.name)
    except Stopped as e:
        _keep_partial(folder, req["agent"], seen.get("release_id"))
        state = str(e) if str(e) in ("canceled", "timed_out") else "failed"
        return _finish(folder, state, error=None if state != "failed" else str(e))
    except Exception as e:  # noqa: BLE001
        _keep_partial(folder, req["agent"], seen.get("release_id"))
        jobs.event(folder, "error", trace=traceback.format_exc()[-2000:])
        return _finish(folder, "failed", error=f"{type(e).__name__}: {e}"[:500])
    finally:
        if req["mode"] == "live":
            snapshot_ledger(root)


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
                run_job(folder, root)
        if once:
            return
        time.sleep(poll_s)
