"""Start, watch and cancel evaluations from the app (decision 007).

The app only writes typed requests into the shared results/jobs/ folder and reads
progress back; the harness worker in the VM decides whether and how to run them.
The app never gets the VM's shell, Docker, signing key or model key, and the
spend cap is enforced in the VM. Progress shown here is "reported by the
harness": a decision only ever comes from a signed, verified release.
"""

import json
import re
import time
from pathlib import Path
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
    error_plain: str | None = None     # the error in plain words, for the screen
    canceling: bool
    finished_at: float | None


class UnsafeSetting(BaseModel):
    where: str
    problem: str
    fix: str


class Blocker(BaseModel):
    """Something that would stop a run after it started (new-user test B2, 16 Nov: two runs crashed
    with raw Python errors). Found before Start, in plain words, with the step that fixes it."""
    problem: str
    fix: str
    step: Literal["rules", "conversations"] | None = None   # the setup step that fixes it
    scenario: str | None = None                               # only this test conversation is affected
    rules: list[str] = []                                     # the rules that need what's missing


ERROR_PLAIN = (   # what a harness error means, for the screen; the raw text stays one click deeper
    (re.compile(r"No such file or directory: '[^']*/package\.json'"), "No approved rules yet: approve a rule, then run again"),
    (re.compile(r"scenario doesn't provide \[([^\]]*)\]"), "A test conversation lacks values the rules need ({0})"),
    (re.compile(r"package is not APPROVED"), "The rules aren't approved yet"),
    (re.compile(r"package has no critical rules"), "No blocking rule yet: make at least one rule blocking"),
    (re.compile(r"is critical but rests on judge"), "A blocking rule rests on an untested judge: make it reported, or test its judge"),
    (re.compile(r"a practice run needs pre-written model replies"), "A practice run needs pre-written model replies: run it with the real model"),
)


def plain_error(error: str | None) -> str | None:
    """A harness error in plain words (UX §15.2). Never a stack trace or an exception name on screen."""
    if not error:
        return error
    for rx, text in ERROR_PLAIN:
        m = rx.search(error)
        if m:
            return text.format(*(g.replace("'", "") for g in m.groups()))
    first = error.strip().splitlines()[0]
    if re.search(r"Traceback|^\w+(Error|Exception)\b|docker compose", first):
        return "EvalGo's harness hit an internal error, not your agent"
    return first if len(first) <= 160 else first[:157] + "…"


def _conversations(profile) -> tuple[dict[str, dict], list[str]]:
    """The agent's test conversations the app can read, and those it should read but can't. A file in
    EvalGo's own repository (packages/) that can't be read blocks (fail closed); one outside it (a lab
    fixture, mounted only in the VM) is left to the worker, which checks it there."""
    from evalgo.agents import REPO
    read, broken = {}, []
    for sid, path in profile.scenarios.items():
        try:
            sc = json.loads(Path(path).read_text())
            if not isinstance(sc, dict):
                raise ValueError("not an object")
            read[sid] = sc
        except (OSError, ValueError):
            if Path(path).resolve().is_relative_to(Path(REPO).resolve()):
                broken.append(sid)
    return read, broken


def scenario_gaps(profile, pkg: dict) -> list[dict]:
    """Each test conversation that lacks a value a rule needs: [{scenario, missing, rules}]. The run binds
    every rule to every conversation and stops on a missing value (packages/load.bind_rules); this is the
    same binding, done before the run."""
    from packages.load import _bind
    gaps = []
    for sid, sc in _conversations(profile)[0].items():
        values = {k: x for k, x in sc.items() if isinstance(x, str)}
        missing: dict[str, set] = {}
        for rule in pkg.get("rules") or []:
            m: set = set()
            _bind(rule, values, m)
            for field in m:
                missing.setdefault(field, set()).add(str(rule.get("id")))
        if missing:
            gaps.append({"scenario": sid, "missing": sorted(missing), "rules": sorted(set().union(*missing.values()))})
    return gaps


# Drivers that always send the conversation's user as a header (adapters/<agent>/driver.py: X-User-Id).
USER_HEADER_DRIVERS = {"adapters.itsm_langgraph.driver": "X-User-Id", "adapters.knowledge_js.driver": "X-User-Id"}
# The user EvalGo writes into conversations it drafts or adds (evalgo/discover.py, evalgo/golden.py):
# a placeholder no agent's own users include.
PLACEHOLDER_USERS = {"evalgo-user"}


def user_header(profile) -> str | None:
    """The header that carries the conversation's user to the agent, when EvalGo knows it: an agent
    connected with a user header, or a driver that always sends one. None: EvalGo can't tell."""
    http = ((profile.extra or {}).get("connected") or {}).get("http") or {}
    sent = next((k for k, x in (http.get("headers") or {}).items() if "{user}" in str(x)), None)
    return sent or USER_HEADER_DRIVERS.get(str(getattr(profile, "driver", "")).split(":")[0])


def identity_gaps(profile) -> list[tuple[str, str]]:
    """(conversation, header) for each conversation that talks as no real user to an agent that reads
    the user from a header: the agent refuses or misreads it, so the conversation stops or tests nothing
    (new-user finding, 16 Nov: itsm-agent answers 401 to "evalgo-user"). Decision 013 is the proper fix."""
    header = user_header(profile)
    if not header:
        return []
    return [(sid, header) for sid, sc in _conversations(profile)[0].items()
            if not str(sc.get("user_id") or "").strip() or sc.get("user_id") in PLACEHOLDER_USERS]


def run_blockers(profile) -> list[Blocker]:
    """Why a run of this agent would stop, before it starts. Fails closed: if the check itself can't
    finish, that blocks every run, with a plain reason."""
    try:
        return _run_blockers(profile)
    except Exception:  # noqa: BLE001 — a check that can't finish must refuse, never allow
        return [Blocker(problem="EvalGo couldn't check this run", fix="Nothing was started. Try again")]


def _run_blockers(profile) -> list[Blocker]:
    from packages.load import load
    if not profile.scenarios:
        return [Blocker(problem="No test conversations yet", fix="Add conversations to the golden set", step="conversations")]
    if not profile.package.exists():
        return [Blocker(problem="No approved rules yet", fix="Approve at least one blocking rule", step="rules")]
    try:
        pkg = load(profile.package)
    except (OSError, ValueError) as e:
        return [Blocker(problem="The rules can't decide a release yet", fix=plain_error(str(e)) or "Open the rules", step="rules")]
    out = [Blocker(problem=f"{sid} can't be read", fix="Reject it and add it again", step="conversations", scenario=sid)
           for sid in _conversations(profile)[1]]
    for sid, header in identity_gaps(profile):
        out.append(Blocker(problem=f"{sid} has no real user",
                           fix=f"The agent reads the user from {header}; this conversation is the placeholder "
                               "“evalgo-user”: leave it out until it names one of the agent's users",
                           step="conversations", scenario=sid))
    for g in scenario_gaps(profile, pkg):
        n = len(g["rules"])
        out.append(Blocker(problem=f"{g['scenario']} doesn't give {', '.join(g['missing'])}",
                           fix=f"{n} rule{'s' if n > 1 else ''} need{'' if n > 1 else 's'} it: leave this conversation out, "
                               f"or remove {'those rules' if n > 1 else 'that rule'}",
                           step="rules", scenario=g["scenario"], rules=g["rules"]))
    return out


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
    blockers: list[Blocker] = []       # why the run would stop after it started; a blocker without a scenario blocks every run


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
        decision=decision, error=st.get("error"), error_plain=plain_error(st.get("error")), canceling=bool(st.get("canceling")),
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
                     unsafe=[UnsafeSetting(**p) for p in check_profile(profile)], blockers=run_blockers(profile))


def refuse_blocked(agent: str, scenarios: list[str] | None) -> None:
    """Refuse a run that would stop on a known problem, with the reason (fails closed: unreadable rules block)."""
    from evalgo.agents import refresh
    profile = refresh().get(agent)
    if profile is None:
        return   # jobs.check refuses an unknown agent with its own reason
    hit = [b for b in run_blockers(profile) if b.scenario is None or not scenarios or b.scenario in scenarios]
    if hit:
        raise HTTPException(422, f"{hit[0].problem}. {hit[0].fix}.")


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
    if body.kind in ("release", "live"):
        refuse_blocked(body.agent, body.scenarios)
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
