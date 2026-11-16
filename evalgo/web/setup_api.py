"""Add agent setup, the app's side (UX §5; UX pick 2A: a full-page, resumable setup).

Persona: engineer (and the PM for the brief). Job: "take my agent from a path or a link to
a first go/no-go and a gate, without leaving the app." Ten steps; each step's status comes
from evidence EvalGo holds (jobs, the drafted brief, verify, the Inbox, releases, the CI
gate), never from a click. Two things are a person's word and are recorded with who and
when (UX pick 3A; append-only, for the audit trail): "the brief looks right", and choosing
to go on with limited coverage or to wire the gate later. Neither changes a decision.
"""

import hashlib
import json
import time
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from evalgo import auth, jobs, store
from evalgo.web import views as v
from evalgo.web.api import check_token
from evalgo.web.jobs_api import plain_error

router = APIRouter(prefix="/api")

SCHEMA = """
CREATE TABLE IF NOT EXISTS setup_decisions (
  id SERIAL PRIMARY KEY, agent TEXT NOT NULL, step TEXT NOT NULL, decision TEXT NOT NULL,
  ref TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', decided_by TEXT NOT NULL,
  decided_at DOUBLE PRECISION NOT NULL);
"""

StepKey = Literal["source", "read", "brief", "tracing", "conversations", "rules", "first_run", "result", "gate", "done"]
STEPS: list[tuple[StepKey, str]] = [
    ("source", "Source"), ("read", "Read"), ("brief", "Brief"), ("tracing", "Tracing"),
    ("conversations", "Conversations"), ("rules", "Rules"), ("first_run", "First run"), ("result", "Result"),
    ("gate", "Gate"), ("done", "Done")]
RESOLVED = ("done", "partial", "skipped")
SKIPPABLE = {"tracing": "limited", "gate": "later"}


def connect(conn) -> None:
    store.ensure_schema(conn, "setup", SCHEMA)


class Recorded(BaseModel):
    """A person's word on a setup step, kept for the audit trail."""
    decision: str
    by: str
    at: float
    outdated: bool = False


class SetupStep(BaseModel):
    key: StepKey
    n: int
    label: str
    status: Literal["done", "partial", "todo", "running", "failed", "skipped", "waiting"]
    detail: str
    count: int | None = None
    job_id: str | None = None
    recorded: Recorded | None = None
    technical: str | None = None   # the raw harness error behind a failed step, one click deeper


class SetupState(BaseModel):
    agent: str
    title: str
    steps: list[SetupStep]
    current: StepKey
    done: int
    complete: bool
    golden: int = 0          # the golden set's size, so a home needn't read it again


def brief_ref(drafted: dict) -> str:
    """What the confirmation is about: this exact draft. A new draft makes it outdated."""
    meta = drafted.get("package", {})
    body = json.dumps({"profile": drafted.get("agent_profile"), "questions": drafted.get("review_questions"),
                       "missing": drafted.get("missing_signals")}, sort_keys=True, default=str)
    return f"{meta.get('id')}@{meta.get('version')}#{hashlib.sha256(body.encode()).hexdigest()[:16]}"


def _decisions(conn, agent: str) -> dict[str, tuple]:
    rows = conn.execute("SELECT DISTINCT ON (step) step, decision, ref, decided_by, decided_at FROM setup_decisions "
                        "WHERE agent = %s ORDER BY step, id DESC", (agent,)).fetchall()
    return {s: (d, r, b, a) for s, d, r, b, a in rows if d != "undone"}


def _jobs(agent: str) -> dict[str, dict]:
    """The latest job of each kind for this agent."""
    from evalgo.web.recent_jobs import latest_by_kind
    return latest_by_kind(agent)


def _state(job: dict | None) -> str | None:
    if not job:
        return None
    s = job.get("state")
    return "running" if s in jobs.ACTIVE else "failed" if s in ("failed", "timed_out", "refused") else s


def stale_draft(drafted: dict, profile) -> str | None:
    """Re-scan (journey step 5): an agent connected from its own repository whose code moved on since
    the brief and rules were drafted. Lab agents are drafted from a tag, so they're never compared.
    Found by the new-agent acceptance test (16 Nov): after the merge, Read still said done."""
    was = (drafted.get("package") or {}).get("commit")
    if not (profile and profile.extra.get("connected") and was) or was == profile.ref:
        return None
    return f"The code changed since the draft ({was[:7]} → {profile.ref[:7]})"


def test_failed(conn, name: str, profile) -> bool:
    """Connected from its own repository, and the test conversation at connect (verify S4) didn't work."""
    if not profile.extra.get("connected"):
        return False
    row = conn.execute("SELECT report FROM verifications WHERE agent = %s", (name,)).fetchone()
    s4 = ((row[0] or {}).get("requirements") or {}).get("S4") if row else None
    return bool(s4) and not str(s4.get("status", "")).startswith("met")


def setup_state(conn, name: str) -> SetupState:
    from evalgo.agents import refresh
    from evalgo.web.api import _connection, _current_package, _golden, _latest
    connect(conn)
    profile = refresh().get(name)
    found = conn.execute("SELECT title FROM agents WHERE name = %s", (name,)).fetchone()
    js = _jobs(name)
    if not profile and not found and not js.get("connect"):
        raise HTTPException(404, f"There's no agent called “{name}”.")
    title = (found[0] if found else None) or (profile.title if profile else name)
    said = _decisions(conn, name)
    steps: list[SetupStep] = []

    def add(key, status, detail, **kw):
        if status == "failed" and detail:   # never a stack trace on screen (new-user test B2)
            kw.setdefault("technical", detail)
            detail = plain_error(detail) or detail
        n = len(steps) + 1
        steps.append(SetupStep(key=key, n=n, label=dict(STEPS)[key], status=status, detail=detail, **kw))

    # 1 Source: connected (or a built-in lab agent).
    cj = js.get("connect")
    if _state(cj) == "running":
        add("source", "running", v.no_phases(cj.get("stage") or "connecting"), job_id=cj["id"])
    elif profile and test_failed(conn, name, profile):
        add("source", "partial", "Test conversation failed")   # connected, but EvalGo can't drive it yet (B4)
    elif profile:
        add("source", "done", "Committed files, read-only")
    elif _state(cj) == "failed":
        add("source", "failed", cj.get("error") or "Couldn't connect", job_id=cj["id"])
    else:
        add("source", "todo", "Not connected")

    # 2 Read: EvalGo drafts the brief, rules and conversations (one real-model call).
    drafted = store.drafted_package(conn, name)
    dj = js.get("discover")
    current = _current_package(name) or {}
    built_in = profile is not None and not profile.extra.get("connected")
    stale = stale_draft(drafted, profile) if drafted else None
    if _state(dj) == "running":
        add("read", "running", "Reading the code", job_id=dj["id"])
    elif drafted and not stale:
        add("read", "done", f"{len(drafted.get('rules') or []) + len(drafted.get('rejected_rules') or [])} rules, "
                            f"{len(drafted.get('scenarios') or [])} conversations drafted")
    elif built_in and current.get("rules") and not drafted:
        add("read", "done", "Rules written by hand")
    elif _state(dj) == "failed":
        add("read", "failed", dj.get("error") or "The draft failed", job_id=dj["id"])
    elif stale:
        add("read", "todo", stale)
    else:
        add("read", "todo" if profile else "waiting", "About 1 cent")

    # 3 Brief: a person says it looks right (recorded, UX pick 3A).
    b = said.get("brief")
    if drafted:
        ref = brief_ref(drafted)
        if b and b[0] == "confirmed":
            rec = Recorded(decision="confirmed", by=b[2], at=b[3], outdated=b[1] != ref)
            add("brief", "todo" if rec.outdated else "done", "A newer draft" if rec.outdated else "Confirmed", recorded=rec)
        else:
            add("brief", "todo", "To review")      # the open count is W2's, shown inside the brief
    elif built_in and current.get("rules"):
        add("brief", "skipped", "No drafted brief")
    else:
        add("brief", "waiting", "Waits for the draft")

    # 4 Tracing: what EvalGo can see (evalgo verify); the fix goes through the team's own PR.
    ver = conn.execute("SELECT conformance, report FROM verifications WHERE agent = %s", (name,)).fetchone()
    # A re-check can be a connect job (a newer commit of the agent's own repository): the newer one counts.
    vj = max((j for j in (js.get("verify"), js.get("connect")) if j), key=lambda j: j["id"], default=None)   # ids sort by time
    t = said.get("tracing")
    req = (ver[1] or {}).get("requirements", {}) if ver else {}
    missing = sum(1 for x in req.values() if x["status"] == "not met")
    if _state(vj) == "running":
        add("tracing", "running", "Checking", job_id=vj["id"])
    elif ver and ver[0] == "full":
        add("tracing", "done", "Full coverage")
    elif ver and t and t[0] == "limited":
        add("tracing", "partial", f"Limited coverage: {missing} missing", count=missing,
            recorded=Recorded(decision="limited", by=t[2], at=t[3]))
    elif ver:
        add("tracing", "todo", f"{missing} of {len(req)} missing", count=missing)
    elif _state(vj) == "failed":
        add("tracing", "failed", vj.get("error") or "The check failed", job_id=vj["id"])
    else:
        add("tracing", "todo" if profile else "waiting", "Not checked")

    # 5 Conversations: the golden set; drafted ones wait in the Inbox.
    open_sc = conn.execute("SELECT count(*) FROM inbox WHERE agent = %s AND kind = 'confirm_scenario' "
                           "AND status = 'open'", (name,)).fetchone()[0]
    golden = len(_golden(name, conn)) if profile else 0
    if open_sc:
        add("conversations", "todo", f"{open_sc} to review", count=open_sc)
    elif golden:
        add("conversations", "done", f"{golden} in the golden set", count=golden)
    else:
        add("conversations", "waiting" if not drafted else "todo", "None yet", count=0)

    # 6 Rules: approved, with at least one that must pass.
    open_rules = conn.execute("SELECT count(*) FROM inbox WHERE agent = %s AND kind = 'confirm_rule' AND status = 'open'",
                              (name,)).fetchone()[0]
    rules = current.get("rules", [])
    must = sum(1 for r in rules if r.get("severity") == "critical")
    approved = (current.get("package") or {}).get("status") == "APPROVED"
    if open_rules:
        add("rules", "todo", f"{open_rules} to review", count=open_rules)
    elif approved and must:
        add("rules", "done", f"{must} blocking, {len(rules) - must} reported", count=len(rules))
    else:
        add("rules", "waiting" if not drafted and not rules else "todo", "No blocking rule yet", count=0)

    # 7 First run, 8 Result: the latest run, practice or real (only a real one can approve).
    rj = js.get("release")
    live, practice = _latest(conn, name, True), _latest(conn, name, False)
    latest = max((r for r in (live, practice) if r), key=lambda r: r[2], default=None)
    if latest:   # a run on record finishes this step; a new one running doesn't undo it
        add("first_run", "done", ("Real model" if live else "Practice run") + (" · another running" if _state(rj) == "running" else ""),
            job_id=rj["id"] if _state(rj) == "running" else None)
    elif _state(rj) == "running":
        add("first_run", "running", f"{rj.get('done') or 0} of {rj.get('total') or '?'}", job_id=rj["id"])
    elif _state(rj) == "failed":
        add("first_run", "failed", rj.get("error") or "The run failed", job_id=rj["id"])
    else:
        add("first_run", "todo" if profile else "waiting", "Not run")
    if live:   # only a GO is a green tick (new-user test P8: a green INCOMPLETE read as success)
        shown = v.decision_view(v.shown(live[1], live[3]))
        add("result", "done" if shown["code"] == "GO" else "partial", shown["label"])
    elif practice:
        add("result", "partial", "Practice run: can't approve")
    else:
        add("result", "waiting", "Waits for a run")

    # 9 Gate: only a GitHub required check counts as enforced (decision 008a).
    gate = v.ci_gate(conn, name)
    g = said.get("gate")
    if gate["enforced"]:
        add("gate", "done", gate["status"])
    elif gate["connected"]:
        add("gate", "partial", gate["status"])
    elif g and g[0] == "later":
        add("gate", "skipped", "Not enforced", recorded=Recorded(decision="later", by=g[2], at=g[3]))
    else:
        add("gate", "todo", "Not enforced")

    # A black-box endpoint or imported traces (W2, C3): there's no code to read and nothing EvalGo
    # can run, so those steps can't be done here; they say so instead of offering a button (rule 13).
    if not profile:
        runnable, kind = _connection(name)
        if kind in ("endpoint", "traces"):
            fixed = {"source": ("done", "Black box" if kind == "endpoint" else "Imported traces"),
                     "read": ("skipped", "No code to read"), "brief": ("skipped", "No code to read"),
                     "tracing": ("partial", "Can't see inside" if kind == "endpoint" else "Traces only"),
                     "first_run": ("skipped", "EvalGo can't run it"), "result": ("skipped", "Not run")}
            for st in steps:
                if st.key in fixed and not (st.key == "read" and st.status == "done"):
                    st.status, st.detail = fixed[st.key]  # type: ignore[assignment]
                    st.job_id = None

    complete = all(s.status in RESOLVED for s in steps)
    add("done", "done" if complete else "waiting", "Ready" if complete else "")
    current_step = next((s.key for s in steps if s.status not in RESOLVED), "done")
    return SetupState(agent=name, title=title, steps=steps, current=current_step,
                      done=sum(s.status in RESOLVED for s in steps[:-1]), complete=complete, golden=golden)


@router.get("/agents/{name}/setup")
def get_setup(name: str) -> SetupState:
    from evalgo.web.jobs_api import ingest_finished
    ingest_finished()
    with store.connect() as conn:
        return setup_state(conn, name)


def critical_open(name: str) -> int:
    """Critical claims nobody has answered or kept open (W2's cited brief; lens step 2). If the
    brief can't be read, nothing can be confirmed: fail closed."""
    try:
        from evalgo import brief
        return int(brief.build(name)["readiness"]["critical_open"])
    except Exception as e:  # noqa: BLE001 — any failure to check must refuse, never confirm
        raise HTTPException(409, "EvalGo couldn't check the brief's open questions, so it can't be confirmed yet.") from e


class BriefConfirm(BaseModel):
    note: str = ""


@router.post("/agents/{name}/brief/confirm")
def confirm_brief(name: str, body: BriefConfirm, x_evalgo_token: str | None = Header(None)) -> SetupState:
    """"Looks right": recorded with who and when, against this exact draft. It approves no rule."""
    check_token(x_evalgo_token)
    with store.connect() as conn:
        connect(conn)
        drafted = store.drafted_package(conn, name)
        if not drafted:
            raise HTTPException(409, "There's no drafted brief to confirm yet.")
        open_now = critical_open(name)
        if open_now:
            raise HTTPException(409, f"{open_now} critical question{'s' if open_now > 1 else ''} still need an answer "
                                     "or to be kept open.")
        conn.execute("INSERT INTO setup_decisions (agent, step, decision, ref, note, decided_by, decided_at) "
                     "VALUES (%s, 'brief', 'confirmed', %s, %s, %s, %s)",
                     (name, brief_ref(drafted), body.note[:1000], auth.actor(), time.time()))
        return setup_state(conn, name)


@router.post("/agents/{name}/setup/{step}/skip")
def skip_step(name: str, step: Literal["tracing", "gate"], x_evalgo_token: str | None = Header(None)) -> SetupState:
    """Go on with limited coverage, or wire the gate later. Recorded; nothing is shown as enforced."""
    check_token(x_evalgo_token)
    with store.connect() as conn:
        setup_state(conn, name)
        ver = conn.execute("SELECT conformance FROM verifications WHERE agent = %s", (name,)).fetchone()
        if step == "tracing" and (not ver or ver[0] == "full"):
            raise HTTPException(409, "Limited coverage can only be accepted after a check that found gaps.")
        conn.execute("INSERT INTO setup_decisions (agent, step, decision, decided_by, decided_at) VALUES (%s,%s,%s,%s,%s)",
                     (name, step, SKIPPABLE[step], auth.actor(), time.time()))
        return setup_state(conn, name)


@router.delete("/agents/{name}/setup/{step}/skip")
def undo_skip(name: str, step: Literal["tracing", "gate"], x_evalgo_token: str | None = Header(None)) -> SetupState:
    check_token(x_evalgo_token)
    with store.connect() as conn:
        connect(conn)
        conn.execute("INSERT INTO setup_decisions (agent, step, decision, decided_by, decided_at) "
                     "VALUES (%s,%s,'undone',%s,%s)", (name, step, auth.actor(), time.time()))
        return setup_state(conn, name)


class SetupEvent(BaseModel):
    """For the audit trail (W6): every recorded setup decision, oldest first, never edited."""
    agent: str
    step: str
    decision: str
    ref: str
    note: str
    by: str
    at: float


@router.get("/agents/{name}/setup/history")
def setup_history(name: str) -> list[SetupEvent]:
    with store.connect() as conn:
        connect(conn)
        rows = conn.execute("SELECT agent, step, decision, ref, note, decided_by, decided_at FROM setup_decisions "
                            "WHERE agent = %s ORDER BY id", (name,)).fetchall()
    return [SetupEvent(agent=a, step=s, decision=d, ref=r, note=n, by=b, at=t) for a, s, d, r, n, b, t in rows]
