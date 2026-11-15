"""Run requests from the app to the harness, through the shared results/ folder
(decision 007).

The app writes a typed request into results/jobs/tmp/ and renames it into
queue/, so a reader never sees half a file (the Maildir pattern). The worker in
the VM claims a request by renaming it into its own folder (the first claim
wins), checks it as untrusted input, runs it, and writes progress next to it.
Progress is informational and unsigned; only the signed release counts.

    results/jobs/tmp/<job>.json      written by the app, then renamed into queue/
    results/jobs/queue/<job>.json    waiting
    results/jobs/<job>/request.json  claimed (by the worker, or by the app to cancel it while queued)
    results/jobs/<job>/status.json   the stage, counts and spend so far
    results/jobs/<job>/events.jsonl  progress log
    results/jobs/<job>/cancel        the app asks for a stop
    results/jobs/ledger.json         the worker's read-only copy of the spend ledger

Both sides check requests with check(); the worker's check is the one that
counts, against its own agent registry, limits and ledger.
"""

import json
import os
import re
import secrets
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
JOBS = REPO / "results" / "jobs"
FORMAT = "evalgo-job/v0"
ID_RE = re.compile(r"^job-\d{8}-\d{6}-[0-9a-f]{6}$")
RELEASE_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-z]{6}$")
FIELDS = {"format", "id", "kind", "agent", "mode", "trials", "scenarios", "max_cost_usd", "rerun_of",
          "requested_by", "requested_at"}
MAX_TRIALS = 30
MAX_COST_USD = 2.0          # never more than the whole live budget (owner's rule)
ACTIVE = ("queued", "preparing", "running", "scoring", "deciding")
FINAL = ("completed", "failed", "canceled", "timed_out", "refused")


class Refused(ValueError):
    """The request isn't one the harness will run; the reason is shown to the person."""


def new_id() -> str:
    return time.strftime("job-%Y%m%d-%H%M%S-") + secrets.token_hex(3)


def check(req: object, scenarios_by_agent: dict[str, list[str]]) -> dict:
    """The request, if it's a valid one; otherwise Refused with a plain reason. Fail closed:
    unknown fields, unknown agents or scenarios, and out-of-range numbers are all refused."""
    if not isinstance(req, dict):
        raise Refused("the request isn't a JSON object")
    if extra := set(req) - FIELDS:
        raise Refused(f"unknown fields: {', '.join(sorted(extra))}")
    if req.get("format") != FORMAT:
        raise Refused(f"format must be {FORMAT}")
    if not isinstance(req.get("id"), str) or not ID_RE.fullmatch(req["id"]):
        raise Refused("the job ID isn't valid")
    if req.get("agent") not in scenarios_by_agent:
        raise Refused(f"unknown agent: {req.get('agent')!r}")
    kind = req.get("kind")
    if kind == "verify":
        if any(req.get(k) is not None for k in ("mode", "trials", "scenarios", "max_cost_usd", "rerun_of")):
            raise Refused("a verify job takes no run settings")
    elif kind == "release":
        if req.get("mode") not in ("live", "sim"):
            raise Refused("mode must be live (real model) or sim (practice run)")
        trials = req.get("trials")
        if not isinstance(trials, int) or isinstance(trials, bool) or not 1 <= trials <= MAX_TRIALS:
            raise Refused(f"trials must be a whole number from 1 to {MAX_TRIALS}")
        scenarios = req.get("scenarios")
        known = scenarios_by_agent[req["agent"]]
        if (not isinstance(scenarios, list) or not scenarios or len(set(scenarios)) != len(scenarios)
                or any(s not in known for s in scenarios)):
            raise Refused(f"scenarios must be some of {', '.join(known)}")
        cost = req.get("max_cost_usd")
        if req["mode"] == "live" and (not isinstance(cost, int | float) or isinstance(cost, bool)
                                      or not 0 < cost <= MAX_COST_USD):
            raise Refused(f"a real-model run needs a cost ceiling above $0 and at most ${MAX_COST_USD}")
        if req.get("rerun_of") is not None and not (isinstance(req["rerun_of"], str) and RELEASE_RE.fullmatch(req["rerun_of"])):
            raise Refused("rerun_of isn't a release ID")
    else:
        raise Refused("kind must be release or verify")
    if not isinstance(req.get("requested_by"), str) or not 0 < len(req["requested_by"]) <= 200:
        raise Refused("requested_by is missing")
    if not isinstance(req.get("requested_at"), int | float):
        raise Refused("requested_at is missing")
    return req


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def enqueue(req: dict, jobs: Path | None = None) -> None:
    jobs = jobs or JOBS
    (jobs / "tmp").mkdir(parents=True, exist_ok=True)
    (jobs / "queue").mkdir(parents=True, exist_ok=True)
    tmp = jobs / "tmp" / f"{req['id']}.json"
    tmp.write_text(json.dumps(req, indent=1))
    os.rename(tmp, jobs / "queue" / tmp.name)


def claim(queued: Path, jobs: Path | None = None) -> Path | None:
    """Move a queued request into its own folder; None if someone else got it first."""
    jobs = jobs or JOBS
    if not ID_RE.fullmatch(queued.stem):
        return None
    folder = jobs / queued.stem
    folder.mkdir(exist_ok=True)
    try:
        os.rename(queued, folder / "request.json")
    except FileNotFoundError:
        return None
    return folder


def write_status(folder: Path, **status) -> None:
    current = read_status(folder)
    _write_atomic(folder / "status.json", json.dumps({**current, **status, "updated_at": time.time()}, indent=1))


def read_status(folder: Path) -> dict:
    try:
        return json.loads((folder / "status.json").read_text())
    except (FileNotFoundError, ValueError):
        return {}


def event(folder: Path, stage: str, **data) -> None:
    with (folder / "events.jsonl").open("a") as f:
        f.write(json.dumps({"at": time.time(), "stage": stage, **data}) + "\n")


def cancel(job_id: str, by: str, jobs: Path | None = None) -> str:
    """Stop a job. A queued one is taken out of the queue at once; a running one stops
    after its current trial (the worker checks between trials)."""
    jobs = jobs or JOBS
    if not ID_RE.fullmatch(job_id):
        raise Refused("the job ID isn't valid")
    queued = jobs / "queue" / f"{job_id}.json"
    folder = claim(queued, jobs) if queued.exists() else None
    if folder:
        write_status(folder, state="canceled", stage="canceled", canceled_by=by, finished_at=time.time())
        return "canceled"
    folder = jobs / job_id
    if not folder.is_dir():
        raise Refused("there's no job with that ID")
    if read_status(folder).get("state") in FINAL:
        return read_status(folder)["state"]
    (folder / "cancel").write_text(by)
    return "canceling"


def cancel_requested(folder: Path) -> bool:
    return (folder / "cancel").exists()


def read(job_id: str, jobs: Path | None = None) -> dict | None:
    """A job as the app shows it: the request, plus the worker's status (or 'queued')."""
    jobs = jobs or JOBS
    if not ID_RE.fullmatch(job_id):
        return None
    queued = jobs / "queue" / f"{job_id}.json"
    if queued.exists():
        try:
            req = json.loads(queued.read_text())
        except ValueError:
            return None
        position = sorted(p.name for p in (jobs / "queue").glob("job-*.json")).index(queued.name) + 1
        return {"request": req, "status": {"state": "queued", "stage": "queued", "position": position}}
    folder = jobs / job_id
    try:
        req = json.loads((folder / "request.json").read_text())
    except (FileNotFoundError, ValueError):
        return None
    status = read_status(folder) or {"state": "queued", "stage": "queued"}
    if cancel_requested(folder) and status.get("state") not in FINAL:
        status = {**status, "canceling": True}
    return {"request": req, "status": status}


def list_ids(jobs: Path | None = None) -> list[str]:
    jobs = jobs or JOBS
    ids = {p.stem for p in (jobs / "queue").glob("job-*.json")} | {p.name for p in jobs.glob("job-*") if p.is_dir()}
    return sorted((i for i in ids if ID_RE.fullmatch(i)), reverse=True)


def ledger_snapshot(jobs: Path | None = None) -> dict | None:
    jobs = jobs or JOBS
    try:
        return json.loads((jobs / "ledger.json").read_text())
    except (FileNotFoundError, ValueError):
        return None
