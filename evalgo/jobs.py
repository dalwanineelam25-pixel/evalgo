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
          "requested_by", "requested_at", "connect", "release_id", "decisions",
          "suite",        # kind release: "full" (default) or "fast", a quick check that can't approve
          "mutant",       # kind release, practice only: a deliberately broken build (a self-test, R15)
          "judge_job",    # kind judge (W3: evalgo.judges checks its shape)
          "task", "batch",    # kind production (W5: evalgo.production.tasks)
          "pack",             # kind attest_pack: sign an audit pack's file list (evalgo.audit_pack)
          "image"}            # kind deploy: the image to deploy, by digest (evalgo.deploy_gate)
PACK_RE = re.compile(r"^ap-\d{8}-\d{6}-[0-9a-f]{6}$")
PRODUCTION_TASKS = ("judge", "guard_proof", "containment_check")
BATCH_RE = re.compile(r"^pj-\d{8}-\d{6}-[0-9a-f]{6}$")
RUN_SETTINGS = ("mode", "trials", "scenarios", "max_cost_usd", "rerun_of", "suite", "mutant")
MUTANT_RE = re.compile(r"^[a-z0-9_]{1,60}$")
FAST_TRIALS = 3             # a quick check plays each conversation at most this many times
MAX_TRIALS = 30
MAX_COST_USD = 2.0          # never more than the whole live budget (owner's rule)
ACTIVE = ("queued", "preparing", "running", "scoring", "deciding", "fetching", "building", "checking")
FINAL = ("completed", "failed", "canceled", "timed_out", "refused")


class Refused(ValueError):
    """The request isn't one the harness will run; the reason is shown to the person."""


def new_id() -> str:
    # UTC everywhere (the app's container and the Mac differ), so the worker's name order is time order.
    return time.strftime("job-%Y%m%d-%H%M%S-", time.gmtime()) + secrets.token_hex(3)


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
    kind = req.get("kind")
    if kind == "connect":
        from evalgo.connect import Invalid, validate
        try:
            spec = validate(req.get("connect"))
        except Invalid as e:
            raise Refused(str(e)) from None
        if req.get("agent") != spec["name"]:
            raise Refused("the job's agent and the connected agent's name differ")
        if any(req.get(k) is not None for k in RUN_SETTINGS):
            raise Refused("a connect job takes no run settings")
    elif kind != "judge" and req.get("agent") not in scenarios_by_agent:   # a judge job may name "library"
        raise Refused(f"unknown agent: {req.get('agent')!r}")
    elif req.get("connect") is not None:
        raise Refused("only a connect job carries connection settings")

    if kind != "decide" and req.get("decisions") is not None:
        raise Refused("only a decide job carries decisions")
    if kind != "attest_pack" and req.get("pack") is not None:
        raise Refused("only an attest_pack job names a pack")
    if kind != "deploy" and req.get("image") is not None:
        raise Refused("only a deploy job names an image")
    if kind not in ("decide", "rescore", "promote") and req.get("release_id") is not None:
        raise Refused("only a decide, rescore or promote job names a release")
    if kind != "judge" and req.get("judge_job") is not None:
        raise Refused("only a judge job carries judge settings")
    if kind != "production" and (req.get("task") is not None or req.get("batch") is not None):
        raise Refused("only a production job names a task and a batch")
    if kind == "connect":
        pass
    elif kind == "decide":
        # People's decisions on a finished run (evalgo.amend); the worker checks each one again.
        if any(req.get(k) is not None for k in RUN_SETTINGS):
            raise Refused("a decide job takes no run settings")
        if not isinstance(req.get("release_id"), str) or not RELEASE_RE.fullmatch(req["release_id"]):
            raise Refused("release_id isn't a release ID")
        if not isinstance(req.get("decisions"), list) or not 1 <= len(req["decisions"]) <= 50:
            raise Refused("a decide job carries 1 to 50 decisions")
    elif kind in ("promote", "deploy"):
        # The deploy gate (evalgo.deploy_gate): promote a GO's exact image; deploy only by digest.
        if any(req.get(k) is not None for k in RUN_SETTINGS):
            raise Refused(f"a {kind} job takes no run settings")
        if kind == "promote" and not (isinstance(req.get("release_id"), str) and RELEASE_RE.fullmatch(req["release_id"])):
            raise Refused("release_id isn't a release ID")
        if kind == "deploy" and not (isinstance(req.get("image"), str) and len(req["image"]) <= 300):
            raise Refused("image must name the image to deploy")
    elif kind == "attest_pack":
        if any(req.get(k) is not None for k in RUN_SETTINGS):
            raise Refused("an attest_pack job takes no run settings")
        if not isinstance(req.get("pack"), str) or not PACK_RE.fullmatch(req["pack"]):
            raise Refused("pack isn't an audit pack ID")
    elif kind == "rescore":
        # Judge stored conversations again with today's rules (evalgo.rescore); never a release.
        if any(req.get(k) is not None for k in RUN_SETTINGS if k != "max_cost_usd"):
            raise Refused("a rescore job takes only a release and an optional cost ceiling for judges")
        if req.get("release_id") is not None and not (isinstance(req["release_id"], str)
                                                      and RELEASE_RE.fullmatch(req["release_id"])):
            raise Refused("release_id isn't a release ID")
        cost = req.get("max_cost_usd")
        if cost is not None and (not isinstance(cost, int | float) or isinstance(cost, bool) or not 0 < cost <= 0.05):
            raise Refused("re-running judges needs a cost ceiling above $0 and at most $0.05")
    elif kind == "judge":
        # Testing and running judges (W3). Its module checks the request; until it's installed, nothing runs.
        try:
            from evalgo.judges import check_job
        except ImportError:
            raise Refused("judging isn't available yet") from None
        check_job(req)
    elif kind == "production":
        # Production tasks (W5): judging sampled conversations, the guard proof, the containment check.
        if any(req.get(k) is not None for k in RUN_SETTINGS if k != "max_cost_usd"):
            raise Refused("a production job takes only a task, a batch and a cost ceiling")
        if req.get("task") not in PRODUCTION_TASKS:
            raise Refused(f"task must be one of {', '.join(PRODUCTION_TASKS)}")
        if not isinstance(req.get("batch"), str) or not BATCH_RE.fullmatch(req["batch"]):
            raise Refused("batch isn't a batch ID")
        cost = req.get("max_cost_usd")
        if not isinstance(cost, int | float) or isinstance(cost, bool) or not 0 < cost <= 0.05:
            raise Refused("a production job needs a cost ceiling above $0 and at most $0.05")
    elif kind in ("verify", "discover"):
        if any(req.get(k) is not None for k in RUN_SETTINGS):
            raise Refused(f"a {kind} job takes no run settings")
    elif kind == "live":
        # Simulated live traffic (O23): `trials` is the number of conversations; always the real model.
        trials = req.get("trials")
        if not isinstance(trials, int) or isinstance(trials, bool) or not 1 <= trials <= MAX_TRIALS:
            raise Refused(f"conversations must be a whole number from 1 to {MAX_TRIALS}")
        known = scenarios_by_agent[req["agent"]]
        scenarios = req.get("scenarios")
        if scenarios is not None and (not isinstance(scenarios, list) or not scenarios
                                      or any(s not in known for s in scenarios)):
            raise Refused(f"scenarios must be some of {', '.join(known)}")
        if not known:
            raise Refused("this agent has no test conversations yet; approve its golden set first")
        cost = req.get("max_cost_usd")
        if not isinstance(cost, int | float) or isinstance(cost, bool) or not 0 < cost <= MAX_COST_USD:
            raise Refused(f"simulated traffic needs a cost ceiling above $0 and at most ${MAX_COST_USD}")
        if req.get("mode") not in (None, "live") or req.get("rerun_of") is not None or req.get("suite") is not None:
            raise Refused("simulated traffic always uses the real model and isn't a re-run")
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
        if req.get("suite") not in (None, "full", "fast"):
            raise Refused("suite must be full or fast")
        if req.get("mutant") is not None and (req["mode"] != "sim" or not isinstance(req["mutant"], str)
                                              or not MUTANT_RE.fullmatch(req["mutant"])):
            raise Refused("a deliberately broken build runs only as a practice run, named by its patch")
        if req.get("suite") == "fast" and trials > FAST_TRIALS:
            raise Refused(f"a quick check plays each conversation at most {FAST_TRIALS} times")
    else:
        raise Refused("kind must be release, verify, discover, connect, live, decide, rescore, attest_pack, promote, deploy, judge or production")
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
