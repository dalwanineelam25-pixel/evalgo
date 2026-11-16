"""The Inbox as a shared work queue (W6; UX §12, §16.5).

Persona: everyone who owes a decision. Jobs: "see what I owe and by when", "ask a
colleague with @name", "hand it over", "decide it, with the right permission, and
never on an outdated version". Decisions go through collab.decide, which checks the
approval right, independence and version before anything is applied.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from evalgo import auth, collab, db

router = APIRouter(prefix="/api/inbox/items")

auth.ROUTE_ACTIONS[("POST", "/api/inbox/items/{item_id}/decision")] = auth.ROUTE_ACTIONS[("POST", "/api/inbox/{item_id}")]


class Person(BaseModel):
    name: str
    display: str


class CollabItem(BaseModel):
    id: int
    kind: str                  # how the screen shows it: rule, review, scenario, or another workstream's kind
    item_kind: str | None      # the stored kind (confirm_rule, library_exception, finding, …)
    agent: str
    status: str
    at: float
    decided_by: str | None
    question: str
    severity: str | None
    checkable: bool | None
    source: str | None
    why: str | None
    release_id: str | None
    link: str | None
    newer_decision: dict | None
    outdated: bool
    outdated_why: str | None
    answers: list[dict]
    rule: dict | None
    scenario: dict | None
    owner: str | None
    due_at: float | None
    overdue: bool
    state: str
    comments: int
    needs: str
    needs_label: str
    can_decide: bool
    independent: bool
    asked_by: str
    mine: bool


class CollabInbox(BaseModel):
    open: list[CollabItem]
    decided: list[CollabItem]
    packages_in_use: dict[str, str]
    people: list[Person]


@router.get("")
def items(request: Request) -> CollabInbox:
    with db.connect() as conn:            # api.inbox() inside loads finished jobs' results first
        return CollabInbox(**collab.items(conn, request.state.principal))


class ThreadEntry(BaseModel):
    id: int
    author: str
    body: str
    mentions: list[str]
    kind: Literal["comment", "assigned", "decision", "outdated"]
    at: float


def _thread(item_id: int) -> list[ThreadEntry]:
    with db.connect() as conn:
        if not conn.execute("SELECT 1 FROM inbox WHERE id = %s", (item_id,)).fetchone():
            raise HTTPException(404, "This item doesn't exist.")
        return [ThreadEntry(**h) for h in collab.history(conn, item_id)]


@router.get("/{item_id}/thread")
def thread(item_id: int) -> list[ThreadEntry]:
    return _thread(item_id)


def _run(fn, *args):
    try:
        with db.connect() as conn:
            return fn(conn, *args)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except PermissionError as e:
        raise HTTPException(409, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


@router.post("/{item_id}/comments")
def add_comment(item_id: int, body: CommentIn,
                p: auth.Principal = Depends(auth.require("inbox.collaborate"))) -> list[ThreadEntry]:
    _run(collab.comment, item_id, p.name, body.body)
    return _thread(item_id)


class OwnerIn(BaseModel):
    owner: str = Field(max_length=80)
    note: str = Field("", max_length=500)


@router.put("/{item_id}/owner")
def set_owner(item_id: int, body: OwnerIn, p: auth.Principal = Depends(auth.require("inbox.collaborate"))) -> list[ThreadEntry]:
    _run(collab.assign, item_id, body.owner, p.name, body.note)
    return _thread(item_id)


class DueIn(BaseModel):
    due_at: float | None


@router.put("/{item_id}/due")
def set_due(item_id: int, body: DueIn, p: auth.Principal = Depends(auth.require("inbox.collaborate"))) -> dict:
    _run(collab.set_due, item_id, body.due_at, p.name)
    return {"id": item_id, "due_at": body.due_at}


class StateIn(BaseModel):
    state: Literal["assigned", "in_review", "blocked"]


@router.put("/{item_id}/state")
def set_state(item_id: int, body: StateIn, p: auth.Principal = Depends(auth.require("inbox.collaborate"))) -> dict:
    _run(collab.set_state, item_id, body.state, p.name)
    return {"id": item_id, "state": body.state}


class DelegateIn(BaseModel):
    to: str = Field(max_length=80)
    reason: str = Field(min_length=1, max_length=300)


@router.post("/{item_id}/delegate")
def delegate(item_id: int, body: DelegateIn, p: auth.Principal = Depends(auth.require("inbox.collaborate"))) -> list[ThreadEntry]:
    _run(collab.delegate_item, item_id, p, body.to, body.reason)
    return _thread(item_id)


class DecisionIn(BaseModel):
    decision: Literal["approved", "rejected", "dismissed", "confirmed"]
    note: str = Field("", max_length=2000)


class DecisionOut(BaseModel):
    id: int
    status: str
    open_count: int


@router.post("/{item_id}/decision")
def decide(item_id: int, body: DecisionIn, request: Request) -> DecisionOut:
    return DecisionOut(**_run(collab.decide, request.state.principal, item_id, body.decision, body.note))
