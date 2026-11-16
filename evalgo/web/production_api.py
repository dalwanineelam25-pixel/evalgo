"""Production: the intake, the production home, monitoring policy, findings and safeguards
(P1–P10; UX §9).

Persona: everyone for the home ("what's happening in production?"); the head of engineering for
the monitoring policy; engineers, PMs and the CISO for findings; the CISO and head of
engineering for safeguards. Reads are open to anyone who can see the agent; every change needs
the page token and the right permission (evalgo.auth).
"""

import json
import os
import re
import secrets
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel

from evalgo import auth, findings, jobs
from evalgo.guard import containment, safeguards
from evalgo.production import db, intake, policy, scoring, views

router = APIRouter(prefix="/api")
otlp = APIRouter()
SAFE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


def _agent(name: str) -> str:
    if not SAFE.fullmatch(name):
        raise HTTPException(404, "There's no such agent.")
    return name


def _fresh() -> None:
    """Bring the pipeline up to date before answering, when the background loop isn't running
    (tests, a one-off server). With the loop on, what's shown is at most a few seconds old."""
    from evalgo.production import loop
    if loop.running():
        return
    try:
        scoring.tick()
        with db.connect() as conn:
            safeguards.ingest(conn)
    except Exception:  # noqa: BLE001 - a read never fails because a background step did; the loop retries
        pass


# --- intake: OTLP/HTTP --------------------------------------------------------------------

@otlp.post("/otlp/v1/traces", include_in_schema=False)
@otlp.post("/otlp/v1/logs", include_in_schema=False)
async def receive(request: Request) -> Response:
    body = await request.body()
    status, payload, kind = intake.handle(request.url.path, request.headers.get("authorization"),
                                          request.headers.get("content-type", ""), body,
                                          request.headers.get("content-encoding"))
    return Response(payload, status_code=status, media_type=kind)


# --- production home ------------------------------------------------------------------------

class Rate(BaseModel):
    k: int
    n: int
    rate: float | None
    ci: list[float] | None
    enough: bool


class CheckRow(BaseModel):
    id: str
    rule: str | None
    statement: str
    kind: str
    severity: str
    blocking: bool
    how: str | None
    checked: int
    triggered: int
    passed: int
    incomplete: int
    not_triggered: int


class JudgeRow(BaseModel):
    id: str
    rule: str | None
    statement: str
    severity: str
    trusted: bool
    blocking_rule: bool
    fired: int
    failed: int
    passed: int
    needs_review: int
    cost_usd: float
    version: str


class FindingBrief(BaseModel):
    id: int
    title: str
    severity: str
    status: str
    count: int
    blocking: bool
    confidence: str
    source: str
    last_seen: float
    owner: str | None


class FindingCounts(BaseModel):
    open: int
    critical: int
    blocking: int
    new: int
    top: list[FindingBrief]


class Cost(BaseModel):
    agent_usd: float
    judge_usd: float
    total_usd: float
    unpriced_calls: int


class Latency(BaseModel):
    p50_ms: float | None
    p95_ms: float | None
    max_ms: float | None
    turns: int


class JudgeBudget(BaseModel):
    spent_today_usd: float
    cap_usd: float
    near_cap: bool
    degraded: list[str]


class TrendBucket(BaseModel):
    start: float
    conversations: int
    failed: int
    cost_usd: float


class VersionRow(BaseModel):
    version: str
    conversations: int
    failed: int
    first_seen: float


class PolicyBrief(BaseModel):
    version: int
    proposed: bool
    rate: float
    judging: str
    content: str


class IntakeProblem(BaseModel):
    note: str
    at: float
    status: int


class IntakeHealth(BaseModel):
    requests: int
    accepted: int
    rejected: int
    last_at: float | None
    keys: int
    last_problem: IntakeProblem | None


class NotCheckable(BaseModel):
    rule: str
    statement: str
    severity: str
    blocking: bool
    why: str


class Protection(BaseModel):
    release_gate: str
    guard: str
    guard_version: int | None
    observed_not_blocked: bool
    containment: str


class Missed(BaseModel):
    conversation: str
    rule: str


class GroundTruth(BaseModel):
    conversations: int
    violations: int
    caught: int
    missed: list[Missed]


class CohortGroup(BaseModel):
    value: str
    k: int
    n: int
    rate: float | None
    ci: list[float] | None
    enough: bool


class Cohort(BaseModel):
    key: str
    groups: list[CohortGroup]


class ProductionHome(BaseModel):
    agent: str
    hours: float
    now: float
    environments: list[str]
    simulated: bool
    conversations: int
    scored: int
    waiting: int
    calls: int
    turns: int
    share_judged: Rate
    judging_pending: int
    sampled: int
    content_kept: int
    cost: Cost
    latency: Latency
    judge_budget: JudgeBudget
    findings: FindingCounts
    checks: list[CheckRow]
    judges: list[JudgeRow]
    not_checkable: list[NotCheckable]
    blocking_triggered: int
    trend: list[TrendBucket]
    cohorts: list[Cohort]
    ground_truth: GroundTruth | None
    drift: dict[str, Any]
    versions: list[VersionRow]
    policy: PolicyBrief
    intake: IntakeHealth
    protection: Protection


def _protection(conn, agent: str) -> Protection:
    row = conn.execute("SELECT status FROM gate_status WHERE agent = %s", (agent,)).fetchone()
    g = safeguards.status(conn, agent)
    live = [c for c in containment.listing(conn, agent) if c["status"] in ("approved", "applied", "verified")]
    state = containment.wanted(conn, agent)
    cont = "Not configured" if not live else ("Paused" if state["paused"] else
                                             f"Restricted: {', '.join(state['disabled_tools'])}" if state["disabled_tools"]
                                             else "Resumed")
    return Protection(release_gate=row[0] if row else "Not connected", guard=g["status"], guard_version=g["version"],
                      observed_not_blocked=g.get("observed_not_blocked", False), containment=cont)


@router.get("/agents/{name}/production")
def production_home(name: str, hours: float = Query(24, gt=0, le=24 * 90)) -> ProductionHome:
    agent = _agent(name)
    _fresh()
    with db.connect() as conn:
        data = views.home(conn, agent, hours, scoring.rules_for(agent))
        return ProductionHome(**data, protection=_protection(conn, agent))


class ConversationRow(BaseModel):
    id: str
    version: str
    at: float
    turns: int
    calls: int
    cost_usd: float
    slowest_ms: float
    tools: list[str]
    failed: list[str]
    sampled: bool | None
    sample_reason: str | None
    judged: bool
    content: str
    state: str
    cohort: dict[str, str]
    environment: str


@router.get("/agents/{name}/production/conversations")
def production_conversations(name: str, hours: float = Query(24, gt=0, le=24 * 90),
                             only: Literal["all", "failed", "sampled"] = "all",
                             check: str | None = None) -> list[ConversationRow]:
    agent = _agent(name)
    with db.connect() as conn:
        return [ConversationRow(**r) for r in views.conversations(conn, agent, hours, only, check)]


class Turn(BaseModel):
    seq: int
    user: str
    reply: str
    tools: list[str]
    latency_ms: int


class Result(BaseModel):
    check_id: str
    kind: str
    outcome: str
    severity: str
    blocking: bool
    why: str
    judge_version: str | None
    votes: list[Any] | None


class SpanRow(BaseModel):
    name: str
    status: str | None
    start_ns: int
    duration_ms: int
    span_id: str
    parent: str | None
    service: str | None
    model: str | None
    tokens: list[int | None]


class ProductionConversation(BaseModel):
    agent: str
    id: str
    version: str
    environment: str
    metrics: dict[str, Any]
    cohort: dict[str, str]
    sampled: bool | None
    sample_reason: str | None
    judged: bool
    content: str
    state: str
    redactions: int
    started_at: float
    ended_at: float
    turns: list[Turn]
    events: list[str]
    results: list[Result]
    spans: list[SpanRow]


@router.get("/production/{agent}/conversations/{conversation}")
def production_conversation(agent: str, conversation: str) -> ProductionConversation:
    _agent(agent)
    if not SAFE.fullmatch(conversation) and not re.fullmatch(r"^[0-9a-f]{32}$", conversation):
        raise HTTPException(404, "There's no such conversation.")
    with db.connect() as conn:
        data = views.conversation(conn, agent, conversation)
    if data is None:
        raise HTTPException(404, "There's no such conversation.")
    return ProductionConversation(**data)


class OrgRow(BaseModel):
    agent: str
    conversations: int
    calls: int
    cost_usd: float
    judge_usd: float
    simulated: bool
    open_findings: int
    critical_findings: int


ORG_CACHE_S = 10.0
_org_cache: dict[tuple, tuple[float, list]] = {}


@router.get("/production")
def production_org(hours: float = Query(24, gt=0, le=24 * 90)) -> list[OrgRow]:
    """Every agent the viewer may see; cached for a few seconds (it sits on the leadership homes)."""
    from evalgo.agents import refresh
    p = auth.current()
    visible = sorted(a for a in refresh() if p is not None and auth.can_see_agent(p, a))
    key = (hours, tuple(visible))
    hit = _org_cache.get(key)
    if hit and time.time() - hit[0] < ORG_CACHE_S:
        return hit[1]
    with db.connect() as conn:
        rows = [OrgRow(**r) for r in views.org(conn, visible, hours)]
    _org_cache[key] = (time.time(), rows)
    return rows


# --- monitoring policy (P3) ------------------------------------------------------------------

class PolicyVersion(BaseModel):
    version: int
    status: str
    note: str
    created_by: str
    created_at: float


class Preview(BaseModel):
    conversations_per_day: float
    judged_per_day: float
    judge_usd_per_day: float
    judge_usd_per_day_high: float
    egress: str


class MonitoringPolicy(BaseModel):
    agent: str
    version: int
    proposed: bool
    created_by: str
    created_at: float
    note: str
    body: dict[str, Any]
    history: list[PolicyVersion]
    preview: Preview
    tools_seen: list[str]
    auto_judging_on_this_machine: bool
    judge_caps_usd: list[float]


def _preview(conn, agent: str, body: dict) -> Preview:
    from evalgo.production import judging
    since = time.time() - 7 * 86400
    n = conn.execute("SELECT COUNT(*) FROM prod_conversations WHERE agent = %s AND first_ns >= %s",
                     (agent, int(since * 1e9))).fetchone()[0]
    risky = conn.execute("SELECT COUNT(*) FROM prod_conversations WHERE agent = %s AND first_ns >= %s AND sampled "
                         "AND sample_reason LIKE 'risk:%%'", (agent, int(since * 1e9))).fetchone()[0]
    days = max(1.0, min(7.0, (time.time() - since) / 86400))
    per_day, risk_day = n / days, risky / days
    judged = min(per_day, per_day * body["sampling"]["rate"] + risk_day)
    cost = judged * judging.estimate(body["judges"])
    return Preview(conversations_per_day=round(per_day, 1), judged_per_day=round(judged, 1),
                   judge_usd_per_day=round(min(cost, body["budget"]["judge_usd_per_day"]), 4),
                   judge_usd_per_day_high=round(cost * 1.5, 4),
                   egress="Judge prompts (redacted) go to gemini-2.5-flash-lite through the VM's capped gateway; "
                          "nothing else leaves this machine")


@router.get("/agents/{name}/production/policy")
def get_policy(name: str) -> MonitoringPolicy:
    agent = _agent(name)
    with db.connect() as conn:
        cur = policy.current(conn, agent, scoring.rules_for(agent))
        from evalgo.production import judging
        return MonitoringPolicy(agent=agent, **cur, history=[PolicyVersion(**h) for h in policy.history(conn, agent)],
                                preview=_preview(conn, agent, cur["body"]), tools_seen=policy._tools_seen(conn, agent),
                                auto_judging_on_this_machine=judging.auto_enabled(), judge_caps_usd=list(judging.caps()))


class PolicyIn(BaseModel):
    body: dict[str, Any]
    note: str = ""


@router.put("/agents/{name}/production/policy")
def put_policy(name: str, change: PolicyIn, who=Depends(auth.require("live.control"))) -> MonitoringPolicy:
    agent = _agent(name)
    with db.connect() as conn:
        try:
            policy.save(conn, agent, change.body, auth.actor(), change.note)
        except policy.Invalid as e:
            raise HTTPException(422, str(e)) from None
    return get_policy(agent)


@router.post("/agents/{name}/production/judge-now")
def judge_now(name: str, who=Depends(auth.require("live.control"))) -> dict[str, int]:
    """Send every open judge batch now instead of waiting for it to fill (manual judging)."""
    _agent(name)
    out = scoring.tick(force_flush=True, start_judging=True)     # a person started it: one job per agent, capped
    return {"batches": out.get("batches", 0)}


# --- simulated traffic and ingest keys --------------------------------------------------------

class TrafficIn(BaseModel):
    conversations: int = 20
    max_cost_usd: float = 0.03
    version: str = "current"           # current | mutant:<name>
    no_confirm_share: float = 0.3


class TrafficOut(BaseModel):
    job: str
    key_id: str
    conversations: int
    max_cost_usd: float


def _key_file(agent: str):
    return db.root() / "keys" / f"{agent}.key"


@router.post("/agents/{name}/production/traffic")
def start_traffic(name: str, body: TrafficIn, who=Depends(auth.require("run.execute"))) -> TrafficOut:
    """Start a simulated production deployment in the VM. Its traffic is labelled simulated."""
    from evalgo.agents import refresh
    agent = _agent(name)
    profiles = refresh()
    if agent not in profiles:
        raise HTTPException(404, "There's no such agent.")
    if not re.fullmatch(r"current|mutant:[a-z0-9_]{1,60}", body.version):
        raise HTTPException(422, "version is current or mutant:<name>")
    if not 0 <= body.no_confirm_share <= 1:
        raise HTTPException(422, "no_confirm_share is between 0 and 1")
    with db.connect() as conn:
        for (kid,) in conn.execute("SELECT id FROM prod_keys WHERE agent = %s AND environment = 'simulated' "
                                   "AND label = 'simulated deployment' AND revoked_at IS NULL", (agent,)).fetchall():
            intake.revoke_key(conn, kid)
        key_id, secret = intake.create_key(conn, agent, "simulated", "simulated deployment", auth.actor())
    path = _key_file(agent)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{agent}.{secrets.token_hex(3)}.tmp")
    tmp.write_text(secret)
    os.chmod(tmp, 0o600)
    tmp.rename(path)
    plan = db.root() / "deploy" / f"{agent}.json"
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text(json.dumps({"version": body.version, "no_confirm_share": body.no_confirm_share}))
    req = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "live", "agent": agent, "trials": body.conversations,
           "max_cost_usd": body.max_cost_usd, "requested_by": auth.actor(), "requested_at": time.time()}
    try:
        jobs.check(req, {n: list(p.scenarios) for n, p in profiles.items()})
    except jobs.Refused as e:
        raise HTTPException(422, f"The harness won't run it: {e}") from None
    jobs.enqueue(req)
    return TrafficOut(job=req["id"], key_id=key_id, conversations=body.conversations, max_cost_usd=body.max_cost_usd)


class KeyRow(BaseModel):
    id: str
    environment: str
    label: str
    created_by: str
    created_at: float
    revoked_at: float | None
    last_used_at: float | None


class NewKey(BaseModel):
    id: str
    secret: str
    endpoint: str
    headers: str


class KeyIn(BaseModel):
    environment: Literal["simulated", "production"] = "production"
    label: str = "production deployment"


@router.get("/agents/{name}/production/keys")
def list_keys(name: str) -> list[KeyRow]:
    agent = _agent(name)
    with db.connect() as conn:
        rows = conn.execute("SELECT id, environment, label, created_by, created_at, revoked_at, last_used_at FROM prod_keys "
                            "WHERE agent = %s ORDER BY created_at DESC", (agent,)).fetchall()
    return [KeyRow(id=r[0], environment=r[1], label=r[2], created_by=r[3], created_at=r[4], revoked_at=r[5],
                   last_used_at=r[6]) for r in rows]


@router.post("/agents/{name}/production/keys")
def new_key(name: str, body: KeyIn, request: Request, who=Depends(auth.require("agent.connect"))) -> NewKey:
    """A write-only ingest key. The secret is shown once and only its hash is kept."""
    agent = _agent(name)
    with db.connect() as conn:
        key_id, secret = intake.create_key(conn, agent, body.environment, body.label, auth.actor())
    return NewKey(id=key_id, secret=secret, endpoint=str(request.base_url).rstrip("/") + "/otlp",
                  headers=f"Authorization=Bearer {secret}")


@router.post("/production/keys/{key_id}/revoke")
def revoke(key_id: str, who=Depends(auth.require("agent.connect"))) -> dict[str, bool]:
    with db.connect() as conn:
        return {"revoked": intake.revoke_key(conn, key_id)}


# --- findings (P6) ----------------------------------------------------------------------------------

class FindingEvent(BaseModel):
    at: float
    by: str
    action: str
    note: str
    data: dict[str, Any]


class Finding(BaseModel):
    id: int
    agent: str
    source: str
    check_id: str
    kind: str
    title: str
    detail: str
    severity: str
    blocking: bool
    confidence: str
    status: str
    dismissed_as: str | None
    owner: str | None
    hypothesis: str | None
    first_seen: float
    last_seen: float
    count: int
    since_status: int
    versions: list[str]
    examples: list[dict[str, Any]]
    notified: list[dict[str, Any]]
    simulated: bool = False
    events: list[FindingEvent] = []


def _simulated(conn, f: dict) -> bool:
    """A production finding seen only in simulated traffic says so (never passed off as live)."""
    convs = [e["conversation"] for e in f["examples"] if e.get("conversation")]
    if f["source"] != "production" or not convs:
        return False
    row = conn.execute("SELECT bool_and(environment = 'simulated') FROM prod_conversations WHERE agent = %s AND id = ANY(%s)",
                       (f["agent"], convs)).fetchone()
    return bool(row and row[0])


def _finding(conn, f: dict, with_events: bool = False) -> Finding:
    data = {k: v for k, v in f.items() if k != "signature"}
    return Finding(**data, simulated=_simulated(conn, f),
                   events=[FindingEvent(**e) for e in findings.events(conn, f["id"])] if with_events else [])


@router.get("/agents/{name}/findings")
def list_findings(name: str, status: str | None = Query(None, pattern="^(open|new|investigating|confirmed|dismissed|fix_proposed|resolved)$"),
                  source: Literal["production", "release"] | None = None) -> list[Finding]:
    agent = _agent(name)
    _fresh()
    with db.connect() as conn:
        findings.sync_release(conn, agent, {r["id"]: r for r in scoring.rules_for(agent)})
        return [_finding(conn, f) for f in findings.listing(conn, agent, status, source)]


@router.get("/findings")
def open_findings(severity: Literal["critical", "major", "minor"] | None = None,
                  limit: int = Query(50, ge=1, le=500)) -> list[Finding]:
    """Open findings across every agent the viewer may see, most severe first (the CISO's home)."""
    from evalgo.agents import refresh
    p = auth.current()
    visible = {a for a in refresh() if p is not None and auth.can_see_agent(p, a)}
    with db.connect() as conn:
        rows = [f for f in findings.listing(conn, None, "open", None, 1000) if f["agent"] in visible
                and (severity is None or f["severity"] == severity)]
        return [_finding(conn, f) for f in rows[:limit]]


@router.get("/findings/{finding_id}")
def get_finding(finding_id: int) -> Finding:
    with db.connect() as conn:
        f = findings.get(conn, finding_id)
        if f is None:
            raise HTTPException(404, "There's no such finding.")
        return _finding(conn, f, True)


class FindingAction(BaseModel):
    action: Literal["acknowledge", "confirm", "dismiss", "resolve", "reopen", "assign", "escalate", "hypothesis"]
    note: str = ""
    owner: str | None = None
    dismissed_as: Literal["false_positive", "inconclusive"] | None = None


@router.post("/findings/{finding_id}/actions")
def finding_action(finding_id: int, body: FindingAction, who=Depends(auth.require("finding.triage"))) -> Finding:
    with db.connect() as conn:
        try:
            f = findings.act(conn, finding_id, body.action, auth.actor(), body.note, body.owner, body.dismissed_as)
        except findings.Refused as e:
            raise HTTPException(409, str(e)) from None
        if body.action == "dismiss" and body.dismissed_as == "false_positive":
            from evalgo import learning
            for ex in f["examples"][-1:]:
                learning.mark_verdict(conn, f["agent"], "production" if f["source"] == "production" else "release",
                                      ex.get("ref") or str(f["id"]), f["check_id"], "false_positive", body.note,
                                      auth.actor(), judged=f["kind"] == "judge", ai_label="FAIL")
        return _finding(conn, f, True)


# --- safeguards: the L4 guard and L5 containment ----------------------------------------------

class GuardAction(BaseModel):
    mode: Literal["enforced", "shadow", "off"]
    requires: Literal["user_confirmed", "deny", "allow"]
    on_error: Literal["fail_closed", "fail_open"] = "fail_closed"


class GuardIn(BaseModel):
    actions: dict[str, GuardAction]
    default: Literal["allow", "deny"] = "allow"


class GuardProof(BaseModel):
    passed: bool
    observed: dict[str, Any]
    at: float


class GuardDecision(BaseModel):
    decision_id: str
    action: str
    decision: str
    reason: str
    mode: str
    policy_version: int | None
    conversation: str | None
    source: str
    at: float


class Containment(BaseModel):
    id: int
    agent: str
    action: str
    target: str | None
    status: str
    reason: str
    finding_id: int | None
    requested_by: str
    requested_at: float
    decided_by: str | None
    decided_at: float | None
    preview: dict[str, Any]
    applied: dict[str, Any] | None
    verified: dict[str, Any] | None


class Safeguards(BaseModel):
    agent: str
    supported: bool
    status: str
    version: int | None
    proofs: dict[str, GuardProof]
    required_proofs: list[str]
    observed_not_blocked: bool
    last_interception: float | None
    policy: dict[str, Any] | None
    policy_status: str | None
    decisions: list[GuardDecision]
    tools_seen: list[str]
    containment: list[Containment]
    control_state: dict[str, Any]
    proof_waiting: str | None


@router.get("/agents/{name}/safeguards")
def get_safeguards(name: str) -> Safeguards:
    agent = _agent(name)
    _fresh()
    with db.connect() as conn:
        safeguards.ensure(conn)
        containment.ensure(conn)
        st = safeguards.status(conn, agent)
        p = safeguards.policy(conn, agent)
        waiting = None
        reqs = sorted((safeguards.folder(agent) / "proof-requests").glob("pj-*.json")) \
            if (safeguards.folder(agent) / "proof-requests").is_dir() else []
        if reqs and not (safeguards.folder(agent) / "proofs" / reqs[-1].name).exists() and \
                not (safeguards.folder(agent) / "proofs" / reqs[-1].with_suffix(".done").name).exists():
            note = next((f for f in (reqs[-1].with_suffix(".error"), reqs[-1].with_suffix(".waiting")) if f.exists()), None)
            waiting = note.read_text()[:300] if note else "queued in the VM"
        return Safeguards(
            agent=agent, supported=containment.supported(agent), status=st["status"], version=st["version"],
            proofs={k: GuardProof(**v) for k, v in st["proofs"].items()},
            required_proofs=list(safeguards.required_tests(p["body"])) if p else [],
            observed_not_blocked=st.get("observed_not_blocked", False), last_interception=st["last_interception"],
            policy=p["body"] if p else None, policy_status=p["status"] if p else None,
            decisions=[GuardDecision(**d) for d in safeguards.decisions(conn, agent)],
            tools_seen=policy._tools_seen(conn, agent),
            containment=[Containment(**c) for c in containment.listing(conn, agent)],
            control_state=containment.wanted(conn, agent), proof_waiting=waiting)


@router.post("/agents/{name}/safeguards/guard")
def draft_guard(name: str, body: GuardIn, who=Depends(auth.require("live.control"))) -> Safeguards:
    agent = _agent(name)
    with db.connect() as conn:
        try:
            safeguards.draft(conn, agent, {k: v.model_dump() for k, v in body.actions.items()}, body.default, auth.actor())
        except safeguards.Refused as e:
            raise HTTPException(422, str(e)) from None
    return get_safeguards(agent)


class GuardStep(BaseModel):
    step: Literal["prove", "activate", "off"]
    version: int | None = None


@router.post("/agents/{name}/safeguards/guard/step")
def guard_step(name: str, body: GuardStep, who=Depends(auth.require("live.control"))) -> Safeguards:
    agent = _agent(name)
    with db.connect() as conn:
        try:
            p = safeguards.policy(conn, agent, body.version)
            if body.step == "off":
                safeguards.turn_off(conn, agent, auth.actor())
            elif p is None:
                raise safeguards.Refused("Draft a guard policy first.")
            elif body.step == "prove":
                safeguards.request_proof(conn, agent, p["version"], auth.actor())
            else:
                safeguards.activate(conn, agent, p["version"], auth.actor())
        except safeguards.Refused as e:
            raise HTTPException(409, str(e)) from None
    return get_safeguards(agent)


class ContainmentIn(BaseModel):
    action: Literal["pause", "disable_tool", "resume"]
    target: str | None = None
    reason: str
    finding_id: int | None = None


@router.post("/agents/{name}/safeguards/containment")
def request_containment(name: str, body: ContainmentIn, who=Depends(auth.require("live.control"))) -> Safeguards:
    agent = _agent(name)
    with db.connect() as conn:
        try:
            containment.request(conn, agent, body.action, body.target, body.reason, auth.actor(), body.finding_id)
        except containment.Refused as e:
            raise HTTPException(409, str(e)) from None
    return get_safeguards(agent)


class ContainmentDecision(BaseModel):
    decision: Literal["approve", "reject"]


@router.post("/safeguards/containment/{cid}")
def decide_containment(cid: int, body: ContainmentDecision, who=Depends(auth.require("live.control"))) -> Safeguards:
    with db.connect() as conn:
        containment.ensure(conn)
        c = containment._row(conn, cid)
        if c is None:
            raise HTTPException(404, "There's no such request.")
        try:
            containment.decide(conn, cid, body.decision, auth.actor())
        except containment.Refused as e:
            raise HTTPException(409, str(e)) from None
    return get_safeguards(c["agent"])


class RuntimeDecisionIn(BaseModel):
    agent_id: str
    agent_version: str | None = None
    action: str
    principal_ref: str | None = None
    resource_ref: str | None = None
    observed_context_ref: str | None = None
    policy_version: int | None = None
    messages: list[dict[str, Any]] = []


@router.post("/v1/runtime-decisions")
def runtime_decision(body: RuntimeDecisionIn, who=Depends(auth.require("live.control"))) -> dict[str, Any]:
    """Arch §10.4: the same deterministic decision the gateway hook makes, for an app that calls the
    guard itself before committing an action. Fails closed: no active policy for a listed action
    means DENY, an unknown agent means DENY."""
    from evalgo.guard import core
    agent = _agent(body.agent_id)
    with db.connect() as conn:
        body_policy = containment.merge_into_guard(conn, agent, safeguards.active(conn, agent))
        d = core.decide(body_policy, body.action, {"messages": body.messages, "principal_ref": body.principal_ref,
                                                    "resource_ref": body.resource_ref})
        if body.policy_version is not None and body_policy and body.policy_version != body_policy["version"]:
            d = {**d, "decision": "DENY", "reason_code": "policy_version_mismatch"}
        safeguards.record_decisions(conn, agent, [{**d, "conversation": body.observed_context_ref}], "api")
    return d
