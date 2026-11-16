"""Start, watch and cancel evaluations from the app (decision 007).

The app only writes typed requests into the shared results/jobs/ folder and reads
progress back; the harness worker in the VM decides whether and how to run them.
The app never gets the VM's shell, Docker, signing key or model key, and the
spend cap is enforced in the VM. Progress shown here is "reported by the
harness": a decision only ever comes from a signed, verified release.
"""

import json
import time
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel

from evalgo import jobs, store
from evalgo.web import views as v
from evalgo.web.api import OPERATOR, Decision, check_token

router = APIRouter(prefix="/api")
HEADROOM = 1.5            # the cost ceiling sent with a real-model run: estimate × 1.5
DEFAULT_PER_TRIAL = 0.005  # when an agent has no real-model runs yet (Gemini Flash Lite, measured)
_ingested: set[str] = set()


def registry() -> dict[str, list[str]]:
    from evalgo.agents import refresh
    return {name: list(p.scenarios) for name, p in refresh().items()}


class Budget(BaseModel):
    known: bool
    cap_usd: float | None = None
    spent_usd: float | None = None
    left_usd: float | None = None
    model: str | None = None
    updated_at: float | None = None


class JobIn(BaseModel):
    kind: Literal["release", "verify", "discover", "live", "rescore"] = "release"
    agent: str
    mode: Literal["live", "sim"] | None = None
    trials: int | None = None
    scenarios: list[str] | None = None
    max_cost_usd: float | None = None
    rerun_of: str | None = None
    suite: Literal["full", "fast"] | None = None   # fast: a quick check that can't approve a release
    release_id: str | None = None                  # rescore: which run to judge again (default: the latest)
    mutant: str | None = None                      # practice only: a deliberately broken build (self-test)


class JobOut(BaseModel):
    id: str
    kind: str
    agent: str
    mode: str | None
    trials: int | None
    scenarios: list[str] | None
    rerun_of: str | None
    requested_by: str
    requested_at: float
    max_cost_usd: float | None
    state: str
    active: bool
    position: int | None
    done: int | None
    total: int | None
    spent_usd: float | None
    release_id: str | None
    decision: Decision | None
    error: str | None
    canceling: bool
    finished_at: float | None


class UnsafeSetting(BaseModel):
    where: str
    problem: str
    fix: str


class Preflight(BaseModel):
    agent: str
    scenarios: list[str]
    package_id: str | None
    package_version: str | None
    image: str | None
    source_ref: str | None  # the agent version this run will evaluate (a git ref)
    practice_available: bool  # every scenario has pre-written model replies
    per_trial_usd: float
    estimate_basis: str
    budget: Budget
    busy: str | None
    unsafe: list[UnsafeSetting] = []   # why the run won't start (UX §7.1 "UnsafeSetting environment"); the worker checks again


def budget() -> Budget:
    snap = jobs.ledger_snapshot()
    return Budget(known=True, **snap) if snap else Budget(known=False)


def ingest_finished() -> None:
    """Load the results of jobs that finished since we last looked: no `evalgo ingest` needed."""
    finished = []
    for job_id in jobs.list_ids()[:50]:
        if job_id in _ingested:
            continue
        status = jobs.read_status(jobs.JOBS / job_id)
        if status.get("state") == "completed":
            finished.append(job_id)
    if finished:
        store.ingest_all()
        _ingested.update(finished)


def _out(job: dict) -> JobOut:
    req, st = job["request"], job["status"]
    decision = None
    if st.get("release_id"):
        with store.connect() as conn:
            row = conn.execute("SELECT decision, expires_at FROM releases WHERE release_id = %s",
                               (st["release_id"],)).fetchone()
        if row:
            decision = Decision(**v.decision_view(v.shown(row[0], row[1])))
    state = st.get("state", "queued")
    return JobOut(
        id=req["id"], kind=req["kind"], agent=req["agent"], mode=req.get("mode"), trials=req.get("trials"),
        scenarios=req.get("scenarios"), rerun_of=req.get("rerun_of"), requested_by=req["requested_by"],
        requested_at=req["requested_at"], max_cost_usd=req.get("max_cost_usd"), state=state,
        active=state in jobs.ACTIVE, position=st.get("position"), done=st.get("done"), total=st.get("total"),
        spent_usd=st.get("spent_usd"), release_id=st.get("release_id") if state == "completed" else None,
        decision=decision, error=st.get("error"), canceling=bool(st.get("canceling")),
        finished_at=st.get("finished_at"))


def per_trial_cost(agent: str) -> tuple[float, str]:
    """The average real-model spend per trial: this agent's past runs, else all agents', else a default."""
    with store.connect() as conn:
        rows = conn.execute("SELECT agent, release FROM releases WHERE mode = 'live' "
                            "AND release->>'mutant' IS NULL AND release->'amends' IS NULL").fetchall()
    def avg(rels):
        trials = sum(len(r["scenarios"]) * r["trials_per_scenario"] for r in rels)
        return sum(r.get("spent_usd") or 0 for r in rels) / trials if trials else None
    mine = avg([r for a, r in rows if a == agent])
    if mine:
        return mine, f"the average of {agent}'s past real-model runs"
    everyone = avg([r for _, r in rows])
    if everyone:
        return everyone, "the average of all agents' past real-model runs"
    return DEFAULT_PER_TRIAL, "a default; this agent has no real-model runs yet"


@router.get("/budget")
def get_budget() -> Budget:
    """What's left of the live budget, as last reported by the harness (the cap is enforced there)."""
    return budget()


@router.get("/agents/{name}/preflight")
def preflight(name: str) -> Preflight:
    known = registry()
    if name not in known:
        raise HTTPException(404, f"EvalGo doesn't know how to run “{name}” yet.")
    from evalgo.agents import AGENTS
    from evalgo.safety import check_profile
    profile = AGENTS[name]
    # What this run will use, not what the last one used: the profile's build and the
    # package file as it is now. If the package can't be read, say nothing rather than guess.
    try:
        pkg = json.loads(profile.package.read_text())["package"]
    except (OSError, ValueError, KeyError):
        pkg = {}
    per_trial, basis = per_trial_cost(name)
    busy = next((j for j in jobs.list_ids() if (job := jobs.read(j)) and job["request"]["agent"] == name
                 and job["status"].get("state") in jobs.ACTIVE), None)
    def scripted(path) -> bool:
        try:
            return bool(json.loads(path.read_text()).get("model_script"))
        except (OSError, ValueError):
            return False
    return Preflight(agent=name, scenarios=known[name], package_id=pkg.get("id"), package_version=pkg.get("version"),
                     image=profile.image(), source_ref=profile.ref,
                     practice_available=bool(profile.scenarios) and all(scripted(p) for p in profile.scenarios.values()),
                     per_trial_usd=round(per_trial, 6), estimate_basis=basis, budget=budget(), busy=busy,
                     unsafe=[UnsafeSetting(**p) for p in check_profile(profile)])


@router.post("/jobs")
def start(body: JobIn, x_evalgo_token: str | None = Header(None)) -> JobOut:
    """Queue an evaluation. The harness checks it again and may still refuse it."""
    check_token(x_evalgo_token)
    req = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": body.kind, "agent": body.agent,
           "requested_by": OPERATOR, "requested_at": time.time()}
    if body.kind == "verify":
        from evalgo.web.connect_api import recheck_request   # imports this module
        req = recheck_request(body.agent) or req
    if body.kind == "live":
        per_trial, _ = per_trial_cost(body.agent)
        ceiling = round(max(per_trial * (body.trials or 0) * HEADROOM, 0.01), 4)
        left = budget().left_usd
        req.update(trials=body.trials, scenarios=body.scenarios,
                   max_cost_usd=min(ceiling, left) if left is not None else ceiling)
        req = {k: x for k, x in req.items() if x is not None}
    if body.kind == "rescore":
        req.update(release_id=body.release_id, max_cost_usd=body.max_cost_usd)
        req = {k: x for k, x in req.items() if x is not None}
    if body.kind == "release":
        req.update(mode=body.mode, trials=body.trials, scenarios=body.scenarios, rerun_of=body.rerun_of,
                   suite=body.suite, mutant=body.mutant)
        if body.mode == "live":
            per_trial, _ = per_trial_cost(body.agent)
            planned = per_trial * (body.trials or 0) * len(body.scenarios or [])
            ceiling = body.max_cost_usd if body.max_cost_usd is not None else round(max(planned * HEADROOM, 0.01), 4)
            left = budget().left_usd
            if left is not None:
                ceiling = min(ceiling, left)
            req["max_cost_usd"] = ceiling
        req = {k: x for k, x in req.items() if x is not None}
    try:
        jobs.check(req, registry())
    except jobs.Refused as e:
        raise HTTPException(422, str(e)) from e
    jobs.enqueue(req)
    return _out(jobs.read(req["id"]))


@router.get("/jobs")
def list_jobs(agent: str | None = None, limit: int = Query(20, ge=1, le=100)) -> list[JobOut]:
    ingest_finished()
    out = []
    for job_id in jobs.list_ids():
        job = jobs.read(job_id)
        if job and (not agent or job["request"]["agent"] == agent):
            out.append(_out(job))
        if len(out) >= limit:
            break
    return out


@router.get("/jobs/{job_id}")
def get_job(job_id: str) -> JobOut:
    ingest_finished()
    job = jobs.read(job_id)
    if not job:
        raise HTTPException(404, "There's no job with that ID.")
    return _out(job)


@router.post("/jobs/{job_id}/cancel")
def cancel(job_id: str, x_evalgo_token: str | None = Header(None)) -> JobOut:
    """Stops a queued job at once, a running one after its current trial. Nothing is signed."""
    check_token(x_evalgo_token)
    try:
        jobs.cancel(job_id, OPERATOR)
    except jobs.Refused as e:
        raise HTTPException(404, str(e)) from e
    return _out(jobs.read(job_id))
