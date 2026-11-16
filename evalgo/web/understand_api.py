"""Understand and integrate, the app's side (journey steps 1-3; tracker C3-C6, U1-U4, U6-U10, I3, I7, I8).

Personas: engineer and PM. One endpoint per screen job:
  GET  /api/understand/{agent}/brief                 the cited brief (U2, U3, U6)
  POST /api/understand/{agent}/claims/{id}           answer one claim (U4)
  GET  /api/understand/{agent}/graph                 the static capability graph (U1, U7)
  GET|POST /api/understand/{agent}/documents         attach requirement documents (C4)
  POST /api/understand/{agent}/documents/{id}        mark one approved or not, or remove it
  GET  /api/understand/{agent}/consent               exactly what a draft reads and sends (C5)
  POST /api/understand/{agent}/draft                 agree to that plan and draft with the model
  GET  /api/understand/{agent}/mapping               source mapping (I7); POST .../mapping/{tool} confirms
  GET  /api/understand/{agent}/coverage              observed vs not observed (I8)
  GET  /api/understand/{agent}/connection            the connection's kind and limits (C6)
  POST /api/understand/{agent}/traces                import OTLP traces (C3)
  POST /api/connect/endpoint/test, /api/connect/endpoint   a black-box endpoint (C3, C6)
  GET  /api/integrate/skill                          the skill for Claude Code or Cursor (I3)
Every change needs the X-EvalGo-Token header and declares its permission (auth.require, W6);
the person recorded is auth.actor(). Nothing here writes to an agent's repository.
"""

import time
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from evalgo import auth, blackbox, brief, coverage, understand
from evalgo.agents import REPO
from evalgo.web.api import check_token

CONNECT = [Depends(auth.require("agent.connect"))]       # read an agent's source, send it to a model
BRIEF = [Depends(auth.require("brief.confirm"))]         # answer what the brief is unsure about
POLICY = [Depends(auth.require("policy.approve"))]       # mark a document as approved policy

router = APIRouter(prefix="/api")


def _guard(fn, *a, **kw):
    """Run a domain call; a refusal is a 422 with its plain reason, a missing source a 409."""
    try:
        return fn(*a, **kw)
    except (understand.Refused, blackbox.Refused) as e:
        raise HTTPException(422, str(e)) from e
    except FileNotFoundError as e:
        raise HTTPException(409, str(e)) from e


# --- shapes ----------------------------------------------------------------------------------

class BriefCitation(BaseModel):
    kind: Literal["code", "document", "readme", "manifest", "trace", "playbook", "person", "unknown"]
    file: str | None
    line: int | None
    quote: str
    verified: bool
    note: str | None = None
    why: str | None = None


class BriefClaimReview(BaseModel):
    decision: str
    note: str | None
    text: str | None
    by: str
    at: float


class BriefClaim(BaseModel):
    id: str
    section: str
    text: str
    status: Literal["verified", "inferred", "recommended", "unknown"]
    basis: Literal["approved", "implemented", "inferred", "recommended", "unknown"]
    citations: list[BriefCitation]
    impact: Literal["high", "normal"]
    question: str | None
    needs_review: bool
    review: BriefClaimReview | None = None
    review_outdated: bool = False
    original: str | None = None
    drafted: bool = False
    tool: str | None = None
    risks: list[str] | None = None
    description: str | None = None
    severity: str | None = None
    raw: str | None = None     # the drafted wording, when the plain words differ
    spec: str | None = None
    met: bool | None = None


class BriefApproval(BaseModel):
    status: Literal["draft", "confirmed", "outdated"]
    by: str | None
    at: float | None


class BriefReadiness(BaseModel):
    open: int                  # unanswered and unknown: the one "open" count every screen shows
    critical_open: int
    kept_open: int
    to_review: int


class UnderstandDocument(BaseModel):
    id: str
    origin: Literal["attached", "repository"]
    name: str
    path: str | None = None
    sha256: str
    size: int | None = None
    approved: dict | None = None


class BriefScanSummary(BaseModel):
    files_read: int | None = None
    skipped_count: int | None = None
    languages: dict[str, int] | None = None
    frameworks: list[dict] | None = None
    model_clients: list[dict] | None = None
    limitations: list[str] | None = None
    scanned_at: float | None = None
    tests: int | None = None


class AgentBrief(BaseModel):
    agent: str
    ref: str | None
    commit: str | None
    version: str
    approval: BriefApproval
    drafted: bool
    drafted_by: str | None
    counts: dict[str, int]
    sections: dict[str, str]
    readiness: BriefReadiness
    claims: list[BriefClaim]
    rejected: list[BriefClaim]
    documents: list[UnderstandDocument]
    scan: BriefScanSummary


class ClaimReviewIn(BaseModel):
    decision: Literal["confirm", "correct", "reject", "keep_open"]
    note: str | None = None
    text: str | None = None


class ClaimRecorded(BaseModel):
    by: str
    at: float


@router.get("/understand/{agent}/brief")
def get_brief(agent: str) -> AgentBrief:
    return AgentBrief(**_guard(brief.build, agent))


@router.post("/understand/{agent}/claims/{claim_id}", dependencies=BRIEF)
def answer_claim(agent: str, claim_id: str, body: ClaimReviewIn, x_evalgo_token: str | None = Header(None)) -> ClaimRecorded:
    check_token(x_evalgo_token)
    r = _guard(brief.review, agent, claim_id, body.decision, auth.actor(), note=body.note, text=body.text)
    return ClaimRecorded(by=r["by"], at=r["at"])


# --- graph (U1, U7) --------------------------------------------------------------------------

class CapabilityTool(BaseModel):
    name: str
    description: str | None
    defined_at: dict
    found_by: str
    handler: dict | None
    side_effects: list[dict]
    changes_records: bool | None
    changes_records_why: str
    risks: list[dict]
    events: list[str]
    traced: bool


class CapabilityGraph(BaseModel):
    agent: str
    commit: str | None
    languages: dict[str, int] = {}
    frameworks: list[dict] = []
    model_clients: list[dict] = []
    entry_points: list[dict] = []
    tools: list[CapabilityTool]
    prompts: list[dict] = []
    states: list[dict] = []
    config: list[dict] = []
    hardcoded_endpoints: list[dict] = []
    stores: list[dict] = []
    events: list[dict] = []
    tracing: dict = {}
    skipped: list[dict] = []
    limitations: list[str] = []
    files_read: int | None = None


@router.get("/understand/{agent}/graph")
def get_graph(agent: str) -> CapabilityGraph:
    g = _guard(brief.inputs, agent)["graph"]
    return CapabilityGraph(**{**g, "agent": agent, "commit": g.get("commit")})


# --- documents (C4) --------------------------------------------------------------------------

def _profile(agent: str):
    from evalgo.agents import refresh
    return refresh().get(agent)


def _docs(agent: str) -> list[UnderstandDocument]:
    return [UnderstandDocument(**{k: v for k, v in d.items() if k != "text" and k in UnderstandDocument.model_fields})
            for d in _guard(understand.documents, agent, _profile(agent))]


@router.get("/understand/{agent}/documents")
def list_documents(agent: str) -> list[UnderstandDocument]:
    return _docs(agent)


class RequirementDocIn(BaseModel):
    name: str = Field(max_length=80)
    text: str = Field(max_length=understand.MAX_DOC_BYTES)
    approved: bool = False


@router.post("/understand/{agent}/documents", dependencies=CONNECT)
def attach_document(agent: str, body: RequirementDocIn, x_evalgo_token: str | None = Header(None)) -> list[UnderstandDocument]:
    """A requirement document as text (the browser reads the file). Markdown or plain text."""
    check_token(x_evalgo_token)
    _guard(understand.folder, agent)   # a valid name: documents can come before the connection finishes
    if body.approved:   # attaching as approved policy is a policy approval too
        auth.check("policy.approve", agent)
    _guard(understand.attach, agent, body.name, body.text.encode(), body.approved, auth.actor())
    return _docs(agent)


class RequirementDocChange(BaseModel):
    approved: bool | None = None
    remove: bool = False


@router.post("/understand/{agent}/documents/{doc_id}", dependencies=CONNECT)
def change_document(agent: str, doc_id: str, body: RequirementDocChange, x_evalgo_token: str | None = Header(None)) -> list[UnderstandDocument]:
    check_token(x_evalgo_token)
    if body.remove:
        _guard(understand.remove, agent, doc_id)
    elif body.approved is not None:
        auth.check("policy.approve", agent)
        _guard(understand.approve, agent, doc_id, body.approved, auth.actor(), _profile(agent))
    return _docs(agent)


# --- consent and drafting (C5) -----------------------------------------------------------

class ConsentSentPart(BaseModel):
    name: str
    chars: int


class ConsentDocument(BaseModel):
    id: str
    name: str
    approved: bool


class ConsentPlan(BaseModel):
    agent: str
    commit: str
    ref: str
    hash: str
    destination: dict
    sent: list[ConsentSentPart]
    sent_chars: int
    read_files: int
    skipped: list[dict]
    documents: list[ConsentDocument]
    consented: ClaimRecorded | None
    budget_left_usd: float | None


def _plan(agent: str) -> dict:
    from evalgo.discover import plan
    if _profile(agent) is None:
        raise HTTPException(409, "This agent has no code EvalGo can read, so there's nothing to draft from.")
    return _guard(plan, agent)


@router.get("/understand/{agent}/consent")
def consent_plan(agent: str) -> ConsentPlan:
    p = _plan(agent)
    c = understand.consented(agent, p["hash"])
    from evalgo import jobs
    ledger = jobs.ledger_snapshot() or {}
    return ConsentPlan(**p, consented=ClaimRecorded(by=c["by"], at=c["at"]) if c else None,
                      budget_left_usd=ledger.get("left_usd"))


class ConsentDraftIn(BaseModel):
    plan: str


@router.post("/understand/{agent}/draft", dependencies=CONNECT)
def agree_and_draft(agent: str, body: ConsentDraftIn, x_evalgo_token: str | None = Header(None)):
    """Record the consent for exactly the plan the person saw, then queue the draft. If the
    plan changed in between (a new commit, a new document), nothing is recorded or sent."""
    check_token(x_evalgo_token)
    from evalgo import jobs
    from evalgo.web.jobs_api import _out, registry
    p = _plan(agent)
    if body.plan != p["hash"]:
        raise HTTPException(409, "What EvalGo would send changed since you looked. Review it again.")
    _guard(understand.record_consent, agent, p["hash"], auth.actor(),
           {"commit": p["commit"], "sent": p["sent"], "destination": p["destination"]})
    req = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "discover", "agent": agent,
           "requested_by": auth.actor(), "requested_at": time.time()}
    try:
        jobs.check(req, registry())
    except jobs.Refused as e:
        raise HTTPException(422, str(e)) from e
    jobs.enqueue(req)
    return _out(jobs.read(req["id"]))


# --- source mapping (I7) and coverage (I8) --------------------------------------------------

class SourceMappingRow(BaseModel):
    tool: str
    code: dict
    defined_at: dict
    suggested: str
    capability: str
    changes_records: bool | None
    events: list[str]
    events_declared: list[str]
    confirmed: dict | None


class SourceMappingEvent(BaseModel):
    name: str
    when: str | None
    found_at: dict | None
    status: str


class SourceMapping(BaseModel):
    rows: list[SourceMappingRow]
    events: list[SourceMappingEvent]
    manifest: str | None
    confirmed: int
    total: int


@router.get("/understand/{agent}/mapping")
def get_mapping(agent: str) -> SourceMapping:
    return SourceMapping(**coverage.mapping(agent, _guard(brief.inputs, agent)["graph"]))


class SourceMappingIn(BaseModel):
    capability: str


@router.post("/understand/{agent}/mapping/{tool}", dependencies=CONNECT)
def confirm_mapping(agent: str, tool: str, body: SourceMappingIn, x_evalgo_token: str | None = Header(None)) -> SourceMapping:
    check_token(x_evalgo_token)
    graph = _guard(brief.inputs, agent)["graph"]
    _guard(coverage.confirm, agent, graph, tool, body.capability, auth.actor())
    return SourceMapping(**coverage.mapping(agent, graph))


class ObservedCoverageRow(BaseModel):
    tool: str
    changes_records: bool | None
    code: dict | None
    rules: list[str]
    count: int | None = None
    where: list[str] | None = None
    via: list[str] | None = None
    why: str | None = None


class ObservedCoverageEvent(BaseModel):
    event: str
    declared: bool
    rules: list[str]
    seen: int
    status: str


class ObservedCoverage(BaseModel):
    observed: list[ObservedCoverageRow]
    not_observed: list[ObservedCoverageRow]
    unavailable: list[ObservedCoverageRow]
    required_missing: list[ObservedCoverageRow]
    events: list[ObservedCoverageEvent]
    seen_not_in_code: list[ObservedCoverageRow]
    runs_read: int
    tools_in_code: int
    observed_share: str
    black_box: bool
    traces: bool


@router.get("/understand/{agent}/coverage")
def get_coverage(agent: str) -> ObservedCoverage:
    src = _guard(brief.inputs, agent)
    pkg = brief._draft(agent) or {}
    gating = understand.read_json(REPO / "packages" / agent / "package.json", {}) if src["profile"] else {}
    rules = (gating.get("rules") or []) + (pkg.get("rules") or [])
    kind = (src["connection"] or {}).get("kind") if src["profile"] is None else None
    r = coverage.report(agent, src["graph"], rules, brief._verify(agent), black_box=kind == "endpoint",
                        traces_show_tools=kind in ("traces", "managed"))
    extra = [{"tool": x["tool"], "changes_records": None, "code": None, "rules": [], **{k: x[k] for k in ("count", "where", "via")}}
             for x in r["seen_not_in_code"]]
    return ObservedCoverage(**r["groups"], events=r["events"], seen_not_in_code=extra,
                       **{k: r[k] for k in ("runs_read", "tools_in_code", "observed_share", "traces")},
                       black_box=src["profile"] is None)


# --- connections without a repository (C3) and their limits (C6) ---------------------------

class BlackBoxChat(BaseModel):
    path: str = "/chat"
    message_field: str = "message"
    reply_field: str = "reply"
    session_field: str | None = "conversation_id"


class BlackBoxEndpointIn(BaseModel):
    name: str
    title: str
    url: str
    health: str | None = "/health"
    chat: BlackBoxChat = BlackBoxChat()
    user_header: str | None = None
    test_data_only: bool = False


class ConnectionTestStep(BaseModel):
    step: str
    ok: bool
    detail: str


class ConnectionTest(BaseModel):
    ok: bool
    steps: list[ConnectionTestStep]
    seconds: float
    limitations: list[str]
    limits: list[dict] = []
    tested_at: float


class ConnectionLimit(BaseModel):
    label: str
    detail: str


class AgentConnection(BaseModel):
    agent: str
    kind: str
    platform: str | None = None
    title: str | None = None
    limitations: list[str]
    limits: list[ConnectionLimit] = []
    test: ConnectionTest | None = None
    coverage: str | None = None
    connected_at: float | None = None
    traces: list[dict] = []


def _spec(body: BlackBoxEndpointIn) -> dict:
    return {**body.model_dump(), "chat": body.chat.model_dump()}


@router.post("/connect/endpoint/test", dependencies=CONNECT)
def test_endpoint(body: BlackBoxEndpointIn, x_evalgo_token: str | None = Header(None)) -> ConnectionTest:
    check_token(x_evalgo_token)
    return ConnectionTest(**_guard(blackbox.test, _spec(body)))


@router.post("/connect/endpoint", dependencies=CONNECT)
def connect_endpoint(body: BlackBoxEndpointIn, x_evalgo_token: str | None = Header(None)) -> AgentConnection:
    """Test again and, if it passes, keep the connection. The agent appears with a black-box label."""
    check_token(x_evalgo_token)
    if _profile(body.name) is not None or blackbox.connection(body.name):
        raise HTTPException(422, f"“{body.name}” is already connected; choose another name")
    result = _guard(blackbox.test, _spec(body))
    rec = _guard(blackbox.save, _spec(body), result, auth.actor())
    _list_agent(rec["name"], rec["title"])
    return connection(rec["name"])


def _list_agent(name: str, title: str) -> None:
    from evalgo import store
    try:
        with store.connect() as conn:
            conn.execute("INSERT INTO agents (name, title, created_at) VALUES (%s, %s, %s) ON CONFLICT (name) DO NOTHING",
                         (name, title, time.time()))
    except Exception:  # noqa: BLE001 - the connection is kept either way; the list catches up on the next ingest
        pass


class TraceImportIn(BaseModel):
    name: str = Field(max_length=80)
    content: str = Field(max_length=blackbox.MAX_TRACE_BYTES)
    title: str | None = Field(None, max_length=120)


@router.post("/understand/{agent}/traces", dependencies=CONNECT)
def import_traces(agent: str, body: TraceImportIn, x_evalgo_token: str | None = Header(None)) -> AgentConnection:
    """OTLP JSON exported from the agent's own deployment. For a new name with a description,
    this connects a traces-only agent."""
    check_token(x_evalgo_token)
    _guard(understand.folder, agent)
    title = (body.title or "").strip()
    if _profile(agent) is None and blackbox.connection(agent) is None and not title:
        raise HTTPException(422, "a new traces-only agent needs a one-line description")
    _guard(blackbox.import_traces, agent, body.name, body.content.encode(), auth.actor(), title or None)
    if _profile(agent) is None and title:
        _list_agent(agent, title)
    return connection(agent)


class PlatformIn(BaseModel):
    name: str
    title: str = Field(max_length=120)
    platform: Literal["aws-bedrock", "azure-foundry"]
    definition: dict


class PlatformTracesIn(BaseModel):
    platform: Literal["aws-bedrock", "azure-foundry"]
    document: dict


@router.post("/connect/platform", dependencies=CONNECT)
def connect_platform(body: PlatformIn, x_evalgo_token: str | None = Header(None)) -> AgentConnection:
    """A console-built agent from its exported definition (U9). Not verified against a live cloud."""
    check_token(x_evalgo_token)
    if _profile(body.name) is not None or blackbox.connection(body.name):
        raise HTTPException(422, f"“{body.name}” is already connected; choose another name")
    rec = _guard(blackbox.connect_managed, body.name, body.title.strip(), body.platform, body.definition, auth.actor())
    _list_agent(rec["name"], rec["title"])
    return connection(rec["name"])


@router.post("/understand/{agent}/platform-traces", dependencies=CONNECT)
def import_platform_traces(agent: str, body: PlatformTracesIn, x_evalgo_token: str | None = Header(None)) -> AgentConnection:
    check_token(x_evalgo_token)
    conn = blackbox.connection(agent)
    if not conn or conn.get("kind") != "managed":
        raise HTTPException(404, f"“{agent}” isn't a managed-platform agent")
    _guard(blackbox.platform_traces, agent, body.platform, body.document, auth.actor())
    return connection(agent)


@router.get("/understand/{agent}/connection")
def connection(agent: str) -> AgentConnection:
    conn = blackbox.connection(agent)
    prof = _profile(agent)
    if conn is None and prof is None:
        raise HTTPException(404, f"There's no agent called “{agent}”.")
    lim = blackbox.limits_for(prof, conn if prof is None else None)
    traces = [{k: t.get(k) for k in ("id", "name", "spans", "traces", "tools", "events", "leaks", "imported_at")}
              for t in blackbox.imported(agent)]
    return AgentConnection(agent=agent, kind=lim["kind"], platform=(conn or {}).get("platform_label") if prof is None else None,
                           title=(conn or {}).get("title") or (prof.title if prof else None),
                         limitations=lim["limitations"], limits=blackbox.labelled(lim["limitations"]), test=(conn or {}).get("test") if prof is None else None,
                         coverage=(conn or {}).get("coverage") if prof is None else None,
                         connected_at=(conn or {}).get("connected_at"), traces=traces)


# --- the skill (I3) ----------------------------------------------------------------------

SKILLS = REPO / "skills"


class IntegrationSkill(BaseModel):
    assistant: Literal["claude-code", "cursor", "other"]
    install_path: str
    content: str
    command: str
    note: str


@router.get("/integrate/skill")
def get_skill(assistant: Literal["claude-code", "cursor", "other"] = "claude-code") -> IntegrationSkill:
    """The same Agent Skill serves Claude Code and Cursor (both read SKILL.md folders); any other
    assistant gets it as a plain prompt."""
    path = SKILLS / "evalgo-integrate" / "SKILL.md"
    try:
        content = path.read_text()
    except OSError:
        raise HTTPException(404, "The skill isn't packaged with this app.") from None
    where = {"claude-code": ".claude/skills/evalgo-integrate/SKILL.md", "cursor": ".cursor/skills/evalgo-integrate/SKILL.md",
             "other": "paste it into your assistant"}[assistant]
    return IntegrationSkill(assistant=assistant, install_path=where, content=content,
                    command="evalgo init --assistant " + ("cursor" if assistant == "cursor" else "claude-code"),
                    note="Run /evalgo-integrate in your assistant, then evalgo verify.")


# --- optional OTel fan-out (I10) ----------------------------------------------------------

class FanoutDestination(BaseModel):
    key: str
    label: str
    endpoint: str | None
    headers: dict[str, str]


class FanoutConfig(BaseModel):
    destination: str
    config: str
    destinations: list[FanoutDestination]


@router.get("/integrate/fanout")
def fanout_config(destination: Literal["langfuse", "langsmith", "datadog", "otlp"] = "langfuse", endpoint: str | None = None,
                  exporter_type: Literal["otlp_http", "otlphttp"] = "otlp_http") -> FanoutConfig:
    """A collector config that sends the same traces to EvalGo and to the team's trace tool. EvalGo
    stores nothing and sends nothing here: the team runs the collector."""
    from evalgo import fanout
    try:
        cfg = fanout.collector_config(destination, endpoint, exporter_type=exporter_type)
    except fanout.Invalid as e:
        raise HTTPException(422, str(e)) from e
    return FanoutConfig(destination=destination, config=fanout.render(cfg, destination),
                        destinations=[FanoutDestination(key=k, **v) for k, v in fanout.PRESETS.items()])
