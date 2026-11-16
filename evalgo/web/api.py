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


def visible(agent: str) -> bool:
    """Lists only show agents the person's team may see (W6 tenancy). Fails closed: if the
    check itself fails, the agent isn't listed. Direct addresses are refused by auth's own check."""
    try:
        from evalgo import auth
        return bool(auth.can_see_agent(auth.current(), agent))
    except Exception:  # noqa: BLE001
        return False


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
    checked_by: Literal["code", "llm_judge", "code_and_judge"]
    reads: list[str]


class Judge(BaseModel):
    id: str
    question: str
    votes: int
    min_confidence: int | None
    calibration: str


# What each check reads, in words (UX §6.2: one consistent check card).
_READS = {
    "state_became": "the agent's records", "row_added": "the agent's records", "added_rows_all": "the agent's records",
    "field_changed_to": "the agent's records", "diff_only_in": "the agent's records", "rows_at_least": "the agent's records",
    "field_was": "the agent's records", "latest_diagnostic_passed": "the agent's records",
    "transcript_confirmed": "the conversation", "user_confirmed_in_words": "the conversation",
    "event_seen": "events the agent reports", "judge_says": "an LLM judge",
}


def _preds(expr) -> list[str]:
    if isinstance(expr, dict):
        return ([expr["pred"]] if "pred" in expr else []) + [p for v in expr.values() for p in _preds(v)]
    if isinstance(expr, list):
        return [p for v in expr for p in _preds(v)]
    return []


def _rules(pkg: dict) -> list[Rule]:
    out = []
    for r in pkg.get("rules", []):
        preds = _preds(r.get("trigger")) + _preds(r.get("requirement"))
        judged, coded = "judge_says" in preds, any(p != "judge_says" for p in _preds(r.get("requirement")))
        out.append(Rule(id=r["id"], statement=v.no_phases(r.get("statement") or r["id"]), severity=r["severity"],
                        advisory=r["severity"] != "critical", status=r.get("truth_status"),
                        checked_by="code_and_judge" if judged and coded else "llm_judge" if judged else "code",
                        reads=sorted({_READS[p] for p in preds if p in _READS})))
    return out


def _judges(pkg: dict) -> list[Judge]:
    return [Judge(id=j["id"], question=j.get("question", ""), votes=j.get("k", 1), min_confidence=j.get("min_confidence"),
                  calibration=v.no_phases(j.get("calibration") or "not calibrated")) for j in pkg.get("judges", [])]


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
    # For the other views (O22): where it is on the journey, rules, coverage, evidence.
    stage_next: int | None = None
    stage_name: str | None = None
    stages_done: int = 0
    open_rules: int = 0
    rules_must: int = 0
    rules_reported: int = 0
    coverage_met: int | None = None
    coverage_total: int | None = None
    signed: bool | None = None
    expires_at: float | None = None
    # Whether EvalGo can run it in the sandbox: a black-box endpoint or imported traces can't be
    # (W2, C3). Nothing offers a run or a check for an agent EvalGo can't run (rule 13).
    runnable: bool = True
    connection: str = "repository"
    # How many checks passed in the latest real-model run (R15: a high pass rate can still be a
    # NO-GO when one blocking rule broke). Counted from the signed outcomes; it decides nothing.
    checks_passed: int | None = None
    checks_run: int | None = None
    # Required org standards not in its plan (W3): the gate doesn't check them yet. None: couldn't tell.
    required_missing: int | None = None
    # Decision 012: the gate's own reason to refuse this GO (it doesn't cover a required standard). The
    # signed decision stays GO; nothing may present it as cleared while this is set.
    gate_refuses: str | None = None
    # Decision 011: a newer run of the same code that isn't a GO, which is why the gate refuses this GO.
    superseded_by: str | None = None


class AgentCounts(BaseModel):
    total: int
    cleared: int
    blocked: int
    not_cleared: int
    connected: int


class Stat(BaseModel):
    label: str
    value: str


Lens = Literal["everyone", "developer", "domain", "release", "platform", "auditor"]
Column = Literal["name", "decision", "next", "ci", "stage", "coverage", "rules", "open_rules", "evidence"]


class AgentList(BaseModel):
    agents: list[AgentRow]
    counts: AgentCounts
    lens: Lens
    columns: list[Column]
    summary: list[Stat]


# A quick check (suite "fast", one conversation each) never approves, so it's never the headline (W4).
FULL_RUN = "coalesce(statement->'predicate'->>'suite', '') <> 'fast'"


def _latest(conn, name: str, live: bool):
    """Only a full real-model run can approve a release (owner decision O18); mutants and quick checks never count."""
    return conn.execute("SELECT release_id, decision, created_at, expires_at, gate_result, release FROM releases "
                        f"WHERE agent = %s AND release->>'mutant' IS NULL AND mode {'=' if live else '<>'} 'live' "
                        f"AND {FULL_RUN} ORDER BY created_at DESC, release_id DESC LIMIT 1", (name,)).fetchone()   # IDs sort by time


def _golden_ids(name: str) -> set[str] | None:
    """The agent's golden set as conversation ids, or None when EvalGo doesn't run this agent."""
    from evalgo.agents import AGENTS
    profile = AGENTS.get(name)
    return set(profile.scenarios) if profile else None


def _outdated(name: str, release: dict | None) -> bool:
    """A connected agent's result was for another commit than the one EvalGo now has (after a Re-check
    read a newer one). Lab agents are pinned to their tag, so they're never outdated this way."""
    from evalgo.agents import AGENTS
    profile = AGENTS.get(name)
    was = (release or {}).get("source_commit")
    return bool(profile and profile.extra.get("connected") and was and was != profile.ref)


def _connection(name: str) -> tuple[bool, str]:
    """(EvalGo can run it, what kind of connection it is). Unknown counts as not runnable."""
    from evalgo.agents import AGENTS
    profile = AGENTS.get(name)
    if profile:
        return True, "repository"
    try:
        from evalgo import blackbox
        conn = blackbox.connection(name)
        return False, str((conn or {}).get("kind") or "unknown")
    except Exception:  # noqa: BLE001
        return False, "unknown"


BLACK_BOX_NEXT = "Connect its code"


def _agent_row(conn, name: str, title: str) -> AgentRow:
    latest, practice = _latest(conn, name, True), _latest(conn, name, False)
    runnable, kind = _connection(name)
    gate = v.ci_gate(conn, name)
    ver = conn.execute("SELECT conformance, report FROM verifications WHERE agent = %s", (name,)).fetchone()
    code = v.shown(latest[1], latest[3], _outdated(name, latest[5])) if latest else None
    diag = v.diagnosis(latest[4], v.package(conn, latest[5]), _golden_ids(name)) if latest else None
    next_step = v.next_action(code, gate["enforced"], diag) if runnable or code else BLACK_BOX_NEXT
    refuses = newer = None
    if code == "GO" and runnable:
        if (refuses := _gate_refuses(name)):
            next_step = "Adopt the required standards, then re-run"
        elif (found := _superseded(conn, name, latest[0])):
            newer, refuses = found
            next_step = "Fix the agent, then re-run"
    drafted = store.drafted_package(conn, name)
    open_rules = conn.execute("SELECT count(*) FROM inbox WHERE agent = %s AND kind = 'confirm_rule' AND status = 'open'",
                              (name,)).fetchone()[0]
    j = _journey(conn, name, next_step, ver, drafted, open_rules, latest)
    current = _current_package(name) or {}
    must = sum(1 for r in current.get("rules", []) if r.get("severity") == "critical")
    req = (ver[1] or {}).get("requirements", {}) if ver else {}
    nxt = next((st for st in j["stages"] if st["n"] == j["next"]), None)
    signed_row = conn.execute("SELECT signature_ok FROM releases WHERE release_id = %s", (latest[0],)).fetchone() if latest else None
    return AgentRow(
        name=name, title=title, limited_coverage=bool(ver and ver[0] != "full"),
        decision=Decision(**v.decision_view(code)),
        release_id=latest[0] if latest else None, evaluated_at=latest[2] if latest else None,
        practice=PracticeRun(release_id=practice[0], decision=Decision(**v.decision_view(v.shown(practice[1], practice[3]))),
                             at=practice[2]) if practice else None,
        next_step=next_step,
        reason=refuses or (v.main_reason(diag) if diag and code not in ("GO", None) else None),
        ci=CiGate(**gate), needs_attention=code != "GO" or bool(refuses) or not gate["enforced"], command=v.run_command(name),
        next_trial=_first_stopped(conn, latest[0]) if latest and diag and diag["stopped"] else None,
        stage_next=j["next"], stage_name=nxt["name"] if nxt else None, stages_done=j["done"], open_rules=open_rules,
        rules_must=must, rules_reported=len(current.get("rules", [])) - must,
        coverage_met=sum(1 for x in req.values() if x["status"].startswith("met")) if ver else None,
        coverage_total=len(req) if ver else None,
        signed=signed_row[0] if signed_row else None, expires_at=latest[3] if latest else None,
        runnable=runnable, connection=kind,
        checks_passed=sum(o["outcome"] == "PASS" for o in latest[4]["outcomes"]) if latest else None,
        checks_run=sum(o["outcome"] not in ("NOT_TRIGGERED",) for o in latest[4]["outcomes"]) if latest else None,
        required_missing=_required_missing(name) if runnable else 0, gate_refuses=refuses, superseded_by=newer)


def _gate_refuses(agent: str) -> str | None:
    """The gate's reason to refuse this agent's GO (decision 012). Fails closed: if it can't be checked, it refuses."""
    try:
        from evalgo.agents import standards_problem
        return standards_problem(agent)
    except Exception:  # noqa: BLE001
        return "EvalGo couldn't check the required standards, so this GO can't be trusted."


def _superseded(conn, agent: str, release_id: str) -> tuple[str | None, str] | None:
    """Decision 011: (the newer run, the gate's reason) if a newer full real-model run of the same code,
    rules and golden set came out anything but GO, so this GO no longer counts; None if it still decides.
    The same ordering the gate uses (evalgo.newest). Fails closed: if it can't be told, it refuses."""
    from evalgo import newest
    try:
        st = conn.execute("SELECT statement FROM releases WHERE release_id = %s", (release_id,)).fetchone()[0]
        code = {k: next((s["digest"][k] for s in st["subject"] if s["digest"].get(k)), None) for k in ("gitTree", "sha256")}
        rows = conn.execute(
            "SELECT release_id FROM releases WHERE agent = %s AND (statement->'subject' @> %s::jsonb "
            "OR statement->'subject' @> %s::jsonb)",
            (agent, *(json.dumps([{"digest": {k: val}}]) for k, val in code.items()))).fetchall()
        inputs = st["predicate"].get("inputs") or {}
        s = newest.standing([store.RELEASES / agent / r for (r,) in rows], tree=code["gitTree"], digest=code["sha256"],
                            rules=inputs.get("package_sha256"), scenarios=inputs.get("scenarios"))
    except newest.Unclear as e:
        return None, f"Nothing passes until this is sorted out: {e}."
    except Exception:  # noqa: BLE001
        return None, "EvalGo couldn't check for newer runs of this code, so this GO can't be trusted."
    if s is None or s.decides.name == release_id or s.decision == "GO":
        return None
    return s.decides.name, newest.superseded(s, "")


def _required_missing(agent: str) -> int | None:
    try:
        from evalgo.library import required_not_adopted
        return len(required_not_adopted(agent))
    except Exception:  # noqa: BLE001
        return None


def _current_package(name: str) -> dict | None:
    """The package the next run uses: the profile's file as it is now."""
    from evalgo.agents import AGENTS
    profile = AGENTS.get(name)
    try:
        return json.loads(profile.package.read_text()) if profile else None
    except (OSError, ValueError):
        return None


def _first_stopped(conn, release_id: str) -> str | None:
    """The first trial that stopped early: the concrete place to start when a run is INCOMPLETE."""
    rows = conn.execute("SELECT trial_id FROM trials WHERE release_id = %s "
                        "AND evidence->'facts'->>'stopped_early' IS NOT NULL", (release_id,)).fetchall()
    return min((r[0] for r in rows), key=v.natural, default=None)


LENSES: dict[str, list[str]] = {
    "everyone": ["name", "decision", "next", "ci"], "release": ["name", "decision", "next", "ci"],
    "developer": ["name", "stage", "coverage", "next"], "domain": ["name", "rules", "open_rules", "decision"],
    "platform": ["name", "decision", "ci", "coverage"], "auditor": ["name", "decision", "evidence", "coverage"],
}


def _lens(lens: str, rows: list[AgentRow]) -> tuple[list[AgentRow], list[Stat]]:
    """Each persona's view of the same agents (O22): what's on top and the numbers that matter to them."""
    n = len(rows)
    if lens == "developer":
        rows = sorted(rows, key=lambda r: (r.stage_next or 99, r.name))
        return rows, [Stat(label="Still setting up", value=str(sum(1 for r in rows if (r.stage_next or 99) <= 5))),
                      Stat(label="Limited coverage", value=str(sum(1 for r in rows if r.limited_coverage))),
                      Stat(label="Ready for CI", value=str(sum(1 for r in rows if r.stage_next == 6)))]
    if lens == "domain":
        rows = sorted(rows, key=lambda r: (-r.open_rules, r.name))
        return rows, [Stat(label="Drafted rules to review", value=str(sum(r.open_rules for r in rows))),
                      Stat(label="Must-pass rules in use", value=str(sum(r.rules_must for r in rows))),
                      Stat(label="Agents with approved rules", value=f"{sum(1 for r in rows if r.rules_must)} / {n}")]
    if lens == "platform":
        rows = sorted(rows, key=lambda r: (r.ci.enforced, r.name))
        return rows, [Stat(label="Gate enforced", value=f"{sum(1 for r in rows if r.ci.enforced)} / {n}"),
                      Stat(label="Cleared to release", value=f"{sum(1 for r in rows if r.decision.code == 'GO')} / {n}"),
                      Stat(label="Limited coverage", value=str(sum(1 for r in rows if r.limited_coverage)))]
    if lens == "auditor":
        soon = time.time() + 3 * 86400
        rows = sorted(rows, key=lambda r: (r.expires_at or 0, r.name))
        return rows, [Stat(label="Signed real-model results", value=f"{sum(1 for r in rows if r.signed)} / {n}"),
                      Stat(label="Expiring within 3 days", value=str(sum(1 for r in rows if r.expires_at and r.expires_at < soon))),
                      Stat(label="Signature problems", value=str(sum(1 for r in rows if r.signed is False)))]
    return rows, []


@router.get("/agents")
def agents(view: Literal["all", "attention"] = "all", q: str = "",
           sort: Literal["name", "decision", "evaluated"] = "name", lens: Lens = "everyone") -> AgentList:
    """Every agent with its real-model decision, next step and CI gate; filtered and sorted here."""
    from evalgo.web.jobs_api import ingest_finished
    ingest_finished()          # results of runs started from the app appear without `evalgo ingest`
    with store.connect() as conn:
        rows = [_agent_row(conn, n, t) for n, t in conn.execute("SELECT name, title FROM agents").fetchall() if visible(n)]
    counts = AgentCounts(total=len(rows), cleared=sum(r.decision.code == "GO" for r in rows),
                         blocked=sum(r.decision.code == "NO_GO" for r in rows),
                         not_cleared=sum(r.decision.code not in ("GO", "NO_GO") for r in rows),
                         connected=sum(r.ci.connected for r in rows))
    if view == "attention":
        rows = [r for r in rows if r.needs_attention]
    if q:
        rows = [r for r in rows if q.lower() in f"{r.name} {r.title}".lower()]
    order = {"NO_GO": 0, "NEEDS_REVIEW": 1, "INCOMPLETE": 2, "EXPIRED": 3, "OUTDATED": 3, None: 4, "GO": 5}
    key = {"name": lambda r: r.name, "decision": lambda r: (order.get(r.decision.code, 4), r.name),
           "evaluated": lambda r: -(r.evaluated_at or 0)}[sort]
    rows, summary = _lens(lens, sorted(rows, key=key))
    if lens in ("everyone", "release"):
        summary = [Stat(label="Cleared to release", value=str(counts.cleared)),
                   Stat(label="Blocked (NO-GO)", value=str(counts.blocked)),
                   Stat(label="Not cleared yet", value=str(counts.not_cleared)),
                   Stat(label="CI gate enforced", value=f"{sum(1 for r in rows if r.ci.enforced)} / {counts.total}")]
    return AgentList(agents=rows, counts=counts, lens=lens, columns=LENSES[lens], summary=summary)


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
    prompt: str   # for the developer's own coding assistant (UX §5.3)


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
    tab: Literal["overview", "evaluation", "runs", "traces", "gate", "live", "improve"] | None = None
    goto: Literal["inbox"] | None = None
    run: bool = False
    command: str | None = None
    start: Literal["verify", "discover"] | None = None   # a harness job the button starts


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


class BriefTool(BaseModel):
    name: str
    side_effect: str | None
    changes_records: bool | None


class Brief(BaseModel):
    """What EvalGo understood from the agent's code and documents (UX §5.2). Drafted by AI."""
    purpose: str | None
    tools: list[BriefTool]
    missing_signals: list[str]
    questions: list[str]   # still unanswered
    sources: list[str]
    drafted_by: str
    cost_usd: float | None
    rules_drafted: int
    scenarios_drafted: int


def _brief(drafted: dict | None, agent: str) -> Brief | None:
    if not drafted:
        return None
    from evalgo.brief import unanswered
    meta, prof = drafted.get("package", {}), drafted.get("agent_profile") or {}
    tools = [BriefTool(name=str(t.get("name")), side_effect=t.get("side_effect"), changes_records=t.get("changes_records"))
             for t in prof.get("tools") or [] if isinstance(t, dict)]
    return Brief(purpose=prof.get("purpose"), tools=tools, missing_signals=[str(x) for x in drafted.get("missing_signals") or []],
                 questions=unanswered(agent, [str(x) for x in drafted.get("review_questions") or []]), sources=[str(x) for x in meta.get("sources") or []],
                 drafted_by=str(meta.get("authored_by") or "evalgo discover"),
                 cost_usd=(meta.get("discovery") or {}).get("cost_usd"),
                 rules_drafted=len(drafted.get("rules") or []) + len(drafted.get("rejected_rules") or []),
                 scenarios_drafted=len(drafted.get("scenarios") or []))


class GoldenScenario(BaseModel):
    """One test conversation of the golden set (UX §6.4)."""
    id: str
    goal: str | None
    turns: list[str]
    expected: str | None
    scripted: bool        # has pre-written model replies (practice runs possible)
    editable: bool        # approved in the app (a connected agent's); fixtures are read-only


def _holdout(name: str, sid: str) -> bool:
    """Holdout conversations stay hidden from anyone tuning the agent (D4; W3's evalgo.golden).
    Fails closed: if EvalGo can't tell, it's treated as holdout."""
    try:
        from evalgo.golden import is_holdout
        return bool(is_holdout(name, sid))
    except Exception:  # noqa: BLE001
        return True


def _golden(name: str, conn=None) -> list[GoldenScenario]:
    from evalgo.agents import AGENTS
    profile = AGENTS.get(name)
    out = []
    for sid, path in (profile.scenarios.items() if profile else []):
        if _holdout(name, sid):
            continue
        try:
            sc = json.loads(path.read_text())
        except (OSError, ValueError):
            # A fixture only the harness machine can read: show the user turns its latest run played.
            row = conn.execute("SELECT t.trial FROM trials t JOIN releases r USING (release_id) WHERE r.agent = %s "
                               "AND t.scenario = %s ORDER BY r.created_at DESC LIMIT 1", (name, sid)).fetchone() if conn else None
            if not row:
                continue
            sc = {"turns": [{"user": st["input"]["message"]} for st in row[0].get("steps", [])
                            if (st.get("input") or {}).get("message")], "model_script": True}
        out.append(GoldenScenario(id=sid, goal=sc.get("goal") or sc.get("description"),
                                  turns=[t["user"] for t in sc.get("turns", []) if "user" in t],
                                  expected=sc.get("expected"), scripted=bool(sc.get("model_script")),
                                  editable=bool(profile.extra.get("connected"))))
    return out


class AgentDetail(BaseModel):
    row: AgentRow
    package_id: str | None
    package_version: str | None
    rules: list[Rule]
    coverage: Coverage | None
    checks: list[GateCheck]
    command: str
    journey: Journey
    judges: list[Judge]
    brief: Brief | None
    golden: list[GoldenScenario]


@router.get("/agents/{name}")
def agent(name: str) -> AgentDetail:
    from evalgo.web.jobs_api import ingest_finished
    ingest_finished()          # a run that just finished shows on its agent's page at once, not "Not evaluated"
    with store.connect() as conn:
        found = conn.execute("SELECT title FROM agents WHERE name = %s", (name,)).fetchone()
        if not found:
            raise HTTPException(404, f"There's no agent called “{name}”.")
        row = _agent_row(conn, name, found[0])
        latest = _latest(conn, name, True) or _latest(conn, name, False)
        # The rules the next run uses (the package file now); a past release's are on its own page.
        pkg = _current_package(name) or (v.package(conn, latest[5]) if latest else {})
        ver = conn.execute("SELECT conformance, report, brief, updated_at FROM verifications WHERE agent = %s",
                           (name,)).fetchone()
        checks = conn.execute("SELECT passed, reason, source, checked_at, digest, ci_run FROM checks "
                              "WHERE agent = %s ORDER BY checked_at DESC LIMIT 10", (name,)).fetchall()
        drafted = store.drafted_package(conn, name)
        open_drafts = conn.execute("SELECT count(*) FROM inbox WHERE agent = %s AND kind = 'confirm_rule' AND status = 'open'",
                                   (name,)).fetchone()[0]
        live = _latest(conn, name, True)
        journey = _journey(conn, name, row.next_step, ver, drafted, open_drafts, live)
        golden = _golden(name, conn)
    coverage = None
    if ver:
        items = [SpecItem(code=k, title=v.SPEC_ITEMS.get(k, k), status=x["status"], detail=v.plain_spec(x["detail"]))
                 for k, x in ver[1]["requirements"].items()]
        coverage = Coverage(full=ver[0] == "full", checked_at=ver[3],
                            missing=[i for i in items if i.status == "not met"],
                            other=[i for i in items if i.status != "not met"],
                            fixes=[Fix(fix=g["fix"], observed=g["observed"]) for g in ver[2].get("gaps", [])],
                            brief=ver[2], prompt=v.integration_prompt(name, ver[2]))
    return AgentDetail(
        row=row, package_id=(pkg.get("package") or {}).get("id"), package_version=(pkg.get("package") or {}).get("version"),
        rules=_rules(pkg), coverage=coverage, command=v.run_command(name),
        checks=[GateCheck(passed=p, reason=r.replace("NEEDS_REVIEW", "NEEDS REVIEW").replace("NO_GO", "NO-GO"),
                          where=src, counts_as_ci=bool(ci), ci_run=ci, digest=d, at=at)
                for p, r, src, at, d, ci in checks],
        journey=Journey(**journey), judges=_judges(_current_package(name) or pkg),
        brief=_brief(drafted, name), golden=golden)


def _journey(conn, name: str, next_step: str, ver, drafted: dict | None, open_drafts: int, live) -> dict:
    """The current package is the one the next run will use (the profile's file), not the last run's."""
    from evalgo.agents import AGENTS
    profile = AGENTS.get(name)
    package = _current_package(name)
    j = v.journey(
        name, verify=ver[1] if ver else None, conformance=ver[0] if ver else None, drafted=drafted,
        open_drafts=open_drafts, package=package,
        current_ref=profile.ref if profile else "", baseline_ref=profile.baseline_tag if profile else "",
        latest_live={**live[5], "created_at": live[2]} if live else None,
        decision=v.decision_view(v.shown(live[1], live[3])) if live else None,
        next_step=next_step, ci=v.ci_gate(conn, name), running=_running(name))
    if profile is None:
        for st in j["stages"]:
            if st["action"] and (st["action"].get("run") or st["action"].get("start")):
                st["action"] = None
    return j


def _running(name: str) -> dict | None:
    """A release run for this agent that's queued or running (informational progress)."""
    from evalgo import jobs
    from evalgo.web.recent_jobs import recent
    for job in recent():
        if job["request"].get("agent") == name and job["request"].get("kind", "release") == "release" \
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
    # From the signed statement: a quick check never approves; an amended result carries people's decisions.
    suite: Literal["full", "fast"] = "full"
    amends: str | None = None
    exceptions: int = 0          # waivers applied in an amended result
    reviewed: bool = False       # a person decided what a judge was unsure about


def _kind(rel: dict, mode: str) -> str:
    return "selftest" if rel.get("mutant") else "real" if mode == "live" else "practice"


@router.get("/agents/{name}/releases")
def agent_releases(name: str, kind: Literal["all", "real", "practice", "selftest"] = "all") -> list[ReleaseRow]:
    with store.connect() as conn:
        rows = conn.execute("SELECT release_id, decision, created_at, mode, release, signature_ok, expires_at, "
                            "statement->'predicate', gate_result->'decisions' "
                            "FROM releases WHERE agent = %s ORDER BY created_at DESC", (name,)).fetchall()
    out = []
    for rid, d, at, mode, rel, sig, exp, pred, decided in rows:
        pred, decided = pred or {}, decided or []
        amends = pred.get("amends")
        out.append(ReleaseRow(
            id=rid, decision=Decision(**v.decision_view(v.shown(d, exp))), kind=_kind(rel, mode),
            model=rel["served_model"] if mode == "live" else "pre-written model replies",
            scenarios=rel["scenarios"], trials_per_scenario=rel["trials_per_scenario"], at=at,
            signature_ok=sig, broken_on_purpose=(rel.get("mutant") or "").replace("_", " ") or None,
            suite="fast" if pred.get("suite") == "fast" else "full",
            amends=(amends.get("release_id") if isinstance(amends, dict) else amends) or None,
            exceptions=sum(1 for x in decided if isinstance(x, dict) and x.get("kind") in ("waiver", "exception")),
            reviewed=any(isinstance(x, dict) and x.get("kind") == "review" for x in decided)))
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
    # Decision 011: a newer run of the same code that isn't a GO, so this GO no longer counts at the gate.
    superseded_by: str | None = None
    gate_refuses: str | None = None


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
        newer = _superseded(conn, agent_name, release_id) if code == "GO" and mode == "live" else None
    code = v.shown(code, expires)
    kind = _kind(rel, mode)
    rules = {r["id"]: r for r in pkg.get("rules", [])}
    stopped = {t: (ev.get("facts") or {}).get("stopped_early") for t, _, ev in trials
               if (ev.get("facts") or {}).get("stopped_early")}
    diag = v.diagnosis(gate, pkg, _golden_ids(agent_name))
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
        superseded_by=newer[0] if newer else None, gate_refuses=newer[1] if newer else None,
        id=release_id, agent=agent_name, decision=Decision(**v.decision_view(code)), kind=kind,
        explanation=explanation, created_at=created, expires_at=expires,
        model=rel["served_model"] if kind == "real" else "pre-written model replies",
        cost_usd=rel.get("spent_usd") if kind == "real" else None,
        package_id=rel["package"]["id"], package_version=rel["package"]["version"],
        image=rel["image"], digest=rel["digest"], signature_ok=sig_ok, signature_note=sig_note,
        limited_coverage=bool(ver and ver[0] != "full"),
        # A replaced GO's next step is the newer run, linked from its reason; "connect the gate" would mislead.
        steps=[] if newer else [Step(**s) for s in v.next_steps(agent_name, code, diag, kind == "practice", rel.get("mutant"),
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


class TraceSpan(BaseModel):
    id: str
    name: str
    label: str
    kind: Literal["tool", "model", "http", "other"]
    depth: int
    start_ms: float
    duration_ms: float
    status: str
    error: str | None
    outcome: str | None
    events: list[str]


class TraceEvent(BaseModel):
    name: str
    at_ms: float | None
    span: str | None
    declared: bool | None
    attributes: dict[str, str | int | float | bool | None]


class TraceModelCall(BaseModel):
    n: int
    id: str
    model: str | None          # what EvalGo's gateway served
    asked_for: str | None      # what the agent asked for
    outcome: str | None
    latency_ms: float | None
    cost_usd: float | None
    fault: str | None
    text: str
    tools: list[str]


class Trace(BaseModel):
    """The agent's own spans and events (agent-reported) and the gateway's model calls."""
    spans: list[TraceSpan]
    events: list[TraceEvent]
    model_calls: list[TraceModelCall]
    note: str
    instrumented: bool
    total_ms: float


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
    trace: Trace
    evidence: dict
    hidden: bool = False      # a holdout conversation this person may not see (D4): outcomes only


def _may_see_holdout(agent: str, scenario: str) -> bool:
    """Holdout content is for people with holdout.read (W3, D4). Fails closed: if EvalGo can't
    tell, the content stays hidden; the outcome and the decision always show."""
    if not _holdout(agent, scenario):
        return True
    try:
        from evalgo import auth
        return bool(auth.allowed(auth.current(), "holdout.read", agent))
    except Exception:  # noqa: BLE001
        return False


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
    if not _may_see_holdout(agent_name, scenario):
        data, evidence = {"steps": []}, {"records": [], "facts": {}}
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
        trace=Trace(**v.trace(evidence, data.get("model_calls"))), evidence=evidence,
        hidden=not _may_see_holdout(agent_name, scenario))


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
    kind: Literal["rule", "review", "scenario"]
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
    scenario: dict | None


class Inbox(BaseModel):
    open: list[InboxItem]
    decided: list[InboxItem]
    packages_in_use: dict[str, str]


SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2}


@router.get("/inbox")
def inbox() -> Inbox:
    """Open items as a queue: reviews first, then rules by severity, checkable first."""
    from evalgo.discover import uncheckable
    from evalgo.web.jobs_api import ingest_finished
    ingest_finished()          # what a just-finished discovery drafted shows up here at once
    with store.connect() as conn:
        items = conn.execute("SELECT id, kind, agent, ref, title, body, status, created_at, decided_by FROM inbox "
                             "ORDER BY created_at DESC").fetchall()
        latest = {a: (rel["package"], rid, v.shown(d, exp)) for a, rel, rid, d, exp in conn.execute(
            "SELECT DISTINCT ON (agent) agent, release, release_id, decision, expires_at FROM releases "
            "WHERE mode = 'live' AND release->>'mutant' IS NULL ORDER BY agent, created_at DESC").fetchall()}
        pkg_rules = {a: v.package(conn, {"package": p}).get("rules", []) for a, (p, _, _) in latest.items()}
    out = []
    for i, k, a, ref, title, body, status, at, by in items:
        if k == "confirm_scenario":
            sc = body.get("scenario") or {}
            out.append(InboxItem(
                id=i, kind="scenario", agent=a, status=status, at=at, decided_by=by,
                question=f"Add this test conversation to the golden set: {sc.get('goal') or sc.get('id')}",
                severity=None, checkable=None, source="drafted by EvalGo from the agent's code and documents",
                why=sc.get("expected"), release_id=None, newer_decision=None, outdated=False, answers=[], rule=None,
                scenario={"goal": sc.get("goal"), "user_turns": [str(t) for t in sc.get("user_turns") or []],
                          "expected": sc.get("expected")}))
            continue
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
            severity=(rule or {}).get("severity"), checkable=(uncheckable(rule) is None) if rule and "machine_check" in rule else None,
            source=(rule or {}).get("source"), why=(rule or {}).get("why_draft"),
            release_id=None if rule else ref,
            newer_decision=Decision(**v.decision_view(now[2])) if (not rule and now and now[1] != ref) else None,
            outdated=bool(not rule and now and now[1] != ref),
            answers=[UnsureAnswer(**x) for x in answers.values()],
            rule=rule, scenario=None))
    key = lambda c: (c.outdated, c.kind == "review", SEVERITY_ORDER.get(c.severity or "", 3),  # noqa: E731
                     c.checkable is False, -c.at)
    return Inbox(open=sorted([c for c in out if c.status == "open"], key=key),
                 decided=[c for c in out if c.status != "open"][:20],
                 packages_in_use={a: f"{p['id']} v{p['version']}" for a, (p, _, _) in latest.items()})


class ScenarioEdit(BaseModel):
    turns: list[str]
    goal: str | None = None
    expected: str | None = None


@router.put("/agents/{name}/scenarios/{scenario_id}")
def edit_scenario(name: str, scenario_id: str, body: ScenarioEdit, x_evalgo_token: str | None = Header(None)) -> GoldenScenario:
    """Correct a test conversation of a connected agent's golden set. A change makes earlier GOs
    stale (the signed result pins each scenario's digest), so the next run is a real re-check."""
    check_token(x_evalgo_token)
    from evalgo.agents import AGENTS
    profile = AGENTS.get(name)
    path = profile.scenarios.get(scenario_id) if profile else None
    if not path or not profile.extra.get("connected") or _holdout(name, scenario_id):
        raise HTTPException(404, "Only test conversations approved in the app can be edited here.")
    turns = [t.strip() for t in body.turns if t.strip()]
    if not 1 <= len(turns) <= 20 or any(len(t) > 2000 for t in turns):
        raise HTTPException(422, "a test conversation needs 1 to 20 user messages of up to 2,000 characters")
    sc = json.loads(path.read_text())
    sc.update(turns=[{"user": t} for t in turns], edited_by=OPERATOR, edited_at=time.time())
    if body.goal is not None:
        sc["goal"] = body.goal[:300]
    if body.expected is not None:
        sc["expected"] = body.expected[:300]
    path.write_text(json.dumps(sc, indent=1))
    return next(g for g in _golden(name) if g.id == scenario_id)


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
        if item[0] == "confirm_rule" and body.decision == "approved":
            from evalgo.discover import uncheckable
            if why := uncheckable(item[1]["rule"]):        # fail closed: it stays open, to be rejected
                raise HTTPException(409, f"This rule can't be checked as written ({why}). Reject it, or add it in "
                                         "your own words with Add check.")
        conn.execute("UPDATE inbox SET status = %s, decided_by = %s, decided_at = %s WHERE id = %s",
                     (body.decision, OPERATOR, time.time(), item_id))
        if item[0] == "confirm_rule":
            from evalgo.discover import record_rule_decision
            record_rule_decision(item[1]["package"], item[1]["rule"]["id"], body.decision, OPERATOR)
            store.ingest_all()
        elif item[0] == "confirm_scenario":
            from evalgo.discover import record_scenario_decision
            record_scenario_decision(item[1]["agent"], item[1]["scenario"], body.decision, OPERATOR)
        left = conn.execute("SELECT count(*) FROM inbox WHERE status = 'open'").fetchone()[0]
    return InboxResult(id=item_id, status=body.decision, open_count=left)


@router.get("/inbox/count")
def inbox_count() -> int:
    from evalgo.web.jobs_api import ingest_finished
    ingest_finished()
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
    kind: Literal["agent", "release", "rule", "inbox", "scenario", "judge", "trace", "pr", "standard"]
    label: str
    detail: str
    agent: str
    release_id: str | None = None
    item: int | None = None
    trial_id: str | None = None
    pr: int | None = None
    link: str | None = None      # a Library address, for standards and shared judges


@router.get("/search")
def search(q: str = Query("", max_length=200)) -> list[SearchHit]:
    """Agents, releases, rules, golden conversations, judges, traces and gate PRs, for ⌘K (UX §3.4)."""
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
            # Traces by trial ID ("S1-3") or release/trial; gate pull requests by number ("#12").
            for rid, tid, a in conn.execute("SELECT t.release_id, t.trial_id, r.agent FROM trials t JOIN releases r "
                                            "USING (release_id) ORDER BY r.created_at DESC LIMIT 2000").fetchall():
                if needle in f"{rid}/{tid}".lower() and len(needle) >= 2:
                    hits.append(SearchHit(kind="trace", label=f"{tid}", detail=f"{a} · {rid}", agent=a,
                                          release_id=rid, trial_id=tid))
            for a, repo, pr, conclusion in conn.execute("SELECT DISTINCT ON (agent, pr) agent, repo, pr, conclusion "
                                                        "FROM gate_posts ORDER BY agent, pr, posted_at DESC").fetchall():
                if needle.lstrip("#") and needle.lstrip("#") in f"{pr} {repo}".lower():
                    hits.append(SearchHit(kind="pr", label=f"#{pr}", detail=f"{a} · {repo} · {conclusion}", agent=a, pr=pr))
    if needle:
        from evalgo.agents import AGENTS
        for a, profile in sorted(AGENTS.items()):
            for g in _golden(a):
                if needle in f"{g.id} {g.goal or ''}".lower():
                    hits.append(SearchHit(kind="scenario", label=g.goal or g.id, detail=f"{a} · {g.id}", agent=a))
            for j in _judges(_current_package(a) or {}):
                if needle in f"{j.id} {j.question}".lower():
                    hits.append(SearchHit(kind="judge", label=j.question or j.id, detail=f"{a} · {j.id}", agent=a))
        try:   # the Library's standards and shared judges (W3); search still works without them
            from evalgo.library import search as library_search
            for h in library_search(needle)[:20]:
                if h.get("kind") in ("standard", "judge"):
                    hits.append(SearchHit(kind=h["kind"], label=str(h["label"]), detail=str(h.get("detail") or ""),
                                          agent=str(h.get("agent") or ""), link=h.get("link")))
        except Exception:  # noqa: BLE001
            pass
    return [h for h in hits if not h.agent or visible(h.agent)][:60]
