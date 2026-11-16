"""Custom judge endpoints (W3): draft one of four kinds, see the inputs it needs, test it on
labelled cases, review disagreements, publish, label its results, revise."""

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from evalgo import auth, judges, library
from evalgo.web.library_api import DRAFT, act
from packages import standards

router = APIRouter(prefix="/api")


def _run(fn, *args):
    try:
        return fn(*args)
    except (library.Refused, judges.Refused) as e:
        raise HTTPException(422, str(e)) from None
    except ValueError as e:
        raise HTTPException(404, str(e)) from None


class JudgeTrustStatus(BaseModel):
    trusted: bool
    why: str
    kind: str
    status: str
    tested: bool = False
    n: int | None = None
    agreement: float | None
    kappa: float | None
    false_block_rate: float | None
    cases: int
    intent: str | None


class JudgeListRow(BaseModel):
    id: str
    title: str
    latest: str | None
    head: str
    status: JudgeTrustStatus
    used_by: list[dict]
    drafts: list[dict]


class JudgeStep(BaseModel):
    step: str
    done: bool
    current: bool
    note: str


class JudgeInputRow(BaseModel):
    input: str
    field: str
    what: str
    available: bool | None
    sample: str | None


class JudgeDetailView(BaseModel):
    id: str
    title: str
    versions: list[dict]
    reports: list[dict]
    annotations: dict
    lifecycle: list[JudgeStep]
    latest: dict
    queue_size: int
    disagreements: list[dict]
    report: dict | None
    inputs: list[JudgeInputRow]
    publishable: bool
    publish_note: str


class JudgeNewIn(BaseModel):
    kind: Literal["llm_rubric", "rule", "code_plugin", "external"]
    id: str = Field(max_length=80)
    title: str = Field(max_length=200)
    intent: Literal["diagnostic", "alert", "release_required"] = "diagnostic"
    judge: dict[str, Any]
    cases: list[dict[str, Any]] = []
    version: str | None = None


class JudgeTestIn(BaseModel):
    max_cost_usd: float = 0.05


class JudgeTestOut(BaseModel):
    report: dict | None
    job: str | None


class JudgeReviewIn(BaseModel):
    case: str
    finding: Literal["judge_wrong", "label_wrong", "ambiguous", "accepted"]
    note: str = Field("", max_length=500)


class JudgeQueueItem(BaseModel):
    record_id: str
    release_id: str
    trial_id: str
    agent: str
    ai_label: str
    votes: list | None
    version: str | None
    user: str
    reply: str
    context: str


class JudgeLabelIn(BaseModel):
    item: JudgeQueueItem
    verdict: Literal["correct", "incorrect", "unclear"]
    human_label: Literal["PASS", "FAIL", "UNCERTAIN"] | None = None
    reason: str = Field(max_length=1000)


class JudgeInboxItemOut(BaseModel):
    inbox_item: int


@router.get("/judges")
def list_judges() -> list[JudgeListRow]:
    out = []
    for c in library.catalog():
        if c["kind"] != "judge":
            continue
        head = c["latest"] or c["versions"][-1]["version"]
        obj = standards.read("judge", c["id"], c["versions"][-1]["version"])
        latest = standards.read("judge", c["id"], head)
        out.append(JudgeListRow(id=c["id"], title=c["title"], latest=c["latest"], head=obj["version"],
                            status=JudgeTrustStatus(**judges.status_summary(latest)), used_by=c["used_by"], drafts=c["drafts"]))
    return out


@router.get("/judges/inputs")
def inputs(agent: str) -> dict:
    return _run(judges.available_inputs, agent)


@router.get("/judges/{oid}")
def judge(oid: str, agent: str | None = None) -> JudgeDetailView:
    d = _run(judges.dashboard, oid)
    ok, note = judges.publishable(d["latest"]) if d["latest"]["status"] == "draft" else (False, d["latest"]["status"])
    rows = judges.input_check(d["latest"]["judge"], agent) if agent else judges.input_check(d["latest"]["judge"], None)
    return JudgeDetailView(**d, inputs=[JudgeInputRow(**r) for r in rows], publishable=ok, publish_note=note)


@router.post("/judges")
def new_judge(body: JudgeNewIn, p=Depends(DRAFT)) -> dict:
    fields = {"title": body.title, "intent": body.intent, "judge": body.judge, "cases": body.cases,
              **({"version": body.version} if body.version else {})}
    return _run(judges.new_judge, body.kind, body.id, fields, p.name)


@router.post("/judges/{oid}/{version}/test")
def test(oid: str, version: str, body: JudgeTestIn, p=Depends(act("check.draft", "run.execute"))) -> JudgeTestOut:
    if not 0 < body.max_cost_usd <= judges.MAX_JOB_USD:
        raise HTTPException(422, f"a test may spend at most ${judges.MAX_JOB_USD}")
    out = _run(judges.request_calibration, oid, version, p.name, body.max_cost_usd)
    return JudgeTestOut(report={k: v for k, v in out["report"].items() if k != "results"} if out["report"] else None,
                   job=out["job"])


@router.post("/judges/{oid}/{version}/disagreements")
def review(oid: str, version: str, body: JudgeReviewIn, p=Depends(auth.require("judge.label"))) -> dict:
    return _run(judges.review_disagreement, oid, version, body.case, body.finding, body.note, p.name)


@router.post("/judges/{oid}/{version}/publish-request")
def publish_request(oid: str, version: str, p=Depends(DRAFT)) -> JudgeInboxItemOut:
    return JudgeInboxItemOut(inbox_item=_run(library.request_publish, "judge", oid, version, p.name))


@router.get("/judges/{oid}/queue")
def queue(oid: str) -> list[JudgeQueueItem]:
    return [JudgeQueueItem(**q) for q in _run(judges.queue, oid)]


@router.post("/judges/{oid}/annotations")
def label(oid: str, body: JudgeLabelIn, p=Depends(auth.require("judge.label"))) -> dict:
    return {"id": _run(judges.add_annotation, oid, body.item.model_dump(), body.verdict, body.human_label, body.reason, p.name)}


@router.get("/judges/{oid}/annotations")
def labels(oid: str) -> list[dict]:
    return judges.annotations(oid)


@router.post("/judges/{oid}/revise")
def revise(oid: str, p=Depends(DRAFT)) -> dict:
    return _run(judges.revise, oid, p.name)


@router.get("/agents/{name}/judges/{jid}/trust")
def trust(name: str, jid: str) -> dict:
    return judges.trust(name, jid)
