"""Golden set endpoints (W3): kinds, coverage, quality, scenario packs and the holdout.
Holdout contents come only from the restricted endpoints (holdout.read), and every look
is logged; the list everyone sees shows a holdout conversation as hidden."""

import json
import time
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
    needs: list[str] = []            # B3: values the rules need (${…}) that this conversation doesn't give
    fields: dict[str, str] = {}      # the ones it gives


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
    wanted = _rule_fields(name)
    cases = [GoldenCaseOut(**c, tests=cov["tests"].get(c["id"], []), **_given(name, c, wanted)) for c in _run(golden.cases, name)]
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


# --- P6 (PM session, Step 2f): the last real-model run, per check, in business terms ----------------

class CheckResult(BaseModel):
    counts: dict[str, int]          # PASS, FAIL, NEEDS_REVIEW, INCOMPLETE, NOT_TRIGGERED, NOT_EVALUATED


class CheckResults(BaseModel):
    release_id: str | None
    decision: str | None
    at: float | None
    conversations: int
    rules: dict[str, CheckResult]


@router.get("/agents/{name}/checks/results")
def check_results(name: str) -> CheckResults:
    """How each check did in the agent's newest real-model run (practice runs and deliberately broken
    builds never count): the plan's "Last run" column. Display only; the decision stays the gate's."""
    from evalgo import store
    with store.connect() as conn:
        row = conn.execute("SELECT release_id, decision, gate_result, created_at FROM releases WHERE agent = %s AND mode = 'live' "
                           "AND release->>'mutant' IS NULL ORDER BY created_at DESC LIMIT 1", (name,)).fetchone()
    if not row:
        return CheckResults(release_id=None, decision=None, at=None, conversations=0, rules={})
    rid, decision, gate, at = row
    rules: dict[str, dict[str, int]] = {}
    trials = set()
    for o in (gate or {}).get("outcomes", []):
        if not o.get("rule"):
            continue
        trials.add(o.get("trial"))
        c = rules.setdefault(o["rule"], {})
        c[o.get("outcome", "INCOMPLETE")] = c.get(o.get("outcome", "INCOMPLETE"), 0) + 1
    return CheckResults(release_id=rid, decision=decision, at=at, conversations=len(trials),
                        rules={k: CheckResult(counts=v) for k, v in rules.items()})



# --- B3 (PM session, Step 2f): conversations that carry what the rules need; edit; write your own ----------
# New-user test (16 Nov): drafted rules needed booking_id and employee_id from every conversation, the drafted
# conversations had none, nothing could be edited, and the run crashed. Here a person fills those values in,
# and writes a conversation of their own. Each change is a person's act and makes an older GO stale.

def _rule_fields(name: str) -> dict[str, list[str]]:
    """Each ${value} the plan's rules, or the drafted rules waiting for review, need: {value: [rule ids]}."""
    from evalgo import store
    from packages.load import PLACEHOLDER
    rules = []
    try:
        rules += library.package_of(name)[1].get("rules", [])
    except library.Refused:
        pass
    with store.connect() as conn:
        rules += [b.get("rule") or {} for (b,) in conn.execute(
            "SELECT body FROM inbox WHERE agent = %s AND kind = 'confirm_rule' AND status = 'open'", (name,)).fetchall()]
    out: dict[str, list[str]] = {}
    for r in rules:
        for f in sorted(set(PLACEHOLDER.findall(json.dumps(r)))):
            out.setdefault(f, []).append(str(r.get("id")))
    return out


def _scenario_path(name: str, sid: str):
    path = golden._profile(name).scenarios.get(sid)
    if not path:
        raise HTTPException(404, "There's no such conversation in the golden set.")
    return path


def _given(name: str, case: dict, wanted: dict[str, list[str]]) -> dict:
    if not wanted or case.get("hidden") or not case.get("readable"):
        return {"needs": [], "fields": {}}
    sc = golden._read_scenario(_scenario_path(name, case["id"])) or {}
    return {"needs": [f for f in wanted if not isinstance(sc.get(f), str)],
            "fields": {f: sc[f] for f in wanted if isinstance(sc.get(f), str)}}


def _clean_values(name: str, values: dict[str, str]) -> dict[str, str]:
    wanted = _rule_fields(name)
    if extra := sorted(set(values) - set(wanted)):
        raise HTTPException(422, f"No rule needs {', '.join(extra)}.")
    out = {k: str(v).strip() for k, v in values.items()}
    if any(not 1 <= len(v) <= 200 for v in out.values()):
        raise HTTPException(422, "Each value needs 1 to 200 characters.")
    return out


class FieldsIn(BaseModel):
    values: dict[str, str] = Field(max_length=20)


@router.put("/agents/{name}/golden/{sid}/fields")
def set_fields(name: str, sid: str, body: FieldsIn, p=Depends(auth.require("scenario.edit"))) -> GoldenCaseOut:
    """Give a conversation the values the rules need (who is signed in, which booking): a person's edit."""
    path = _scenario_path(name, sid)
    if golden.is_holdout(name, sid):
        raise HTTPException(403, "This conversation is in the holdout.")
    case = next(c for c in _run(golden.cases, name) if c["id"] == sid)
    if not case["editable"]:
        raise HTTPException(422, "Only conversations approved in the app can be edited here.")
    values = _clean_values(name, body.values)
    sc = json.loads(path.read_text())
    sc.update(values, edited_by=p.name, edited_at=time.time())
    path.write_text(json.dumps(sc, indent=1))
    case = next(c for c in _run(golden.cases, name) if c["id"] == sid)
    return GoldenCaseOut(**case, **_given(name, case, _rule_fields(name)))


class NewConversationIn(BaseModel):
    goal: str = Field(min_length=3, max_length=300)
    turns: list[str] = Field(min_length=1, max_length=20)
    expected: str = Field(min_length=3, max_length=300)
    values: dict[str, str] = Field(default_factory=dict, max_length=20)


@router.post("/agents/{name}/golden/new")
def write_conversation(name: str, body: NewConversationIn, p=Depends(auth.require("scenario.approve"))) -> GoldenCaseOut:
    """A conversation a person writes, straight into the golden set as core (they wrote it, so it's reviewed)."""
    values = _clean_values(name, body.values) if body.values else {}
    sid = _run(golden.add_case, name, {"goal": body.goal, "user_turns": body.turns, "expected": body.expected},
               "core", {"from": "written by a person"}, p.name)
    if values:
        path = _scenario_path(name, sid)
        sc = json.loads(path.read_text())
        sc.update(values)
        path.write_text(json.dumps(sc, indent=1))
    case = next(c for c in _run(golden.cases, name) if c["id"] == sid)
    return GoldenCaseOut(**case, **_given(name, case, _rule_fields(name)))
