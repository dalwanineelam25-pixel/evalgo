"""Golden set endpoints (W3): kinds, coverage, quality, scenario packs and the holdout.
Holdout contents come only from the restricted endpoints (holdout.read), and every look
is logged; the list everyone sees shows a holdout conversation as hidden."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from evalgo import auth, golden, library

router = APIRouter(prefix="/api")


def _run(fn, *args):
    try:
        return fn(*args)
    except (golden.Refused, library.Refused) as e:
        raise HTTPException(422, str(e)) from None
    except ValueError as e:
        raise HTTPException(404, str(e)) from None


class GoldenCaseOut(BaseModel):
    id: str
    kind: Literal["core", "regression", "holdout"]
    hidden: bool
    readable: bool
    goal: str | None
    turns: list[str]
    expected: str | None
    scripted: bool
    editable: bool
    lineage: dict
    approved_by: str | None
    approved_at: float | None
    edited_by: str | None
    added_at: float | None
    sha256: str | None
    tests: list[str] = []


class GoldenObligation(BaseModel):
    kind: str
    check: str
    statement: str | None
    status: Literal["covered", "missing", "cannot_verify"]
    detail: str


class GoldenCoverage(BaseModel):
    agent: str
    release_id: str | None
    size: int
    by_kind: dict[str, int]
    obligations: list[GoldenObligation]
    summary: dict[str, int]
    untested_checks: list[str]
    tests: dict[str, list[str]]
    matrix: dict


class GoldenView(BaseModel):
    agent: str
    cases: list[GoldenCaseOut]
    size: int
    by_kind: dict[str, int]
    untested_checks: list[str]
    summary: dict[str, int]
    can_see_holdout: bool


class GoldenKindIn(BaseModel):
    kind: Literal["core", "regression", "holdout"]
    reason: str = Field(max_length=500)


class GoldenPackIn(BaseModel):
    pack: str
    version: str
    kind: Literal["core", "regression", "holdout"] = "core"


@router.get("/agents/{name}/golden")
def golden_set(name: str) -> GoldenView:
    cov = _run(golden.coverage, name)
    p = auth.current()
    cases = [GoldenCaseOut(**c, tests=cov["tests"].get(c["id"], [])) for c in _run(golden.cases, name)]
    return GoldenView(agent=name, cases=cases, size=cov["size"], by_kind=cov["by_kind"],
                      untested_checks=cov["untested_checks"], summary=cov["summary"],
                      can_see_holdout=auth.allowed(p, "holdout.read", name))


@router.get("/agents/{name}/golden/coverage")
def coverage(name: str) -> GoldenCoverage:
    return GoldenCoverage(**_run(golden.coverage, name))


@router.get("/agents/{name}/golden/quality")
def quality(name: str) -> dict:
    return _run(golden.quality, name)


@router.get("/agents/{name}/golden/holdout")
def holdout(name: str, p=Depends(auth.require("holdout.read"))) -> dict:
    return _run(golden.holdout_status, name)


@router.get("/agents/{name}/golden/holdout/log")
def holdout_log(name: str, p=Depends(auth.require("holdout.read"))) -> list[dict]:
    return golden.access_log(name)


@router.get("/agents/{name}/golden/holdout/{sid}")
def reveal(name: str, sid: str, purpose: str = "review", p=Depends(auth.require("holdout.read"))) -> GoldenCaseOut:
    return GoldenCaseOut(**_run(golden.reveal, name, sid, p.name, purpose))


@router.post("/agents/{name}/golden/{sid}/kind")
def set_kind(name: str, sid: str, body: GoldenKindIn, p=Depends(auth.require("scenario.edit"))) -> dict:
    # Moving a conversation into or out of the holdout also needs the right to see the holdout.
    if (body.kind == "holdout" or golden.is_holdout(name, sid)) and not auth.allowed(p, "holdout.read", name):
        raise HTTPException(403, "Only someone who may see the holdout can move conversations into or out of it.")
    return _run(golden.set_kind, name, sid, body.kind, body.reason, p.name)


@router.post("/agents/{name}/golden/{sid}/redact")
def redact(name: str, sid: str, p=Depends(auth.require("scenario.edit"))) -> GoldenCaseOut:
    if golden.is_holdout(name, sid) and not auth.allowed(p, "holdout.read", name):
        raise HTTPException(403, "This conversation is in the holdout.")
    c = _run(golden.redact_case, name, sid, p.name)
    return GoldenCaseOut(**c)


@router.post("/agents/{name}/golden/packs")
def adopt_pack(name: str, body: GoldenPackIn, p=Depends(auth.require("scenario.approve"))) -> dict:
    if body.kind == "holdout" and not auth.allowed(p, "holdout.read", name):
        raise HTTPException(403, "Only someone who may see the holdout can add to it.")
    return {"added": _run(golden.adopt_pack, name, body.pack, body.version, body.kind, p.name)}
