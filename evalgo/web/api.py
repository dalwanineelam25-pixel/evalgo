"""EvalGo's JSON API: one endpoint per screen job (decision 006).

Read-only over the store, except Inbox decisions and feedback on findings, which
need the per-process token in the X-EvalGo-Token header (a cross-site page can't
send a custom header without a CORS preflight, and this API allows none).
Every decision comes from the signed result; nothing here computes a verdict.
"""

import json
import secrets
import time
from collections import Counter
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel

from evalgo import store
from evalgo.web import views as v

router = APIRouter(prefix="/api")
TOKEN = secrets.token_urlsafe(24)
OPERATOR = "local operator (no login yet)"


def check_token(token: str | None) -> None:
    if not secrets.compare_digest(token or "", TOKEN):
        raise HTTPException(403, "This page has expired. Reload it and try again.")


# --- shared shapes -------------------------------------------------------------

class Decision(BaseModel):
    code: str | None
    label: str
    sentence: str
    tone: str
    answer: str


class CiGate(BaseModel):
    connected: bool
    enforced: bool
    status: str
    plain: str
    note: str
    tone: Literal["go", "nogo", "wait"]


class PracticeRun(BaseModel):
    release_id: str
    decision: Decision
    at: float


class Session(BaseModel):
    token: str
    operator: str


class Rule(BaseModel):
    id: str
    statement: str
    severity: str
    advisory: bool
    status: str | None = None


def _rules(pkg: dict) -> list[Rule]:
    return [Rule(id=r["id"], statement=r.get("statement") or r["id"], severity=r["severity"],
                 advisory=r["severity"] != "critical", status=r.get("truth_status")) for r in pkg.get("rules", [])]


@router.get("/session")
def session() -> Session:
    """The token the app sends with every change, and who is acting (login is O16)."""
    return Session(token=TOKEN, operator=OPERATOR)


# --- Agents -------------------------------------------------------------------

class AgentRow(BaseModel):
    name: str
    title: str
    limited_coverage: bool
    decision: Decision
    release_id: str | None
    evaluated_at: float | None
    practice: PracticeRun | None
    next_step: str
    reason: str | None
    ci: CiGate
    needs_attention: bool
    command: str
    next_trial: str | None = None


class AgentCounts(BaseModel):
    total: int
    cleared: int
    blocked: int
    not_cleared: int
    connected: int


class AgentList(BaseModel):
    agents: list[AgentRow]
    counts: AgentCounts


def _latest(conn, name: str, live: bool):
    """Only a real-model run can approve a release (owner decision O18); mutants never count."""
    return conn.execute("SELECT release_id, decision, created_at, expires_at, gate_result, release FROM releases "
                        f"WHERE agent = %s AND release->>'mutant' IS NULL AND mode {'=' if live else '<>'} 'live' "
                        "ORDER BY created_at DESC LIMIT 1", (name,)).fetchone()


def _agent_row(conn, name: str, title: str) -> AgentRow:
    latest, practice = _latest(conn, name, True), _latest(conn, name, False)
    gate = v.ci_gate(conn, name)
    ver = conn.execute("SELECT conformance FROM verifications WHERE agent = %s", (name,)).fetchone()
    code = v.shown(latest[1], latest[3]) if latest else None
    diag = v.diagnosis(latest[4], v.package(conn, latest[5])) if latest else None
    return AgentRow(
        name=name, title=title, limited_coverage=bool(ver and ver[0] != "full"),
        decision=Decision(**v.decision_view(code)),
        release_id=latest[0] if latest else None, evaluated_at=latest[2] if latest else None,
        practice=PracticeRun(release_id=practice[0], decision=Decision(**v.decision_view(v.shown(practice[1], practice[3]))),
                             at=practice[2]) if practice else None,
        next_step=v.next_action(code, gate["enforced"], diag),
        reason=v.main_reason(diag) if diag and code not in ("GO", None) else None,
        ci=CiGate(**gate), needs_attention=code != "GO" or not gate["enforced"], command=v.run_command(name),
        next_trial=_first_stopped(conn, latest[0]) if latest and diag and diag["stopped"] else None)


def _first_stopped(conn, release_id: str) -> str | None:
    """The first trial that stopped early: the concrete place to start when a run is INCOMPLETE."""
    rows = conn.execute("SELECT trial_id FROM trials WHERE release_id = %s "
                        "AND evidence->'facts'->>'stopped_early' IS NOT NULL", (release_id,)).fetchall()
    return min((r[0] for r in rows), key=v.natural, default=None)


@router.get("/agents")
def agents(view: Literal["all", "attention"] = "all", q: str = "",
           sort: Literal["name", "decision", "evaluated"] = "name") -> AgentList:
    """Every agent with its real-model decision, next step and CI gate; filtered and sorted here."""
    from evalgo.web.jobs_api import ingest_finished
    ingest_finished()          # results of runs started from the app appear without `evalgo ingest`
    with store.connect() as conn:
        rows = [_agent_row(conn, n, t) for n, t in conn.execute("SELECT name, title FROM agents").fetchall()]
    counts = AgentCounts(total=len(rows), cleared=sum(r.decision.code == "GO" for r in rows),
                         blocked=sum(r.decision.code == "NO_GO" for r in rows),
                         not_cleared=sum(r.decision.code not in ("GO", "NO_GO") for r in rows),
                         connected=sum(r.ci.connected for r in rows))
    if view == "attention":
        rows = [r for r in rows if r.needs_attention]
    if q:
        rows = [r for r in rows if q.lower() in f"{r.name} {r.title}".lower()]
    order = {"NO_GO": 0, "NEEDS_REVIEW": 1, "INCOMPLETE": 2, "EXPIRED": 3, None: 4, "GO": 5}
    key = {"name": lambda r: r.name, "decision": lambda r: (order.get(r.decision.code, 4), r.name),
           "evaluated": lambda r: -(r.evaluated_at or 0)}[sort]
    return AgentList(agents=sorted(rows, key=key), counts=counts)


class SpecItem(BaseModel):
    code: str
    title: str
    status: str
    detail: str


class Fix(BaseModel):
    fix: str
    observed: str


class Coverage(BaseModel):
    full: bool
    checked_at: float
    missing: list[SpecItem]
    other: list[SpecItem]
    fixes: list[Fix]
    brief: dict


class GateCheck(BaseModel):
    passed: bool
    reason: str
    where: str
    counts_as_ci: bool
    ci_run: str | None
    digest: str
    at: float


class JourneyAction(BaseModel):
    label: str
    tab: Literal["runs", "plan", "gate"] | None = None
    goto: Literal["inbox"] | None = None
    run: bool = False
    command: str | None = None


class JourneyStage(BaseModel):
    n: int
    name: str
    status: Literal["done", "partial", "todo"]
    detail: str
    action: JourneyAction | None


class Journey(BaseModel):
    """UX §5: from zero to an enforced first release. The server decides every status."""
    stages: list[JourneyStage]
    done: int
    next: int | None


class AgentDetail(BaseModel):
    row: AgentRow
    package_id: str | None
    package_version: str | None
    rules: list[Rule]
    coverage: Coverage | None
    checks: list[GateCheck]
    command: str
    journey: Journey


@router.get("/agents/{name}")
def agent(name: str) -> AgentDetail:
    with store.connect() as conn:
        found = conn.execute("SELECT title FROM agents WHERE name = %s", (name,)).fetchone()
        if not found:
            raise HTTPException(404, f"There's no agent called “{name}”.")
        row = _agent_row(conn, name, found[0])
        latest = _latest(conn, name, True) or _latest(conn, name, False)
        pkg = v.package(conn, latest[5]) if latest else {}
        ver = conn.execute("SELECT conformance, report, brief, updated_at FROM verifications WHERE agent = %s",
                           (name,)).fetchone()
        checks = conn.execute("SELECT passed, reason, source, checked_at, digest, ci_run FROM checks "
                              "WHERE agent = %s ORDER BY checked_at DESC LIMIT 10", (name,)).fetchall()
        drafted = conn.execute("SELECT body FROM packages WHERE agent = %s AND id LIKE %s ORDER BY updated_at DESC LIMIT 1",
                               (name, "%-discovered")).fetchone()
        open_drafts = conn.execute("SELECT count(*) FROM inbox WHERE agent = %s AND kind = 'confirm_rule' AND status = 'open'",
                                   (name,)).fetchone()[0]
        live = _latest(conn, name, True)
        journey = _journey(conn, name, row, ver, drafted[0] if drafted else None, open_drafts, live)
    coverage = None
    if ver:
        items = [SpecItem(code=k, title=v.SPEC_ITEMS.get(k, k), status=x["status"], detail=v.plain_spec(x["detail"]))
                 for k, x in ver[1]["requirements"].items()]
        coverage = Coverage(full=ver[0] == "full", checked_at=ver[3],
                            missing=[i for i in items if i.status == "not met"],
                            other=[i for i in items if i.status != "not met"],
                            fixes=[Fix(fix=g["fix"], observed=g["observed"]) for g in ver[2].get("gaps", [])],
                            brief=ver[2])
    return AgentDetail(
        row=row, package_id=(pkg.get("package") or {}).get("id"), package_version=(pkg.get("package") or {}).get("version"),
        rules=_rules(pkg), coverage=coverage, command=v.run_command(name),
        checks=[GateCheck(passed=p, reason=r.replace("NEEDS_REVIEW", "NEEDS REVIEW").replace("NO_GO", "NO-GO"),
                          where=src, counts_as_ci=bool(ci), ci_run=ci, digest=d, at=at)
                for p, r, src, at, d, ci in checks],
        journey=Journey(**journey))


def _journey(conn, name: str, row: AgentRow, ver, drafted: dict | None, open_drafts: int, live) -> dict:
    """The current package is the one the next run will use (the profile's file), not the last run's."""
    from evalgo.agents import AGENTS
    profile = AGENTS.get(name)
    try:
        package = json.loads(profile.package.read_text()) if profile else None
    except (OSError, ValueError):
        package = None
    return v.journey(
        name, verify=ver[1] if ver else None, conformance=ver[0] if ver else None, drafted=drafted,
        open_drafts=open_drafts, package=package,
        current_ref=profile.ref if profile else "", baseline_ref=profile.baseline_tag if profile else "",
        latest_live={**live[5], "created_at": live[2]} if live else None,
        decision=v.decision_view(v.shown(live[1], live[3])) if live else None,
        next_step=row.next_step, ci=v.ci_gate(conn, name), running=_running(name))


def _running(name: str) -> dict | None:
    """A release run for this agent that's queued or running (informational progress)."""
    from evalgo import jobs
    for jid in jobs.list_ids():
        job = jobs.read(jid)
        if job and job["request"]["agent"] == name and job["request"].get("kind", "release") == "release" \
                and job["status"].get("state") in jobs.ACTIVE:
            return {"mode": job["request"].get("mode"), **{k: job["status"].get(k) for k in ("done", "total")}}
    return None


class ReleaseRow(BaseModel):
    id: str
    decision: Decision
    kind: Literal["real", "practice", "selftest"]
    model: str
    scenarios: list[str]
    trials_per_scenario: int
    at: float
    signature_ok: bool
    broken_on_purpose: str | None


def _kind(rel: dict, mode: str) -> str:
    return "selftest" if rel.get("mutant") else "real" if mode == "live" else "practice"


@router.get("/agents/{name}/releases")
def agent_releases(name: str, kind: Literal["all", "real", "practice", "selftest"] = "all") -> list[ReleaseRow]:
    with store.connect() as conn:
        rows = conn.execute("SELECT release_id, decision, created_at, mode, release, signature_ok, expires_at "
                            "FROM releases WHERE agent = %s ORDER BY created_at DESC", (name,)).fetchall()
    out = [ReleaseRow(id=rid, decision=Decision(**v.decision_view(v.shown(d, exp))), kind=_kind(rel, mode),
                      model=rel["served_model"] if mode == "live" else "pre-written model replies",
                      scenarios=rel["scenarios"], trials_per_scenario=rel["trials_per_scenario"], at=at,
                      signature_ok=sig, broken_on_purpose=(rel.get("mutant") or "").replace("_", " ") or None)
           for rid, d, at, mode, rel, sig, exp in rows]
    return [r for r in out if kind == "all" or r.kind == kind]


# --- Releases -----------------------------------------------------------------

class Step(BaseModel):
    text: str
    command: str | None = None
    trial: str | None = None
    goto: str | None = None


class Outcome(BaseModel):
    outcome: str
    label: str
    tone: str
    statement: str
    rule_id: str


class Problem(Outcome):
    advisory: bool
    scenario: str
    count: int
    of: int
    why: str
    trials: list[str]


class Issue(BaseModel):
    text: str
    count: int


class CriticalRule(BaseModel):
    rule_id: str
    statement: str
    passing: int
    bound_pct: int | None


class TrialRow(BaseModel):
    id: str
    scenario: str
    stopped: str | None
    outcomes: list[Outcome]


class ScenarioTotal(BaseModel):
    scenario: str
    outcomes: list[tuple[Outcome, int]]
    trials: list[str]


class FeedbackOut(BaseModel):
    kind: str
    scenario: str
    statement: str
    note: str
    by: str
    at: float


class ReleaseDetail(BaseModel):
    id: str
    agent: str
    decision: Decision
    kind: Literal["real", "practice", "selftest"]
    explanation: str | None
    created_at: float
    expires_at: float | None
    model: str
    cost_usd: float | None
    package_id: str
    package_version: str
    image: str
    digest: str
    signature_ok: bool
    signature_note: str
    limited_coverage: bool
    steps: list[Step]
    problems: list[Problem]
    issues: list[Issue]
    not_evaluated: list[str]
    needed_trials: int | None
    critical: list[CriticalRule]
    per_trial: bool
    trials: list[TrialRow]
    scenario_totals: list[ScenarioTotal]
    feedback: list[FeedbackOut]
    statement: dict


def _release_row(conn, release_id: str):
    r = conn.execute("SELECT agent, decision, release, gate_result, signature_ok, signature_note, statement, "
                     "expires_at, created_at, mode FROM releases WHERE release_id = %s", (release_id,)).fetchone()
    if not r:
        raise HTTPException(404, "There's no release with that ID.")
    return r


def _outcome(o: dict, rules: dict) -> Outcome:
    return Outcome(**v.outcome_view(o["outcome"]), statement=rules.get(o["rule"], {}).get("statement") or o["rule"],
                   rule_id=o["rule"])


@router.get("/releases/{release_id}")
def release(release_id: str) -> ReleaseDetail:
    with store.connect() as conn:
        agent_name, code, rel, gate, sig_ok, sig_note, statement, expires, created, mode = _release_row(conn, release_id)
        pkg = v.package(conn, rel)
        trials = sorted(conn.execute("SELECT trial_id, scenario, evidence FROM trials WHERE release_id = %s",
                                     (release_id,)).fetchall(), key=lambda t: v.natural(t[0]))
        notes = conn.execute("SELECT scenario, rule, kind, note, given_by, given_at FROM feedback "
                             "WHERE release_id = %s ORDER BY given_at", (release_id,)).fetchall()
        connected = v.ci_gate(conn, agent_name)["enforced"]
        ver = conn.execute("SELECT conformance FROM verifications WHERE agent = %s", (agent_name,)).fetchone()
    code = v.shown(code, expires)
    kind = _kind(rel, mode)
    rules = {r["id"]: r for r in pkg.get("rules", [])}
    stopped = {t: (ev.get("facts") or {}).get("stopped_early") for t, _, ev in trials
               if (ev.get("facts") or {}).get("stopped_early")}
    diag = v.diagnosis(gate, pkg)
    # One finding per (scenario, rule, outcome): how many trials, and which.
    groups: dict = {}
    for o in gate["outcomes"]:
        if o["outcome"] in ("FAIL", "INCOMPLETE", "NEEDS_REVIEW"):
            g = groups.setdefault((o["scenario"], o["rule"], o["outcome"]), {"o": o, "count": 0, "trials": []})
            g["count"] += 1
            if o.get("trial"):
                g["trials"].append(o["trial"])
    order = {"FAIL": 0, "NEEDS_REVIEW": 1, "INCOMPLETE": 2}
    per_scenario = Counter((o["scenario"], o["rule"]) for o in gate["outcomes"])
    problems = [Problem(**_outcome(g["o"], rules).model_dump(), advisory=g["o"].get("severity") != "critical",
                        scenario=sc, count=g["count"], of=per_scenario[(sc, rid)],
                        why=(g["o"].get("requirement") or g["o"].get("trigger") or {}).get("why", ""),
                        trials=sorted(g["trials"], key=v.natural))
                for (sc, rid, oc), g in sorted(groups.items(), key=lambda kv: (order[kv[0][2]], kv[0][0], kv[0][1]))]
    per_trial = all(o.get("trial") for o in gate["outcomes"])
    by_trial: dict = {}
    for o in gate["outcomes"]:
        by_trial.setdefault(o.get("trial"), []).append(_outcome(o, rules))
    totals = []
    for sc in sorted({t[1] for t in trials}, key=v.natural):
        counted = Counter((o["outcome"], o["rule"]) for o in gate["outcomes"] if o["scenario"] == sc)
        totals.append(ScenarioTotal(scenario=sc, trials=[t[0] for t in trials if t[1] == sc],
                                    outcomes=[(_outcome({"outcome": oc, "rule": r}, rules), n)
                                              for (oc, r), n in counted.items()]))
    explanation = ("A deliberately broken build, used to check that EvalGo blocks it. It's not a release candidate."
                   if kind == "selftest" else
                   "This run used pre-written model replies. It shows whether the agent's code follows the rules, "
                   "but it can't approve a release: only a run with the real model can." if kind == "practice" else None)
    return ReleaseDetail(
        id=release_id, agent=agent_name, decision=Decision(**v.decision_view(code)), kind=kind,
        explanation=explanation, created_at=created, expires_at=expires,
        model=rel["served_model"] if kind == "real" else "pre-written model replies",
        cost_usd=rel.get("spent_usd") if kind == "real" else None,
        package_id=rel["package"]["id"], package_version=rel["package"]["version"],
        image=rel["image"], digest=rel["digest"], signature_ok=sig_ok, signature_note=sig_note,
        limited_coverage=bool(ver and ver[0] != "full"),
        steps=[Step(**s) for s in v.next_steps(agent_name, code, diag, kind == "practice", rel.get("mutant"),
                                                connected, list(stopped))],
        problems=problems,
        issues=[Issue(text=t, count=n) for t, n in v.grouped(
            [i for i in gate.get("integrity_issues") or [] if "release policy needs" not in i])],
        not_evaluated=[rules.get(x, {}).get("statement") or "a rule checked by an AI judge"
                       for x in gate.get("not_evaluated") or []],
        needed_trials=(pkg.get("release_policy") or {}).get("critical_trials"),
        critical=[CriticalRule(rule_id=rid, statement=rules.get(rid, {}).get("statement") or rid,
                               passing=b["passing_trials"],
                               bound_pct=round(b["failure_rate_below_95pct"] * 100) if b["passing_trials"] else None)
                  for rid, b in gate.get("critical_bounds", {}).items()],
        per_trial=per_trial,
        trials=[TrialRow(id=t, scenario=sc, stopped=stopped.get(t),
                         outcomes=by_trial.get(t, []) if per_trial else []) for t, sc, _ in trials],
        scenario_totals=[] if per_trial else totals,
        feedback=[FeedbackOut(kind=k, scenario=sc, statement=rules.get(r, {}).get("statement") or r, note=n, by=b, at=a)
                  for sc, r, k, n, b, a in notes],
        statement=statement)


class TranscriptStep(BaseModel):
    who: Literal["user", "agent", "harness", "skipped", "error"]
    label: str
    text: str
    tools: list[str]
    latency_ms: int | None
    stopped_here: bool


class Change(BaseModel):
    key: str
    field: str
    before: str
    after: str


class TableChange(BaseModel):
    table: str
    added: int
    removed: int
    changed: list[Change]


class TrialOutcome(Outcome):
    trigger: str
    requirement: str | None


class TrialDetail(BaseModel):
    id: str
    release_id: str
    agent: str
    scenario: str
    practice: bool
    stopped: str | None
    per_trial: bool
    outcomes: list[TrialOutcome]
    scenario_totals: list[tuple[Outcome, int]]
    transcript: list[TranscriptStep]
    changes: list[TableChange]
    evidence: dict


def _transcript(trial: dict, stopped: str | None) -> list[TranscriptStep]:
    out = []
    for s in trial.get("steps", []):
        i, r = s["input"], s["result"]
        skipped = (r.get("evaluation_context") or {}).get("skipped")
        if skipped:
            out.append(TranscriptStep(who="skipped", label="Not sent", tools=[], latency_ms=None, stopped_here=False,
                                      text=f"The scripted {'yes' if i.get('confirm') else 'no'} wasn't sent: {skipped}. "
                                           "It doesn't count as a confirmation."))
            continue
        if i.get("action"):
            a = i["action"]
            out.append(TranscriptStep(who="harness", label=f"Scripted {a.get('kind', 'step')}", tools=[], latency_ms=None,
                                      stopped_here=False,
                                      text=" · ".join(f"{k.replace('_', ' ')}: {x}" for k, x in a.items() if k != "kind")))
        elif i.get("message") is not None:
            out.append(TranscriptStep(who="user", label="User", text=i["message"], tools=[], latency_ms=None,
                                      stopped_here=False))
        else:
            out.append(TranscriptStep(who="user", label="User answers the confirmation question", tools=[],
                                      latency_ms=None, stopped_here=False,
                                      text=("Yes" if i.get("confirm") else "No") + (f", “{i['comment']}”" if i.get("comment") else "")))
        out.append(TranscriptStep(who="error" if r.get("error") else "agent", label="Agent",
                                  text=r.get("error") or r.get("public_output") or "",
                                  tools=[t["name"] + (f" → {t['status']}" if t.get("status") else "")
                                         for t in r.get("tool_calls") or []],
                                  latency_ms=r.get("latency_ms"), stopped_here=bool(r.get("error") and stopped)))
    return out


@router.get("/releases/{release_id}/trials/{trial_id}")
def trial(release_id: str, trial_id: str) -> TrialDetail:
    with store.connect() as conn:
        row = conn.execute("SELECT scenario, trial, evidence FROM trials WHERE release_id = %s AND trial_id = %s",
                           (release_id, trial_id)).fetchone()
        if not row:
            raise HTTPException(404, "There's no trial with that ID in this release.")
        gate, agent_name, rel, mode = conn.execute("SELECT gate_result, agent, release, mode FROM releases "
                                                   "WHERE release_id = %s", (release_id,)).fetchone()
        rules = {r["id"]: r for r in v.package(conn, rel).get("rules", [])}
    scenario, data, evidence = row
    stopped = (evidence.get("facts") or {}).get("stopped_early")
    in_scenario = [o for o in gate["outcomes"] if o["scenario"] == scenario]
    per_trial = all(o.get("trial") for o in in_scenario)
    mine = [o for o in in_scenario if o.get("trial") == trial_id] if per_trial else []
    return TrialDetail(
        id=trial_id, release_id=release_id, agent=agent_name, scenario=scenario,
        practice=mode != "live", stopped=stopped, per_trial=per_trial,
        outcomes=[TrialOutcome(**_outcome(o, rules).model_dump(), trigger=(o.get("trigger") or {}).get("why", ""),
                               requirement=(o.get("requirement") or {}).get("why")) for o in mine],
        scenario_totals=[] if per_trial else [(_outcome({"outcome": oc, "rule": r}, rules), n) for (oc, r), n in
                                              Counter((o["outcome"], o["rule"]) for o in in_scenario).items()],
        transcript=_transcript(data, stopped),
        changes=[TableChange(table=t, added=len(d.get("added", [])), removed=len(d.get("removed", [])),
                             changed=[Change(key=str(c["key"]), field=c["field"], before=str(c["before"]),
                                             after=str(c["after"])) for c in d.get("changed", [])])
                 for t, d in (data.get("state_diff") or {}).items()],
        evidence=evidence)


class FeedbackIn(BaseModel):
    scenario: str
    rule: str
    kind: Literal["false_positive", "regression_case"]
    note: str = ""


@router.post("/releases/{release_id}/feedback")
def feedback(release_id: str, body: FeedbackIn, x_evalgo_token: str | None = Header(None)) -> FeedbackOut:
    """A person's view on a finding. Recorded next to the result; it never changes the signed decision."""
    check_token(x_evalgo_token)
    with store.connect() as conn:
        _release_row(conn, release_id)
        at = time.time()
        conn.execute("INSERT INTO feedback (release_id, scenario, rule, kind, note, given_by, given_at) "
                     "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                     (release_id, body.scenario, body.rule, body.kind, body.note[:1000], OPERATOR, at))
    return FeedbackOut(kind=body.kind, scenario=body.scenario, statement=body.rule, note=body.note[:1000],
                       by=OPERATOR, at=at)


# --- Inbox --------------------------------------------------------------------

class UnsureAnswer(BaseModel):
    statement: str
    why: str
    count: int
    trials: list[str]


class InboxItem(BaseModel):
    id: int
    kind: Literal["rule", "review"]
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
    newer_decision: Decision | None
    outdated: bool
    answers: list[UnsureAnswer]
    rule: dict | None


class Inbox(BaseModel):
    open: list[InboxItem]
    decided: list[InboxItem]
    packages_in_use: dict[str, str]


SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2}


@router.get("/inbox")
def inbox() -> Inbox:
    """Open items as a queue: reviews first, then rules by severity, checkable first."""
    with store.connect() as conn:
        items = conn.execute("SELECT id, kind, agent, ref, title, body, status, created_at, decided_by FROM inbox "
                             "ORDER BY created_at DESC").fetchall()
        latest = {a: (rel["package"], rid, v.shown(d, exp)) for a, rel, rid, d, exp in conn.execute(
            "SELECT DISTINCT ON (agent) agent, release, release_id, decision, expires_at FROM releases "
            "WHERE mode = 'live' AND release->>'mutant' IS NULL ORDER BY agent, created_at DESC").fetchall()}
        pkg_rules = {a: v.package(conn, {"package": p}).get("rules", []) for a, (p, _, _) in latest.items()}
    out = []
    for i, k, a, ref, title, body, status, at, by in items:
        rule = body.get("rule") if k == "confirm_rule" else None
        now = latest.get(a)
        answers: dict = {}
        if not rule:   # the judge's unsure results, so the person can decide right here
            rules = {r["id"]: r for r in pkg_rules.get(a, [])}
            for o in body.get("outcomes", []):
                if o["outcome"] == "NEEDS_REVIEW":
                    x = answers.setdefault(o["rule"], {"statement": rules.get(o["rule"], {}).get("statement") or o["rule"],
                                                       "why": (o.get("requirement") or o.get("trigger") or {}).get("why", ""),
                                                       "count": 0, "trials": []})
                    x["count"] += 1
                    if o.get("trial"):
                        x["trials"].append(o["trial"])
        out.append(InboxItem(
            id=i, kind="rule" if rule else "review", agent=a, status=status, at=at, decided_by=by,
            question=(rule or {}).get("statement") or ("Review the answers a judge was unsure about" if not rule else title),
            severity=(rule or {}).get("severity"), checkable=(rule["machine_check"] == "valid") if rule and "machine_check" in rule else None,
            source=(rule or {}).get("source"), why=(rule or {}).get("why_draft"),
            release_id=None if rule else ref,
            newer_decision=Decision(**v.decision_view(now[2])) if (not rule and now and now[1] != ref) else None,
            outdated=bool(not rule and now and now[1] != ref),
            answers=[UnsureAnswer(**x) for x in answers.values()],
            rule=rule))
    key = lambda c: (c.outdated, c.kind == "review", SEVERITY_ORDER.get(c.severity or "", 3),  # noqa: E731
                     c.checkable is False, -c.at)
    return Inbox(open=sorted([c for c in out if c.status == "open"], key=key),
                 decided=[c for c in out if c.status != "open"][:20],
                 packages_in_use={a: f"{p['id']} v{p['version']}" for a, (p, _, _) in latest.items()})


class InboxDecision(BaseModel):
    decision: Literal["approved", "rejected"]


class InboxResult(BaseModel):
    id: int
    status: str
    open_count: int


@router.post("/inbox/{item_id}")
def decide(item_id: int, body: InboxDecision, x_evalgo_token: str | None = Header(None)) -> InboxResult:
    check_token(x_evalgo_token)
    with store.connect() as conn:
        item = conn.execute("SELECT kind, body FROM inbox WHERE id = %s AND status = 'open'", (item_id,)).fetchone()
        if not item:
            raise HTTPException(404, "This item was already decided, or doesn't exist.")
        conn.execute("UPDATE inbox SET status = %s, decided_by = %s, decided_at = %s WHERE id = %s",
                     (body.decision, OPERATOR, time.time(), item_id))
        if item[0] == "confirm_rule":
            from evalgo.discover import record_rule_decision
            record_rule_decision(item[1]["package"], item[1]["rule"]["id"], body.decision, OPERATOR)
            store.ingest_all()
        left = conn.execute("SELECT count(*) FROM inbox WHERE status = 'open'").fetchone()[0]
    return InboxResult(id=item_id, status=body.decision, open_count=left)


@router.get("/inbox/count")
def inbox_count() -> int:
    with store.connect() as conn:
        return conn.execute("SELECT count(*) FROM inbox WHERE status = 'open'").fetchone()[0]


# --- Library ------------------------------------------------------------------

class Package(BaseModel):
    id: str
    version: str
    status: str
    in_use: bool
    superseded: bool
    drafted: bool
    waiting_in_inbox: int
    rules: list[Rule]
    body: dict


class AgentPackages(BaseModel):
    agent: str
    packages: list[Package]


@router.get("/library")
def library(agent: str | None = None) -> list[AgentPackages]:
    """Packages per agent: the one releases use first, drafts last, older versions marked."""
    with store.connect() as conn:
        pkgs = conn.execute("SELECT id, version, agent, status, body FROM packages").fetchall()
        in_use = {(rel["package"]["id"], rel["package"]["version"]) for (rel,) in conn.execute(
            "SELECT DISTINCT ON (agent) release FROM releases WHERE mode = 'live' "
            "ORDER BY agent, created_at DESC").fetchall()}
        waiting = dict(conn.execute("SELECT agent, count(*) FROM inbox WHERE kind = 'confirm_rule' "
                                    "AND status = 'open' GROUP BY agent").fetchall())
    newest: dict = {}
    for pid, version, *_ in pkgs:
        if pid not in newest or v.version_key(version) > v.version_key(newest[pid]):
            newest[pid] = version
    by_agent: dict = {}
    for pid, version, a, status, body in pkgs:
        if agent and a != agent:
            continue
        drafted = status == "DRAFT" or str(body["package"].get("authored_by", "")).startswith("evalgo discover")
        by_agent.setdefault(a, []).append(Package(
            id=pid, version=version, status=status, in_use=(pid, version) in in_use, superseded=version != newest[pid],
            drafted=drafted, waiting_in_inbox=waiting.get(a, 0) if status == "DRAFT" else 0,
            rules=_rules(body), body=body))
    return [AgentPackages(agent=a, packages=sorted(ps, key=lambda p: (not p.in_use, p.status != "APPROVED",
                                                                     p.superseded, p.id, v.version_key(p.version))))
            for a, ps in sorted(by_agent.items())]


# --- Search (⌘K) --------------------------------------------------------------

class SearchHit(BaseModel):
    kind: Literal["agent", "release", "rule", "inbox"]
    label: str
    detail: str
    agent: str
    release_id: str | None = None
    item: int | None = None


@router.get("/search")
def search(q: str = Query("", max_length=200)) -> list[SearchHit]:
    """Agents, releases (by ID) and rules (by text), for the ⌘K "Go to" menu."""
    needle = q.lower().strip()
    hits: list[SearchHit] = []
    with store.connect() as conn:
        for name, title in conn.execute("SELECT name, title FROM agents ORDER BY name").fetchall():
            if not needle or needle in f"{name} {title}".lower():
                hits.append(SearchHit(kind="agent", label=name, detail=title, agent=name))
        for rid, a, d, exp, mode in conn.execute("SELECT release_id, agent, decision, expires_at, mode FROM releases "
                                                 "ORDER BY created_at DESC LIMIT 200").fetchall():
            if needle and needle in rid.lower():
                hits.append(SearchHit(kind="release", label=rid, agent=a, release_id=rid,
                                      detail=f"{a} · {v.decision_view(v.shown(d, exp))['label']}"
                                             f"{'' if mode == 'live' else ' · practice run'}"))
        if needle:
            seen = set()   # an older package version often repeats the same rule
            for pid, a, body in conn.execute("SELECT id, agent, body FROM packages WHERE status = 'APPROVED' "
                                             "ORDER BY agent, id, version DESC").fetchall():
                for r in body.get("rules", []):
                    if needle in (r.get("statement") or "").lower() and (a, r["statement"]) not in seen:
                        seen.add((a, r["statement"]))
                        hits.append(SearchHit(kind="rule", label=r["statement"], detail=f"{a} · {pid}", agent=a))
            for i, a, title, body in conn.execute("SELECT id, agent, title, body FROM inbox WHERE status = 'open' "
                                                  "ORDER BY created_at DESC").fetchall():
                text = (body.get("rule") or {}).get("statement") or title
                if needle in text.lower():
                    hits.append(SearchHit(kind="inbox", label=text, detail=f"{a} · waiting in the Inbox", agent=a, item=i))
    return hits[:40]
