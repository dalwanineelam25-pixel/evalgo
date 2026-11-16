"""Improve: the consolidated issue queue, corrections, regression cases, fix briefs, outcomes,
the learning history and shared patterns (L1–L8; UX §10).

Persona: the maintainer (engineer or PM) accepts or rejects each proposed change; the evaluation
owner gets judge corrections; the head of engineering sees the history and approves patterns
shared across agents. Every change needs the page token and the right permission.
"""

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from evalgo import auth, findings, learning
from evalgo.production import db, scoring
from evalgo.web.production_api import Finding, _agent, _finding, _fresh

router = APIRouter(prefix="/api")


class LearningItem(BaseModel):
    id: int
    agent: str
    kind: str
    finding_id: int | None
    title: str
    body: dict[str, Any]
    status: str
    evidence: dict[str, Any]
    created_by: str
    created_at: float
    decided_by: str | None
    decided_at: float | None
    reason: str | None
    outcome: str | None
    outcome_data: dict[str, Any] | None


def _item(it: dict) -> LearningItem:
    return LearningItem(**{k: v for k, v in it.items() if k != "signature"})


class QueueCounts(BaseModel):
    open: int
    production: int
    release: int
    blocking: int
    cases_to_review: int
    fixes_open: int
    measured: int


class Improve(BaseModel):
    agent: str
    counts: QueueCounts
    queue: list[Finding]
    items: list[LearningItem]


@router.get("/agents/{name}/improve")
def improve(name: str, show: Literal["open", "all"] = "open") -> Improve:
    """One queue of deduplicated production and release findings, with what's been proposed for each."""
    agent = _agent(name)
    _fresh()
    with db.connect() as conn:
        learning.ensure(conn)
        findings.sync_release(conn, agent, {r["id"]: r for r in scoring.rules_for(agent)})
        queue = findings.listing(conn, agent, "open" if show == "open" else None)
        its = learning.items(conn, agent)
        return Improve(
            agent=agent, queue=[_finding(conn, f) for f in queue], items=[_item(i) for i in its],
            counts=QueueCounts(open=len(queue), production=sum(1 for f in queue if f["source"] == "production"),
                               release=sum(1 for f in queue if f["source"] == "release"),
                               blocking=sum(1 for f in queue if f["blocking"]),
                               cases_to_review=sum(1 for i in its if i["kind"] == "regression_case" and i["status"] == "proposed"),
                               fixes_open=sum(1 for i in its if i["kind"] == "fix" and i["status"] in
                                              ("drafted", "pr_linked", "re_evaluating")),
                               measured=sum(1 for i in its if i["status"] == "measured")))


def _refuse(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except (learning.Refused, findings.Refused) as e:
        raise HTTPException(409, str(e)) from None


@router.post("/findings/{finding_id}/regression-case")
def propose_case(finding_id: int, who=Depends(auth.require("feedback.give"))) -> LearningItem:
    with db.connect() as conn:
        return _item(_refuse(learning.propose_case, conn, finding_id, auth.actor()))


class CaseDecision(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str = ""
    turns: list[str] | None = None
    expected: str | None = None


@router.post("/learning/{item_id}/case")
def decide_case(item_id: int, body: CaseDecision, who=Depends(auth.require("scenario.approve"))) -> LearningItem:
    with db.connect() as conn:
        learning.ensure(conn)
        return _item(_refuse(learning.decide_case, conn, item_id, body.decision, auth.actor(), body.reason, body.turns,
                             body.expected))


@router.post("/findings/{finding_id}/fix")
def propose_fix(finding_id: int, who=Depends(auth.require("finding.triage"))) -> LearningItem:
    with db.connect() as conn:
        return _item(_refuse(learning.propose_fix, conn, finding_id, auth.actor()))


class Reason(BaseModel):
    reason: str


@router.post("/learning/{item_id}/reject")
def reject_fix(item_id: int, body: Reason, who=Depends(auth.require("finding.triage"))) -> LearningItem:
    with db.connect() as conn:
        learning.ensure(conn)
        return _item(_refuse(learning.reject_fix, conn, item_id, auth.actor(), body.reason))


class PRIn(BaseModel):
    pr: str
    fix_version: str | None = None


@router.post("/learning/{item_id}/pr")
def link_pr(item_id: int, body: PRIn, who=Depends(auth.require("feedback.give"))) -> LearningItem:
    with db.connect() as conn:
        learning.ensure(conn)
        it = _refuse(learning.link_pr, conn, item_id, body.pr, auth.actor(), body.fix_version)
        try:
            from evalgo import collab
            collab.add_item("fix_verify", it["agent"], str(item_id), f"Did the fix work? {it['title'][:80]}",
                            {"item": item_id, "requested_by": auth.actor()}, conn=conn)
        except Exception:  # noqa: BLE001 - the fix still shows in Improve
            pass
        return _item(it)


class ReevaluateIn(BaseModel):
    scenarios: list[str] = []
    mode: Literal["live", "sim"] = "live"
    max_cost_usd: float | None = 0.02


@router.post("/learning/{item_id}/reevaluate")
def reevaluate(item_id: int, body: ReevaluateIn, who=Depends(auth.require("run.execute"))) -> LearningItem:
    with db.connect() as conn:
        learning.ensure(conn)
        return _item(_refuse(learning.reevaluate, conn, item_id, auth.actor(), body.scenarios, body.mode, body.max_cost_usd))


class MeasureIn(BaseModel):
    fix_version: str | None = None


@router.post("/learning/{item_id}/measure")
def measure(item_id: int, body: MeasureIn, who=Depends(auth.require("finding.triage"))) -> LearningItem:
    with db.connect() as conn:
        learning.ensure(conn)
        return _item(_refuse(learning.measure, conn, item_id, auth.actor(), body.fix_version))


class VerdictIn(BaseModel):
    agent: str
    source: Literal["production", "release"]
    ref: str
    check_id: str
    label: Literal["correct", "false_positive", "ambiguous"]
    note: str = ""
    judged: bool = False
    judge_version: str | None = None
    ai_label: str | None = None


class VerdictMark(BaseModel):
    id: int
    source: str
    ref: str
    check_id: str
    label: str
    note: str
    by: str
    at: float
    supersedes: int | None
    current: bool


class VerdictOut(BaseModel):
    id: int
    supersedes: int | None
    calibration: str | None


@router.post("/verdicts")
def mark_verdict(body: VerdictIn, who=Depends(auth.require("feedback.give"))) -> VerdictOut:
    agent = _agent(body.agent)
    with db.connect() as conn:
        return VerdictOut(**_refuse(learning.mark_verdict, conn, agent, body.source, body.ref[:200], body.check_id[:200],
                                    body.label, body.note, auth.actor(), body.judge_version, body.judged, body.ai_label))


@router.get("/agents/{name}/verdicts")
def verdict_marks(name: str, source: str | None = None, ref: str | None = None) -> list[VerdictMark]:
    agent = _agent(name)
    with db.connect() as conn:
        return [VerdictMark(**m) for m in learning.marks(conn, agent, source, ref)]


class HistoryEvent(BaseModel):
    agent: str
    at: float
    by: str
    kind: str
    subject: str
    signature: str | None
    note: str
    data: dict[str, Any]


@router.get("/learning/history")
def history(agent: str | None = None, limit: int = Query(200, ge=1, le=1000)) -> list[HistoryEvent]:
    if agent:
        _agent(agent)
    with db.connect() as conn:
        return [HistoryEvent(**e) for e in learning.history(conn, agent, limit)]


class Pattern(BaseModel):
    id: int
    signature: str
    title: str
    body: dict[str, Any]
    agents: dict[str, int]
    status: str
    created_at: float
    decided_by: str | None
    decided_at: float | None
    reason: str | None


@router.get("/learning/patterns")
def patterns() -> list[Pattern]:
    with db.connect() as conn:
        learning.detect_patterns(conn)
        return [Pattern(**p) for p in learning.patterns(conn)]


class PatternDecision(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str = ""


@router.post("/learning/patterns/{pattern_id}")
def decide_pattern(pattern_id: int, body: PatternDecision, who=Depends(auth.require("standard.publish"))) -> Pattern:
    with db.connect() as conn:
        learning.ensure(conn)
        return Pattern(**_refuse(learning.decide_pattern, conn, pattern_id, body.decision, auth.actor(), body.reason))
