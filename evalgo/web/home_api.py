"""Each person's home (UX pick 1A: role homes through View as; PRODUCT_LENS "The people").

One endpoint, seven people. Each gets what they must see at a glance (the lens's third
column) as a few numbers, the work they owe, and the agents table shaped for their job.
Every number counts evidence EvalGo holds; nothing is shown as enforced unless the gate
service proved it (rule 13), and no 0-100 score across agents (decision 002, O3).
"""

import contextvars
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel

from evalgo import store
from evalgo.web import views as v
from evalgo.web.api import (FULL_RUN, AgentRow, Decision, _agent_row, _current_package, _gate_refuses, _judges, _latest,
                            _superseded, visible)
from evalgo.web.setup_api import setup_state

router = APIRouter(prefix="/api")

Persona = Literal["engineer", "pm", "eval", "release", "head_product", "head_eng", "ciso"]
Tone = Literal["go", "nogo", "wait", "review", "none"]
Column = Literal["name", "decision", "next", "setup", "coverage", "ci", "rules", "golden", "brief", "judges",
                 "evidence", "evaluated"]


class HomeAgent(AgentRow):
    setup_done: int
    setup_total: int
    setup_current: str
    setup_label: str | None
    engineer_step: str | None     # the first setup step that's the engineer's to do
    engineer_label: str | None
    golden: int
    open_scenarios: int
    judges: int
    judges_calibrated: int
    brief: Literal["confirmed", "to_confirm", "outdated", "none"]
    egress: int
    critical: int | None = None           # open critical findings (W5); None: couldn't tell


class Card(BaseModel):
    key: str
    label: str
    value: str
    tone: Tone
    hint: str | None              # a tooltip, never on the screen itself


class WorkAction(BaseModel):
    label: str
    to: Literal["agent", "setup", "inbox", "library"]
    tab: str | None = None
    release: str | None = None
    step: str | None = None
    finding: str | None = None


class WorkItem(BaseModel):
    agent: str
    title: str
    detail: str | None
    tone: Tone
    action: WorkAction


class Home(BaseModel):
    persona: Persona
    cards: list[Card]
    filter: str | None
    work: list[WorkItem]
    agents: list[HomeAgent]
    columns: list[Column]
    total: int


# Setup steps an engineer does; the brief, conversations and rules are the PM's (lens: who acts).
ENGINEER_STEPS = ("source", "read", "tracing", "first_run")


def _extras(conn, row: AgentRow) -> HomeAgent:
    st = setup_state(conn, row.name)
    nxt = next((s for s in st.steps if s.key == st.current), None)
    mine = next((s for s in st.steps if s.key in ENGINEER_STEPS and s.status not in ("done", "partial", "skipped")), None)
    judges, trusted = _judge_trust(row.name)
    brief_step = next(s for s in st.steps if s.key == "brief")
    brief = ("confirmed" if brief_step.status == "done" else "outdated" if brief_step.recorded
             else "to_confirm" if brief_step.status == "todo" else "none")
    live = _latest(conn, row.name, True)
    egress = sum("egress attempt" in i for i in (live[4].get("integrity_issues") or [])) if live else 0
    open_sc = conn.execute("SELECT count(*) FROM inbox WHERE agent = %s AND kind = 'confirm_scenario' "
                           "AND status = 'open'", (row.name,)).fetchone()[0]
    return HomeAgent(**row.model_dump(), setup_done=st.done, setup_total=9, setup_current=st.current,
                     setup_label=nxt.label if nxt and not st.complete else None,
                     engineer_step=mine.key if mine else None, engineer_label=mine.label if mine else None,
                     golden=st.golden,
                     open_scenarios=open_sc, judges=judges, judges_calibrated=trusted,
                     brief=brief, egress=egress)


def _judge_trust(agent: str) -> tuple[int, int]:
    """(judges, trusted to block), from W3's single answer (J6/J7). If it can't tell, none is trusted."""
    try:
        from evalgo.judges import plan_judges
        js = plan_judges(agent)
        return len(js), sum(1 for j in js.values() if j.get("trusted") is True)
    except Exception:  # noqa: BLE001
        return len(_judges(_current_package(agent) or {})), 0


def _critical_findings(severity: str | None = "critical") -> dict[str, list] | None:
    """Open findings per agent (W5): critical ones for the CISO, all of them for the PM's "what
    production taught us". None if they can't be read."""
    try:
        from evalgo.web.production_api import open_findings
        out: dict[str, list] = {}
        for f in open_findings(severity=severity, limit=500):
            out.setdefault(f.agent, []).append(f)
        return out
    except Exception:  # noqa: BLE001
        return None


def _frac(n: int, total: int) -> str:
    return f"{n} / {total}"


NOT_CLEARED = ("INCOMPLETE", "EXPIRED", "OUTDATED", None, "NEEDS_REVIEW")
SOON = 3 * 86400

# Which agents each card's filter keeps.
FILTERS = {
    "setup": lambda a: a.engineer_step is not None,          # the engineer's own setup steps still open
    "go": lambda a: a.decision.code == "GO" and not a.gate_refuses,        # a GO the gate refuses isn't counted as one
    "bar": lambda a: a.decision.code == "GO" and not a.gate_refuses and a.required_missing == 0,
    "required": lambda a: (a.required_missing or 0) > 0,   # agents with a plan that lacks a required standard
    "critical": lambda a: (a.critical or 0) > 0,
    "nogo": lambda a: a.decision.code == "NO_GO",
    "review": lambda a: a.decision.code == "NEEDS_REVIEW",
    "notcleared": lambda a: a.decision.code in NOT_CLEARED or bool(a.gate_refuses),
    "limited": lambda a: a.limited_coverage,
    "rules": lambda a: a.open_rules > 0,
    "scenarios": lambda a: a.open_scenarios > 0,
    "brief": lambda a: a.brief in ("to_confirm", "outdated"),
    "norules": lambda a: a.rules_must == 0,
    "uncalibrated": lambda a: a.judges > a.judges_calibrated,
    "unenforced": lambda a: not a.ci.enforced,
    "unsigned": lambda a: a.signed is not True,
    "egress": lambda a: a.egress > 0,
    "expiring": lambda a: bool(a.expires_at and a.decision.code == "GO" and a.expires_at - time.time() < SOON),
}

COLUMNS: dict[str, list[str]] = {
    "engineer": ["name", "decision", "setup", "coverage", "next"],
    "pm": ["name", "decision", "setup", "rules", "golden", "brief"],
    "eval": ["name", "setup", "judges", "golden", "rules", "decision"],
    "release": ["name", "decision", "next", "ci", "evaluated"],
    "head_product": ["name", "decision", "setup", "rules", "brief"],
    "head_eng": ["name", "decision", "ci", "coverage", "setup"],
    "ciso": ["name", "decision", "ci", "evidence"],
}


def _count(rows, key) -> int:
    return sum(1 for a in rows if FILTERS[key](a))


def _cards(p: str, rows: list[HomeAgent], spend: dict | None) -> list[Card]:
    n = len(rows)
    c = lambda key, label, value, tone="none", hint=None: Card(key=key, label=label, value=str(value), tone=tone, hint=hint)  # noqa: E731
    go, nogo = _count(rows, "go"), _count(rows, "nogo")
    enforced = n - _count(rows, "unenforced")
    if p == "engineer":
        return [c("setup", "Setting up", _count(rows, "setup"), "wait"),
                c("nogo", "Blocked", nogo, "nogo" if nogo else "none", "NO-GO: a blocking rule was broken"),
                c("notcleared", "Not cleared", _count(rows, "notcleared"), "wait", "INCOMPLETE, NEEDS REVIEW, expired or never run"),
                c("limited", "Limited coverage", _count(rows, "limited"), "wait", "EvalGo can't see everything the Integration Spec asks for")]
    if p == "pm":
        return [c("rules", "Rules to review", sum(a.open_rules for a in rows), "review"),
                c("scenarios", "Conversations to review", sum(a.open_scenarios for a in rows), "review"),
                c("brief", "Briefs to confirm", _count(rows, "brief"), "wait"),
                c("norules", "Blocking rules in use", sum(a.rules_must for a in rows), hint="Rules that must pass for a GO")]
    if p == "eval":
        judges = sum(a.judges for a in rows)
        unc = sum(a.judges - a.judges_calibrated for a in rows)
        return [c("uncalibrated", "LLM judges", judges, hint="Judges used by the agents' current rules"),
                c("uncalibrated", "Not calibrated", unc, "wait" if unc else "none", "An untested judge can't block a release"),
                c("review", "Releases to review", _count(rows, "review"), "review", "NEEDS REVIEW: a judge was unsure in a release run"),
                c("scenarios", "Golden conversations", sum(a.golden for a in rows))]
    if p == "release":
        return [c("go", "GO", go, "go", "Real-model GO; whether a release needs it is the gate's job"),
                c("nogo", "Blocked", nogo, "nogo" if nogo else "none"),
                c("review", "Needs review", _count(rows, "review"), "review"),
                c("notcleared", "Not cleared", _count(rows, "notcleared") - _count(rows, "review"), "wait")]
    if p == "head_product":
        return [c("bar", "Meet the bar", _frac(_count(rows, "bar"), n), "go",
                  "Real-model GO, with every required standard in its plan"),
                c("required", "Required standards missing", _count(rows, "required"), "wait",
                  "Agents whose plan lacks a required org standard: the gate doesn't check it yet"),
                c("norules", "Without blocking rules", _count(rows, "norules"), "wait"),
                c("brief", "Briefs to confirm", _count(rows, "brief"), "wait")]
    if p == "head_eng":
        spent = (f"${spend['spent_usd']:.2f} / ${spend['cap_usd']:.2f}" if spend and spend.get("cap_usd") is not None
                 and spend.get("spent_usd") is not None else "Unknown")
        return [c("go", "GO", _frac(go, n), "go"),
                c("unenforced", "Gate enforced", _frac(enforced, n), "go" if n and enforced == n else "wait",
                  "Only a GitHub required check, proven by a blocked PR, counts"),
                c("limited", "Limited coverage", _count(rows, "limited"), "wait"),
                c("spend", "Real-model spend", spent, hint=(spend or {}).get("model") or "The VM's spend ledger")]
    # ciso
    unsigned = _count(rows, "unsigned")
    return [c("unenforced", "Gate enforced", _frac(enforced, n), "go" if n and enforced == n else "wait",
              "Only a GitHub required check, proven by a blocked PR, counts"),
            c("unsigned", "Signed results", _frac(n - unsigned, n), "go" if not unsigned else "wait",
              "Real-model results whose signature EvalGo verified"),
            c("critical", "Critical findings", "?" if any(a.critical is None for a in rows) else sum(a.critical or 0 for a in rows),
              "nogo" if any(a.critical for a in rows) else "none",
              "Open critical findings from releases and live traffic, leaks included"),
            c("expiring", "GO expiring in 3 days", _count(rows, "expiring"), "wait")]


def _act(a: HomeAgent, setup_first: bool = True) -> WorkAction:
    """Where the agent's next step is done. The release owner goes to the result, not the setup."""
    if setup_first and a.engineer_step and a.engineer_step != "first_run":
        return WorkAction(label="Continue setup", to="setup", step=a.engineer_step)
    code = a.decision.code
    if code == "NEEDS_REVIEW":
        return WorkAction(label="Review", to="inbox")
    if code in ("NO_GO", "INCOMPLETE") and a.release_id:
        return WorkAction(label="Open result", to="agent", tab="runs", release=a.release_id)
    if a.superseded_by:
        return WorkAction(label="Open result", to="agent", tab="runs", release=a.superseded_by)
    if a.gate_refuses:
        return WorkAction(label="Adopt standards", to="agent", tab="evaluation")
    if code in (None, "EXPIRED", "OUTDATED"):
        return (WorkAction(label="Run evaluation", to="agent", tab="runs") if a.runnable
                else WorkAction(label="Open", to="agent", tab="overview"))
    return WorkAction(label="Wire the gate", to="agent", tab="gate")


def _tone(a: HomeAgent) -> str:
    if a.gate_refuses:
        return "nogo"
    return {"go": "go", "nogo": "nogo", "review": "review", "incomplete": "wait", "expired": "wait"}.get(a.decision.tone, "none")


def _work(p: str, rows: list[HomeAgent], findings: dict[str, list] | None = None) -> list[WorkItem]:
    w: list[WorkItem] = []
    W = lambda a, title, action, detail=None, tone="none": w.append(  # noqa: E731
        WorkItem(agent=a.name, title=title, detail=detail, tone=tone, action=action))
    for a in rows:
        if p == "engineer":
            if a.engineer_step:
                W(a, f"Setup: {a.engineer_label}", WorkAction(label="Continue", to="setup", step=a.engineer_step),
                  f"{a.setup_done} of 9", "wait")
            elif a.decision.code != "GO" or not a.ci.enforced:
                W(a, a.next_step, _act(a), a.reason, _tone(a))
        elif p == "pm":
            if a.open_rules:
                W(a, f"{a.open_rules} drafted rule{'s' if a.open_rules > 1 else ''}", WorkAction(label="Review", to="inbox"), tone="review")
            if a.open_scenarios:
                W(a, f"{a.open_scenarios} drafted conversation{'s' if a.open_scenarios > 1 else ''}",
                  WorkAction(label="Review", to="inbox"), tone="review")
            if a.brief in ("to_confirm", "outdated"):
                W(a, "Brief to confirm" if a.brief == "to_confirm" else "Brief changed", WorkAction(label="Open brief", to="setup", step="brief"), tone="wait")
            n = len((findings or {}).get(a.name, []))
            if n:   # what production taught us (the lens): it was only on the agent's Improve tab
                W(a, f"{n} production issue{'s' if n > 1 else ''} to act on", WorkAction(label="Open", to="agent", tab="improve"),
                  (findings or {})[a.name][0].title, "wait")
        elif p == "eval":
            if a.decision.code == "NEEDS_REVIEW":
                W(a, "Judge unsure", WorkAction(label="Review", to="inbox"), a.reason, "review")
            if a.judges > a.judges_calibrated:
                W(a, f"{a.judges - a.judges_calibrated} judge{'s' if a.judges - a.judges_calibrated > 1 else ''} not calibrated",
                  WorkAction(label="Open", to="agent", tab="evaluation"), tone="wait")
            if not a.golden:
                W(a, "No golden conversations", WorkAction(label="Open", to="agent", tab="evaluation"), tone="wait")
        elif p == "release":
            if a.gate_refuses:
                W(a, "GO refused at the gate", _act(a, setup_first=False), a.gate_refuses, "nogo")
            elif a.decision.code != "GO":
                W(a, a.decision.label, _act(a, setup_first=False), a.reason or a.next_step, _tone(a))
            elif FILTERS["expiring"](a):
                W(a, "GO expires soon", WorkAction(label="Run evaluation", to="agent", tab="runs"), tone="wait")
        elif p == "head_product":
            if not a.rules_must:
                W(a, "No blocking rules", WorkAction(label="Open", to="agent", tab="evaluation"), tone="wait")
            if a.brief in ("to_confirm", "outdated"):
                W(a, "Brief to confirm", WorkAction(label="Open brief", to="setup", step="brief"), tone="wait")
        elif p == "head_eng":
            if not a.ci.enforced:
                W(a, a.ci.status, WorkAction(label="Open gate", to="agent", tab="gate"), a.ci.note,
                  "nogo" if a.ci.tone == "nogo" else "wait")
        else:  # ciso
            for f in (findings or {}).get(a.name, [])[:3]:
                W(a, f.title, WorkAction(label="Open finding", to="agent", tab="live", finding=str(f.id)),
                  " · ".join(x for x in ("Simulated" if getattr(f, "simulated", False) else "",
                                         "Blocking rule" if f.blocking else "", f.source) if x), "nogo")
            if a.signed is False:
                W(a, "Signature not verified", WorkAction(label="Open result", to="agent", tab="runs", release=a.release_id),
                  tone="nogo")
            if a.egress:
                W(a, f"{a.egress} outside call{'s' if a.egress > 1 else ''} blocked",
                  WorkAction(label="Open result", to="agent", tab="runs", release=a.release_id), tone="nogo")
            if a.decision.code == "NO_GO":
                W(a, "NO-GO", WorkAction(label="Open result", to="agent", tab="runs", release=a.release_id), a.reason, "nogo")
            if not a.ci.enforced:
                W(a, a.ci.status, WorkAction(label="Open gate", to="agent", tab="gate"), tone="wait")
    order = {"nogo": 0, "review": 1, "wait": 2, "none": 3, "go": 4}
    return sorted(w, key=lambda x: order[x.tone])


SORT = {
    "engineer": lambda a: (a.setup_current == "done", a.decision.code == "GO", a.name),
    "release": lambda a: ({"NO_GO": 0, "NEEDS_REVIEW": 1, "INCOMPLETE": 2, "EXPIRED": 3, "OUTDATED": 3, None: 4, "GO": 5}
                          .get(a.decision.code, 4), a.name),
    "pm": lambda a: (-(a.open_rules + a.open_scenarios), a.name),
    "eval": lambda a: (-(a.judges - a.judges_calibrated), a.name),
    "head_product": lambda a: (a.rules_must > 0, a.name),
    "head_eng": lambda a: (a.ci.enforced, a.name),
    "ciso": lambda a: (a.ci.enforced and a.signed is True, -a.egress, a.name),
}


def _one(name: str, title: str) -> HomeAgent:
    with store.connect() as conn:
        return _extras(conn, _agent_row(conn, name, title))


def _rows(names: list[tuple[str, str]]) -> list[HomeAgent]:
    """Each agent's row is mostly waiting on the database, so agents are read side by side,
    each on its own connection, with this request's context (who is asking) carried over."""
    if not names:
        return []
    first = _one(*names[0])        # first on its own: tables a fresh database still needs get created once, not in a race
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(names) - 1))) as pool:
        futures = [pool.submit(contextvars.copy_context().run, _one, n, t) for n, t in names[1:]]
        return [first, *(f.result() for f in futures)]


@router.get("/home")
def home(as_: Persona = Query("engineer", alias="as"), filter: str | None = Query(None, max_length=20),
         q: str = Query("", max_length=200)) -> Home:
    """What this person opens EvalGo for: their numbers, their work, their view of the agents."""
    from evalgo.web.jobs_api import budget, ingest_finished
    ingest_finished()
    with store.connect() as conn:
        names = [(n, t) for n, t in conn.execute("SELECT name, title FROM agents").fetchall() if visible(n)]
    rows = _rows(names)
    findings = _critical_findings() if as_ == "ciso" else _critical_findings(None) if as_ == "pm" else None
    for a in rows:
        a.critical = None if findings is None or as_ != "ciso" else len(findings.get(a.name, []))
    spend = budget().model_dump() if as_ == "head_eng" else None
    cards = _cards(as_, rows, spend)
    work = _work(as_, sorted(rows, key=SORT[as_]), findings)
    shown = [a for a in rows if (filter not in FILTERS or FILTERS[filter](a))
             and (not q or q.lower() in f"{a.name} {a.title}".lower())]
    return Home(persona=as_, cards=cards, filter=filter if filter in FILTERS else None, work=work,
                agents=sorted(shown, key=SORT[as_]), columns=COLUMNS[as_], total=len(rows))



class AgentDot(BaseModel):
    name: str
    title: str
    decision: Decision
    gate_refuses: bool = False   # a GO the gate refuses (decision 012) is never shown green


@router.get("/agents-summary")
def agents_summary() -> list[AgentDot]:
    """Every agent's name and current real-model decision, for the sidebar: two queries, not a full row each."""
    with store.connect() as conn:
        names = conn.execute("SELECT name, title FROM agents ORDER BY name").fetchall()
        latest = {a: (rid, d, exp) for a, rid, d, exp in conn.execute(
            "SELECT DISTINCT ON (agent) agent, release_id, decision, expires_at FROM releases WHERE mode = 'live' "
            f"AND release->>'mutant' IS NULL AND {FULL_RUN} ORDER BY agent, created_at DESC, release_id DESC").fetchall()}
        from evalgo.agents import AGENTS
        out = []
        for n, t in names:
            if not visible(n):
                continue
            d = Decision(**v.decision_view(v.shown(*latest[n][1:]) if n in latest else None))
            refused = d.code == "GO" and n in AGENTS and bool(_gate_refuses(n) or _superseded(conn, n, latest[n][0]))
            out.append(AgentDot(name=n, title=t, decision=d, gate_refuses=refused))
    return out
