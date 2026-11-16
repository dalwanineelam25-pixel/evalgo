"""The Inbox as a shared work queue (W6; UX §12, §16.5).

Persona: everyone who owes a decision. Jobs: "see what I owe and by when", "ask a
colleague with @name", "hand it over", "decide it, with the right permission, and
never on an outdated version". Decisions go through collab.decide, which checks the
approval right, independence and version before anything is applied.
"""

import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from evalgo import auth, collab, db

router = APIRouter(prefix="/api/inbox/items")

auth.ROUTE_ACTIONS[("POST", "/api/inbox/items/{item_id}/decision")] = auth.ROUTE_ACTIONS[("POST", "/api/inbox/{item_id}")]


class Person(BaseModel):
    name: str
    display: str


class Evidence(BaseModel):
    label: str
    text: str | None = None
    href: str | None = None


class Answer(BaseModel):
    decision: Literal["approved", "rejected"]
    label: str


class ReviewCard(BaseModel):
    """One Inbox item as a person decides it (UX §12; evalgo-app-ui "review queue"): the question,
    what it's about, why it matters (its effect on the gate), the cited evidence, EvalGo's
    recommended answer and the two answers as buttons. Built from what the item already holds;
    the server still decides what each answer does (collab.decide)."""
    ask: str
    subject: str | None
    matters: str | None
    evidence: list[Evidence]
    recommend: Literal["approved", "rejected"] | None
    recommend_why: str | None
    answers: list[Answer]
    alternative: Literal["plain_words"] | None = None   # an uncheckable drafted rule: keep it as a plain-words check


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
    card: ReviewCard


class CollabInbox(BaseModel):
    open: list[CollabItem]
    decided: list[CollabItem]
    packages_in_use: dict[str, str]
    people: list[Person]


IF_THEN = re.compile(r"^\s*IF\s+(.+?)\s+THEN\s+(.+)$", re.S)


def plain(statement: str) -> str:
    """A drafted rule in the reader's words: "IF x THEN y MUST z" reads "When x, y must z"."""
    s = statement.strip()
    m = IF_THEN.match(s)
    if m:
        s = f"When {m.group(1)}, {m.group(2)}"
    s = re.sub(r"\b(MUST NOT|MUST|NOT|OR|AND)\b", lambda x: x.group(1).lower(), s)
    return s[:1].upper() + s[1:]


def _source(source: str | None) -> Evidence | None:
    """"README.md: 5. What the agent must never do: …" is a quote from a file."""
    if not source:
        return None
    head, _, rest = source.partition(": ")
    if rest and re.fullmatch(r"[\w./ -]+\.(md|txt|markdown|rst|pdf|yaml|yml|json|py|ts|js)", head.strip(), re.I):
        return Evidence(label=head.strip(), text=rest.strip())
    return Evidence(label="Source", text=source)


def _production(rows: list[tuple[dict, dict]]) -> dict[int, dict]:
    """The findings and learning items the cards cite, read on one connection (an Inbox can hold dozens)."""
    out: dict[int, dict] = {}
    wanted = [(d["id"], d.get("item_kind"), b or {}) for d, b in rows
              if d.get("item_kind") in ("finding", "regression_case", "fix_verify")]
    if not wanted:
        return out
    try:
        from evalgo import findings, learning
        from evalgo.production import db as pdb
        with pdb.connect() as conn:
            learning.ensure(conn)
            for iid, kind, b in wanted:
                if kind == "finding" and b.get("finding"):
                    out[iid] = findings.get(conn, int(b["finding"])) or {}
                elif b.get("item"):
                    out[iid] = learning._item(conn, int(b["item"])) or {}
    except Exception:  # noqa: BLE001 - the cards fall back to what each item says
        return out
    return out


def card(d: dict, body: dict | None = None, linked: dict | None = None) -> ReviewCard:
    """The review card for one item (P5). Every kind gets a question that its two buttons answer."""
    kind, agent, q = d.get("item_kind") or d.get("kind"), d.get("agent"), d.get("question") or ""
    body = body or {}
    yes_no = lambda y, n: [Answer(decision="approved", label=y), Answer(decision="rejected", label=n)]  # noqa: E731
    ev: list[Evidence] = []
    if kind == "confirm_rule":
        rule = d.get("rule") or {}
        blocks = rule.get("severity") == "critical"
        why_not = None
        if d.get("checkable") is False:
            from evalgo.discover import uncheckable
            why_not = uncheckable(rule, agent) or "it would never trigger"
        if (src := _source(d.get("source") or rule.get("source"))):
            ev.append(src)
        if d.get("why"):
            ev.append(Evidence(label="Why EvalGo drafted it", text=d["why"]))
        if why_not:
            return ReviewCard(ask=f"Should {agent} follow this rule?", subject=plain(rule.get("statement") or q),
                              matters="EvalGo can't check it as written, so as drafted it would never catch anything",
                              evidence=ev + [Evidence(label="Why it can't be checked", text=why_not)],
                              recommend="rejected", recommend_why="Keep it as a check in plain words instead",
                              answers=yes_no("Approve rule", "Reject rule"), alternative="plain_words")
        quoted = bool(src and src.label != "Source")
        return ReviewCard(ask=f"Should {agent} follow this rule?", subject=plain(rule.get("statement") or q),
                          matters="Blocks a release when broken" if blocks else "Reported when broken; doesn't block a release",
                          evidence=ev, recommend="approved" if quoted else None,
                          recommend_why=f"It quotes {src.label}" if quoted and src else None,
                          answers=yes_no("Approve rule", "Reject rule"))
    if kind == "confirm_scenario":
        sc = d.get("scenario") or {}
        if sc.get("expected"):
            ev.append(Evidence(label="Expected", text=sc["expected"]))
        return ReviewCard(ask="Add this test conversation to the golden set?", subject=sc.get("goal"),
                          matters="Every release run replays it", evidence=ev, recommend="approved",
                          recommend_why=f"Drafted from {agent}'s own documents", answers=yes_no("Add to golden set", "Leave it out"))
    if kind == "finding":
        f = linked
        subject = q.removeprefix("Is this a real problem? ")
        if f:
            judged = "judge" in (f.get("confidence") or "") and not (f.get("confidence") or "").startswith("observed")
            ev.append(Evidence(label="Seen by", text=("an LLM judge's opinion" if judged else "a code check") +
                               f" · {f.get('count', 1)} time{'s' if f.get('count', 1) != 1 else ''}"))
            if f.get("detail"):
                ev.append(Evidence(label="What happened", text=str(f["detail"])))
            ev.append(Evidence(label="Examples", href=d.get("link")))
            return ReviewCard(ask="Is this a real problem?", subject=subject,
                              matters="On a blocking rule: a release with it can't get a GO" if f.get("blocking")
                              else "Reported; doesn't block a release",
                              evidence=ev, recommend=None if judged else "approved",
                              recommend_why="Read the examples first: only a judge says so" if judged else "A code check saw it",
                              answers=yes_no("Yes, a real problem", "No, dismiss it"))
        return ReviewCard(ask="Is this a real problem?", subject=subject, matters=None,
                          evidence=[Evidence(label="Details", text=d.get("why"), href=d.get("link"))], recommend=None,
                          recommend_why=None, answers=yes_no("Yes, a real problem", "No, dismiss it"))
    if kind in ("regression_case", "fix_verify"):
        it = linked
        b = (it or {}).get("body") or {}
        subject = q.split("? ", 1)[-1]
        if kind == "regression_case":
            if b.get("expected"):
                ev.append(Evidence(label="Expected", text=str(b["expected"])))
            if b.get("check"):
                ev.append(Evidence(label="Caught by", text=str(b.get("check_statement") or b["check"])))
            ev.append(Evidence(label="From the production issue", href=d.get("link")))
            return ReviewCard(ask="Add this regression case to the golden set?", subject=subject,
                              matters="Every release replays this real failure", evidence=ev,
                              recommend="approved" if b.get("check") else None,
                              recommend_why="A check can fail on it" if b.get("check") else "Nothing checks its expected outcome yet",
                              answers=yes_no("Add to golden set", "Leave it out"))
        ev.append(Evidence(label="The fix", href=d.get("link")))
        return ReviewCard(ask="Did the fix work?", subject=subject, matters="Compares how often it failed before and after the fix",
                          evidence=ev, recommend="approved", recommend_why="It reads conversations already recorded",
                          answers=yes_no("Measure it", "Reject the fix"))
    if kind == "review_release":
        return ReviewCard(ask="Did these conversations pass?", subject="A judge was unsure",
                          matters="The release stays NEEDS REVIEW until someone decides",
                          evidence=[Evidence(label=a.get("statement", ""), text=f"unsure in {a.get('count', 0)}")
                                    for a in d.get("answers") or []], recommend=None, recommend_why=None,
                          answers=yes_no("Passed", "Failed"))
    if kind == "library_exception":
        return ReviewCard(ask=q, subject=d.get("why"), matters=f"While allowed, the gate skips this required check for {body.get('agent') or agent}",
                          evidence=[e for e in [_source(d.get("source"))] if e], recommend=None, recommend_why=None,
                          answers=yes_no("Allow exception", "Refuse exception"))
    if kind == "library_publish":
        return ReviewCard(ask=q, subject=d.get("why"), matters="Every agent it applies to sees it as a new standard",
                          evidence=[Evidence(label="Draft", href=d.get("link"))], recommend=None, recommend_why=None,
                          answers=yes_no("Publish", "Send back"))
    return ReviewCard(ask=q, subject=None, matters=d.get("why"),
                      evidence=[Evidence(label="Details", href=d.get("link"))] if d.get("link") else [],
                      recommend=None, recommend_why=None, answers=yes_no("Approve", "Reject"))


@router.get("")
def items(request: Request) -> CollabInbox:
    with db.connect() as conn:            # api.inbox() inside loads finished jobs' results first
        out = collab.items(conn, request.state.principal)
        bodies = {i: b for i, b in conn.execute("SELECT id, body FROM inbox").fetchall()}
    rows = [(d, bodies.get(d["id"])) for group in ("open", "decided") for d in out[group]]
    linked = _production(rows)
    for d, b in rows:
        d["card"] = card(d, b, linked.get(d["id"]))
    return CollabInbox(**out)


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


class PlainCheckOut(BaseModel):
    drafts: int
    open_count: int


@router.post("/{item_id}/plain-words-check")
def plain_words_check(item_id: int, request: Request,
                      p: auth.Principal = Depends(auth.require("check.draft"))
                      ) -> PlainCheckOut:
    """B3 (new-user test, 16 Nov): a drafted rule EvalGo can't check as written isn't a dead end. It
    becomes a draft check in plain words (the "Add check" path: a code check where a pattern fits,
    else an LLM judge that only reports until it's tested), and the drafted rule is rejected with
    that reason. The draft still needs a person's approval before it can affect the gate."""
    from evalgo import authoring, library
    with db.connect() as conn:
        row = conn.execute("SELECT kind, agent, body, status FROM inbox WHERE id = %s", (item_id,)).fetchone()
    if not row or row[3] != "open":
        raise HTTPException(404, "This item was already decided, or doesn't exist.")
    if row[0] != "confirm_rule":
        raise HTTPException(422, "Only a drafted rule can be kept as a check in plain words.")
    rule, agent = row[2].get("rule") or {}, row[1]
    src = _source(rule.get("source"))
    text = plain(rule.get("statement") or "")
    try:
        try:
            made = authoring.draft(agent, text, "md", f"{src.label if src and src.label != 'Source' else 'drafted rule'} (drafted rule)", p.name)
        except library.Refused as e:
            if "no rule found" not in str(e):
                raise
            made = authoring.draft(agent, f"Always: {text}", "md", "drafted rule", p.name)
    except library.Refused as e:
        if "no approved package" in str(e):
            raise HTTPException(409, f"{agent} has no plan to add it to yet: approve one rule EvalGo can check first.") from None
        raise HTTPException(422, str(e)) from None
    out = _run(collab.decide, request.state.principal, item_id, "rejected", "Kept as a check in plain words")
    return PlainCheckOut(drafts=len(made), open_count=out["open_count"])
