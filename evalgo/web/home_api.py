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
from evalgo.web.api import FULL_RUN, AgentRow, Decision, _agent_row, _current_package, _judges, _latest, _ready, visible
from evalgo.web.setup_api import setup_state

router = APIRouter(prefix="/api")

Persona = Literal["engineer", "pm", "eval", "release", "head_product", "head_eng", "ciso"]
Tone = Literal["go", "nogo", "wait", "review", "none"]
Column = Literal["name", "decision", "next", "setup", "coverage", "ci", "rules", "golden", "brief", "judges",
                 "evidence", "evaluated", "standards"]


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
    check: str | None = None          # PM session: open this check's drawer on the Evaluation tab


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


def engineer_step(st) -> tuple[str | None, str | None]:
    """The first setup step that's the engineer's to do, and its label. A connection whose test conversation
    failed counts as open (Step 2f): every run would fail the same way until it's fixed."""
    for s in st.steps:
        if s.key not in ENGINEER_STEPS:
            continue
        if s.key == "source" and s.status == "partial":
            return s.key, "Test conversation"
        if s.status not in ("done", "partial", "skipped"):
            return s.key, s.label
    return None, None


def _extras(conn, row: AgentRow) -> HomeAgent:
    st = setup_state(conn, row.name)
    nxt = next((s for s in st.steps if s.key == st.current), None)
    mine_key, mine_label = engineer_step(st)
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
                     engineer_step=mine_key, engineer_label=mine_label,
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


def _untested_judge_check(agent: str) -> str | None:
    """The first check in the agent's plan whose LLM judge isn't trusted yet (its drawer offers the test)."""
    try:
        from evalgo.judges import plan_judges
        from packages import standards
        untested = {j for j, v in plan_judges(agent).items() if not v.get("trusted")}
        for r in (_current_package(agent) or {}).get("rules", []):
            if untested & set(standards.judges_used(r.get("requirement"))):
                return r["id"]
    except Exception:  # noqa: BLE001 - the link still opens the Evaluation tab
        return None
    return None


def _product_checks() -> "WorkItem":
    """The head of product's standing entry: the org's product checks live in the Library."""
    detail = None
    try:
        from evalgo import library
        std = [c for c in library.catalog() if c["kind"] in ("domain", "baseline", "capability")]
        drafts = sum(1 for c in std if not c.get("latest"))
        detail = f"{len(std)} standard{'s' if len(std) != 1 else ''}" + (f" · {drafts} draft{'s' if drafts != 1 else ''}" if drafts else "")
    except Exception:  # noqa: BLE001
        pass
    return WorkItem(agent="", title="Product checks every agent must pass", detail=detail, tone="none",
                    action=WorkAction(label="Open Library", to="library", tab="standards"))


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


NOT_CLEARED = ("INCOMPLETE", "EXPIRED", "REEVALUATE", "NOT_CLEARED", None, "NEEDS_REVIEW")
SOON = 3 * 86400

# Which agents each card's filter keeps.
FILTERS = {
    "setup": lambda a: a.engineer_step is not None,          # the engineer's own setup steps still open
    "go": lambda a: a.decision.code == "GO",        # a signed GO that doesn't clear a release isn't shown as GO
    "bar": lambda a: a.decision.code == "GO" and a.required_missing == 0,
    "required": lambda a: (a.required_missing or 0) > 0,   # agents with a plan that lacks a required standard
    "critical": lambda a: (a.critical or 0) > 0,
    "nogo": lambda a: a.decision.code == "NO_GO",
    "review": lambda a: a.decision.code == "NEEDS_REVIEW",
    "notcleared": lambda a: a.decision.code in NOT_CLEARED,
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
    "ciso": ["name", "decision", "ci", "standards", "evidence"],   # risk and org R2: who complies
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
                c("uncalibrated", "Not tested", unc, "wait" if unc else "none", "An untested judge can't block a release"),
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
    # ciso (risk and org R2, R3): what's enforced, who complies, what's open, what expires
    missing = _count(rows, "required")
    return [c("unenforced", "Gate enforced", _frac(enforced, n), "go" if n and enforced == n else "wait",
              "Only a GitHub required check, proven by a blocked PR, counts"),
            c("required", "Missing a required standard", missing, "wait" if missing else "none",
              "Until the agent adopts it, the gate refuses its GO"),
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
    if a.readiness == "standards":
        return WorkAction(label="Adopt standards", to="agent", tab="evaluation")
    if a.readiness == "gate":
        return WorkAction(label="Open gate", to="agent", tab="gate")
    if code in (None, "EXPIRED", "REEVALUATE", "NOT_CLEARED"):
        return (WorkAction(label="Run evaluation", to="agent", tab="runs") if a.runnable
                else WorkAction(label="Open", to="agent", tab="overview"))
    return WorkAction(label="Wire the gate", to="agent", tab="gate")


def _tone(a: HomeAgent) -> str:
    return {"go": "go", "nogo": "nogo", "review": "review", "incomplete": "wait", "expired": "wait"}.get(a.decision.tone, "none")


def _pending_exceptions() -> dict[str, list[tuple[str, str]]]:
    """Exception requests waiting for the release owner, per agent: (release, the rule's id)."""
    from evalgo import waivers
    out: dict[str, list[tuple[str, str]]] = {}
    with store.connect() as conn:
        waivers.ensure(conn)
        for agent, rid, rule in conn.execute("SELECT agent, release_id, rule FROM exceptions WHERE kind = 'waiver' "
                                             "AND status = 'requested' ORDER BY requested_at").fetchall():
            out.setdefault(agent, []).append((rid, rule))
    return out


def _work(p: str, rows: list[HomeAgent], findings: dict[str, list] | None = None,
          pending: dict[str, list[tuple[str, str]]] | None = None) -> list[WorkItem]:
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
            if not a.rules_must and a.rules_reported:   # PM session (P3): say what "good" means
                W(a, "Nothing blocks a release yet", WorkAction(label="Add check", to="agent", tab="evaluation"), tone="wait")
            n = len((findings or {}).get(a.name, []))
            if n:   # what production taught us (the lens): it was only on the agent's Improve tab
                W(a, f"{n} production issue{'s' if n > 1 else ''} to act on", WorkAction(label="Open", to="agent", tab="improve"),
                  (findings or {})[a.name][0].title, "wait")
        elif p == "eval":
            if a.decision.code == "NEEDS_REVIEW":
                W(a, "Judge unsure", WorkAction(label="Review", to="inbox"), a.reason, "review")
            if a.judges > a.judges_calibrated:   # PM session (E1): straight to the check whose judge needs testing
                W(a, f"{a.judges - a.judges_calibrated} judge{'s' if a.judges - a.judges_calibrated > 1 else ''} not tested",
                  WorkAction(label="Test judge", to="agent", tab="evaluation", check=_untested_judge_check(a.name)), tone="wait")
            if not a.golden:
                W(a, "No golden conversations", WorkAction(label="Open", to="agent", tab="evaluation"), tone="wait")
        elif p == "release":
            for e in (pending or {}).get(a.name, []):
                W(a, "Exception requested", WorkAction(label="Decide", to="agent", tab="runs", release=e[0]), e[1], "review")
            if a.gate_refuses:     # a signed GO that doesn't clear a release now (evalgo.readiness)
                W(a, a.decision.sentence, _act(a, setup_first=False), a.gate_refuses, _tone(a))
            elif a.decision.code is not None and a.decision.code != "GO":
                W(a, a.decision.label, _act(a, setup_first=False), a.reason or a.next_step, _tone(a))
            elif FILTERS["expiring"](a):
                W(a, "GO expires soon", WorkAction(label="Run evaluation", to="agent", tab="runs"), tone="wait")
        elif p == "head_product":
            if a.required_missing:   # PM session (H1): the product bar the gate doesn't check on this agent yet
                W(a, f"{a.required_missing} required standard{'s' if a.required_missing > 1 else ''} not adopted",
                  WorkAction(label="Review impact", to="agent", tab="evaluation"), tone="wait")
            if not a.rules_must:
                W(a, "No blocking rules", WorkAction(label="Open", to="agent", tab="evaluation"), tone="wait")
            if a.brief in ("to_confirm", "outdated"):
                W(a, "Brief to confirm", WorkAction(label="Open brief", to="setup", step="brief"), tone="wait")
        elif p == "head_eng":
            if a.ci.status in ("Broken", "Can't check"):
                W(a, a.ci.status, WorkAction(label="Open gate", to="agent", tab="gate"), a.ci.plain,
                  "nogo" if a.ci.tone == "nogo" else "wait")
            if a.gate_refuses:
                W(a, a.decision.sentence, _act(a, setup_first=False), a.gate_refuses, _tone(a))
        else:  # ciso: each finding once (the same rule broke several times), no "Not connected" per agent
            seen: set[str] = set()
            for f in [f for f in (findings or {}).get(a.name, []) if not (f.title in seen or seen.add(f.title))][:3]:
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
            if a.ci.status in ("Broken", "Can't check"):
                W(a, a.ci.status, WorkAction(label="Open gate", to="agent", tab="gate"), a.ci.plain, "nogo" if a.ci.tone == "nogo" else "wait")
    order = {"nogo": 0, "review": 1, "wait": 2, "none": 3, "go": 4}
    return sorted(w, key=lambda x: order[x.tone])


SORT = {
    "engineer": lambda a: (a.setup_current == "done", a.decision.code == "GO", a.name),
    "release": lambda a: ({"NO_GO": 0, "NOT_CLEARED": 0, "NEEDS_REVIEW": 1, "INCOMPLETE": 2, "EXPIRED": 3, "REEVALUATE": 3, None: 4, "GO": 5}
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
    work = _work(as_, sorted(rows, key=SORT[as_]), findings, _pending_exceptions() if as_ == "release" else None)
    if as_ == "head_product":     # PM session (H1): their own job, setting the product checks, one click from home
        work.insert(0, _product_checks())
    shown = [a for a in rows if (filter not in FILTERS or FILTERS[filter](a))
             and (not q or q.lower() in f"{a.name} {a.title}".lower())]
    return Home(persona=as_, cards=cards, filter=filter if filter in FILTERS else None, work=work,
                agents=sorted(shown, key=SORT[as_]), columns=COLUMNS[as_], total=len(rows))



class AgentDot(BaseModel):
    name: str
    title: str
    decision: Decision


@router.get("/agents-summary")
def agents_summary() -> list[AgentDot]:
    """Every agent's name and current real-model decision, for the sidebar: two queries, not a full row each."""
    with store.connect() as conn:
        names = conn.execute("SELECT name, title FROM agents ORDER BY name").fetchall()
        latest = {a: (rid, d, exp) for a, rid, d, exp in conn.execute(
            "SELECT DISTINCT ON (agent) agent, release_id, decision, expires_at FROM releases WHERE mode = 'live' "
            f"AND release->>'mutant' IS NULL AND {FULL_RUN} ORDER BY agent, created_at DESC, release_id DESC").fetchall()}
        out = []
        for n, t in names:
            if not visible(n):
                continue
            code = v.shown(*latest[n][1:]) if n in latest else None
            if code == "GO" and (ready := _ready(conn, n, latest[n][0])):
                code = ready.code     # the same answer as the agent's own page
            out.append(AgentDot(name=n, title=t, decision=Decision(**v.decision_view(code))))
    return out
