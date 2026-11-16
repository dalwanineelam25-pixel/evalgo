"""Library and plan endpoints (W3): the six object types, adoption, the assembled plan,
check cards, drafts from an MD file or a chat message, exceptions and publishing.

Every change needs the page token (checked app-wide by auth.enforce) and an action from
evalgo/auth.py; the name recorded is the signed-in person's (auth.actor()).
"""

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from evalgo import auth, authoring, library
from packages import standards

router = APIRouter(prefix="/api")


def act(action: str, fallback: str):
    """auth.require(action), or the fallback while W6 hasn't added the action yet."""
    return auth.require(action if action in auth.ACTIONS else fallback)


DRAFT = act("check.draft", "policy.approve")
ADOPT = act("plan.adopt", "policy.approve")


def _run(fn, *args):
    try:
        return fn(*args)
    except library.Refused as e:
        raise HTTPException(422, str(e)) from None
    except ValueError as e:
        raise HTTPException(404, str(e)) from None


# --- shapes ---------------------------------------------------------------------------

class CheckTrust(BaseModel):
    ok: bool
    why: str


class CheckEnforced(BaseModel):
    state: Literal["enforced", "decided", "shadow", "broken", "excused"]
    plain: str


class LibCheckCard(BaseModel):
    id: str
    statement: str
    severity: str | None
    layer: str
    origin: dict | None
    required: bool
    set_by: str
    source: str | None
    how: str
    how_text: str
    blocks: bool
    blocking: str
    trusted: CheckTrust
    tested_by: list[str]
    untested: bool
    enforced: CheckEnforced
    when: list[str]
    exception: dict | None
    draft: bool
    draft_id: int | None
    waivable: bool
    version: str


class LibPlanLayer(BaseModel):
    kind: str
    id: str
    version: str
    title: str
    required: bool
    why: str
    owner: str | None
    checks: list[LibCheckCard]


class LibProposal(BaseModel):
    kind: str
    id: str
    version: str
    title: str
    required: bool
    why: str
    current: str | None
    label: str
    enforce_from: float | None


class LibPlanCounts(BaseModel):
    checks: int
    blocking: int
    drafts: int


class LibPlan(BaseModel):
    agent: str
    package_id: str
    version: str
    valid: bool
    problem: str | None
    layers: list[LibPlanLayer]
    agent_checks: list[LibCheckCard]
    drafts: list[LibCheckCard]
    exceptions: list[dict]
    proposals: list[LibProposal]
    counts: LibPlanCounts


class LibVersionRow(BaseModel):
    version: str
    status: str
    published_at: float | None
    published_by: str | None
    changelog: str


class LibAdoption(BaseModel):
    agent: str
    version: str


class LibCatalogItem(BaseModel):
    kind: str
    id: str
    title: str
    owner: str
    required: bool
    applies_to: dict
    latest: str | None
    drafts: list[dict]
    versions: list[LibVersionRow]
    checks: int
    scenarios: int
    used_by: list[LibAdoption]
    not_on_latest: list[str]
    not_adopted: list[str]
    exceptions: int
    updated_at: float
    trusted: dict | None
    binding_from: float | None = None


class LibEvaluatorKind(BaseModel):
    kind: str
    title: str
    examples: str
    cost: str
    gate: str
    how: str


class LibObjectDetail(BaseModel):
    object: dict
    sha256: str
    validation: dict | None


class LibAdoptIn(BaseModel):
    kind: str
    id: str
    version: str
    params: dict[str, Any] | None = None


class LibRuleIn(BaseModel):
    rule: str


class LibExceptionIn(BaseModel):
    rule: str
    reason: str = Field(max_length=1000)
    days: int


class LibInboxItemOut(BaseModel):
    inbox_item: int


class LibDraftIn(BaseModel):
    text: str = Field(max_length=60000)
    source_kind: Literal["md", "chat"]
    source_name: str = Field("", max_length=200)


class LibDraftOut(BaseModel):
    id: int
    rule: dict
    judge: dict | None
    source_kind: str
    source: str
    interpretation: str
    status: str
    created_by: str
    created_at: float
    shadow: dict | None = None


class LibDraftDecision(BaseModel):
    decision: Literal["approved", "rejected", "edited"]
    statement: str | None = Field(None, max_length=400)
    severity: Literal["critical", "major", "minor"] | None = None


class LibSaveDraftIn(BaseModel):
    fields: dict[str, Any]
    version: str | None = None


class LibPromoteIn(BaseModel):
    agent: str
    rule: str
    kind: Literal["baseline", "capability", "domain"]
    id: str


class LibRetireIn(BaseModel):
    reason: str = Field(max_length=500)


# --- Library ---------------------------------------------------------------------------

@router.get("/library/catalog")
def catalog() -> list[LibCatalogItem]:
    return [LibCatalogItem(**c) for c in library.catalog()]


@router.get("/library/evaluators")
def evaluators() -> list[LibEvaluatorKind]:
    return [LibEvaluatorKind(**e) for e in library.evaluator_catalog()]


@router.get("/library/objects/{kind}/{oid}/{version}")
def object_detail(kind: str, oid: str, version: str) -> LibObjectDetail:
    return LibObjectDetail(**_run(library.detail, kind, oid, version))


@router.post("/library/objects/{kind}/{oid}/drafts")
def save_draft(kind: str, oid: str, body: LibSaveDraftIn, p=Depends(act("standard.publish", "policy.approve"))) -> dict:
    if kind == "judge":
        raise HTTPException(422, "judges are drafted on the judges page")
    return _run(library.save_draft, kind, oid, body.fields, p.name, body.version)


@router.post("/library/promote")
def promote(body: LibPromoteIn, p=Depends(act("standard.publish", "policy.approve"))) -> dict:
    return _run(library.promote_rule, body.agent, body.rule, body.kind, body.id, p.name)


@router.post("/library/objects/{kind}/{oid}/{version}/publish-request")
def publish_request(kind: str, oid: str, version: str,
                    p=Depends(act("standard.publish", "policy.approve"))) -> LibInboxItemOut:
    return LibInboxItemOut(inbox_item=_run(library.request_publish, kind, oid, version, p.name))


@router.post("/library/objects/{kind}/{oid}/{version}/retire")
def retire(kind: str, oid: str, version: str, body: LibRetireIn,
           p=Depends(act("standard.publish", "policy.approve"))) -> dict:
    return _run(library.retire, kind, oid, version, body.reason, p.name)


# --- an agent's plan --------------------------------------------------------------------

def _plan(name: str) -> LibPlan:
    return LibPlan(**_run(library.plan, name))


@router.get("/agents/{name}/plan")
def plan(name: str) -> LibPlan:
    return _plan(name)


@router.get("/agents/{name}/plan/impact")
def impact(name: str, kind: str, id: str, version: str) -> dict:  # noqa: A002 - the object's id
    return _run(library.impact, name, kind, id, version)


@router.post("/agents/{name}/plan/adopt")
def adopt(name: str, body: LibAdoptIn, p=Depends(ADOPT)) -> LibPlan:
    _run(library.adopt, name, body.kind, body.id, body.version, body.params, p.name)
    return _plan(name)


@router.post("/agents/{name}/plan/remove")
def remove(name: str, body: LibRuleIn, p=Depends(ADOPT)) -> LibPlan:
    _run(library.remove_check, name, body.rule, p.name)
    return _plan(name)


@router.post("/agents/{name}/plan/restore")
def restore(name: str, body: LibRuleIn, p=Depends(ADOPT)) -> LibPlan:
    _run(library.restore_check, name, body.rule, p.name)
    return _plan(name)


@router.post("/agents/{name}/plan/exceptions")
def ask_exception(name: str, body: LibExceptionIn, p=Depends(auth.require("waiver.request"))) -> LibInboxItemOut:
    return LibInboxItemOut(inbox_item=_run(library.request_exception, name, body.rule, body.reason, body.days, p.name))


@router.get("/agents/{name}/checks")
def checks(name: str) -> list[LibCheckCard]:
    return [LibCheckCard(**c) for c in _run(library.check_cards, name)]


@router.post("/agents/{name}/checks/draft")
def draft_checks(name: str, body: LibDraftIn, p=Depends(DRAFT)) -> list[LibDraftOut]:
    _run(authoring.draft, name, body.text, body.source_kind, body.source_name, p.name)
    return drafts(name)


class LibAiDraftOut(BaseModel):
    job: str


@router.post("/agents/{name}/checks/ai-draft")
def ai_draft(name: str, body: LibDraftIn, p=Depends(DRAFT)) -> LibAiDraftOut:
    """Draft checks with the live model, as a sandboxed job (sends the text and the agent's table names)."""
    return LibAiDraftOut(job=_run(authoring.request_ai_draft, name, body.text, body.source_kind, body.source_name, p.name))


@router.get("/agents/{name}/checks/drafts")
def drafts(name: str) -> list[LibDraftOut]:
    ds = _run(authoring.drafts, name)
    scores = _run(authoring.shadow_scores, name)["rules"] if ds else {}
    return [LibDraftOut(**d, shadow=scores.get(d["rule"]["id"])) for d in ds]


@router.post("/agents/{name}/checks/drafts/{draft_id}")
def decide_draft(name: str, draft_id: int, body: LibDraftDecision, p=Depends(auth.require("policy.approve"))) -> LibPlan:
    if body.decision == "edited":
        _run(authoring.edit_draft, name, draft_id, body.statement, body.severity, p.name)
    elif body.decision == "approved":
        if body.statement is not None or body.severity is not None:
            _run(authoring.edit_draft, name, draft_id, body.statement, body.severity, p.name)
        _run(authoring.approve, name, draft_id, p.name)
    else:
        _run(authoring.reject, name, draft_id, p.name)
    return _plan(name)


@router.get("/library/kinds")
def kinds() -> dict[str, str]:
    return dict(library.KIND_TITLES)


@router.get("/library/trust-floor")
def trust_floor() -> dict[str, float]:
    return dict(standards.TRUST_FLOOR)
