"""Release decisions after a run: exceptions and reviews (W4).

Persona: release owner, CISO. Jobs: "decide what a judge was unsure about, by when", "allow a
narrow, time-limited exception", "see what changed since the last approved release", "export
the evidence". Every change needs the per-process token; nothing here computes or signs a
decision: approved decisions go to the harness, which signs an amended result (evalgo.amend).
"""

import time
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

from evalgo import auth, store, waivers
from evalgo.amend import Refused
from evalgo.web.api import check_token

router = APIRouter(prefix="/api")


def actor() -> str:
    """Who is acting: the signed-in account (W6's evalgo.auth), or the one local operator in local
    mode, where an exception can be requested but never approved (the approver must be someone else)."""
    return auth.actor()


def _approval(agent: str) -> tuple[bool, str | None]:
    """Can the person looking approve an exception here? The harness and amend.check still refuse
    the requester; this only decides whether to offer the button."""
    if auth.MODE == "local":
        return False, "Approving needs a second person, and login isn't set up yet."
    if not auth.allowed(auth.current(), "waiver.approve", agent):
        return False, "Needs the release owner or risk role."
    return True, None


class WaivableFinding(BaseModel):
    rule: str
    statement: str
    severity: str
    outcome: str                      # the worst non-passing outcome: FAIL, NEEDS_REVIEW or INCOMPLETE
    scenarios: list[str]
    waivable: bool
    why_not: str | None


class ReleaseException(BaseModel):
    id: int
    kind: Literal["waiver", "review"]
    rule: str
    scenarios: list[str]
    verdict: str | None
    reason: str
    ticket: str | None
    compensating_control: str | None
    expires_at: float | None
    requested_by: str
    requested_at: float
    decided_by: str | None
    decided_at: float | None
    stage: str                        # requested · rejected · sent · signed · refused · ended
    amended_release: str | None
    harness_said: str | None


class ReviewDue(BaseModel):
    needed: bool
    decides: str
    due_at: float | None
    overdue: bool


class ReleaseDecisions(BaseModel):
    release_id: str
    amends: str | None                # this result is an amendment of that release
    latest_amendment: str | None      # a newer signed result for this release, with decisions applied
    real_model: bool
    review: ReviewDue
    findings: list[WaivableFinding]
    items: list[ReleaseException]
    can_approve: bool
    approve_note: str | None
    checks_passed: int = 0            # outcomes that passed, of checks_scored (passed + failed), from the signed result
    checks_scored: int = 0


ORDER = {"FAIL": 0, "NEEDS_REVIEW": 1, "INCOMPLETE": 2}


@router.get("/releases/{release_id}/decisions")
def decisions(release_id: str) -> ReleaseDecisions:
    with store.connect() as conn:
        row = conn.execute("SELECT agent, statement, release, decision, created_at, mode FROM releases "
                           "WHERE release_id = %s", (release_id,)).fetchone()
        if not row:
            raise HTTPException(404, "There's no release with that ID.")
        agent, st, rel, decision, created, mode = row
        original = (rel.get("amends") or {}).get("release_id") or release_id
        latest = conn.execute("SELECT release_id FROM releases WHERE release->'amends'->>'release_id' = %s "
                              "ORDER BY created_at DESC LIMIT 1", (original,)).fetchone()
        o_row = conn.execute("SELECT statement, created_at FROM releases WHERE release_id = %s", (original,)).fetchone()
        items = waivers.rows(conn, original)
    try:
        pkg = waivers._package(agent)
    except Refused:
        pkg = {}
    rules = {r["id"]: r for r in pkg.get("rules", [])}
    o_st, o_created = o_row if o_row else (st, created)
    found: dict[str, dict] = {}
    for o in (o_st.get("predicate") or {}).get("outcomes", []):
        if o["outcome"] in ORDER:
            f = found.setdefault(o["rule"], {"outcome": o["outcome"], "scenarios": set(), "severity": o.get("severity")})
            f["scenarios"].add(o["scenario"])
            if ORDER[o["outcome"]] < ORDER[f["outcome"]]:
                f["outcome"] = o["outcome"]
    signed_outcomes = (st.get("predicate") or {}).get("outcomes", [])
    decides, due = waivers.review_due(pkg, o_created)
    needs_review = any(f["outcome"] == "NEEDS_REVIEW" for f in found.values())
    real = mode == "live"
    def why_not(rid: str) -> str | None:
        if not real:
            return "a practice run can't approve a release"
        if rules.get(rid, {}).get("waivable") is not True:
            return "the approved rules don't allow exceptions for this rule"
        return None
    return ReleaseDecisions(
        release_id=release_id, amends=(rel.get("amends") or {}).get("release_id"),
        latest_amendment=latest[0] if latest and latest[0] != release_id else None, real_model=real,
        review=ReviewDue(needed=needs_review, decides=decides, due_at=due if needs_review else None,
                      overdue=needs_review and time.time() > due),
        findings=[WaivableFinding(rule=rid, statement=rules.get(rid, {}).get("statement") or rid, severity=f["severity"] or "",
                          outcome=f["outcome"], scenarios=sorted(f["scenarios"]), waivable=why_not(rid) is None,
                          why_not=why_not(rid))
                  for rid, f in sorted(found.items(), key=lambda kv: ORDER[kv[1]["outcome"]])],
        items=[ReleaseException(**{k: r[k] for k in ReleaseException.model_fields}) for r in items],
        can_approve=_approval(agent)[0],
        approve_note=_approval(agent)[1],
        checks_passed=sum(1 for o in signed_outcomes if o["outcome"] == "PASS"),
        checks_scored=sum(1 for o in signed_outcomes if o["outcome"] in ("PASS", "FAIL")))


class WaiverRequestIn(BaseModel):
    rule: str
    scenarios: list[str] = Field(min_length=1, max_length=50)
    reason: str = Field(min_length=1, max_length=2000)
    ticket: str = Field(min_length=1, max_length=200)
    compensating_control: str = Field(min_length=1, max_length=2000)
    days: float = Field(gt=0, le=90)


class ReleaseReviewIn(BaseModel):
    rule: str
    scenarios: list[str] = Field(min_length=1, max_length=50)
    verdict: Literal["PASS", "FAIL"]
    reason: str = Field(min_length=1, max_length=2000)


class WaiverDecisionIn(BaseModel):
    action: Literal["approve", "reject"]
    note: str = Field("", max_length=2000)


def _refusal(e: Refused) -> HTTPException:
    return HTTPException(422, str(e))


@router.post("/releases/{release_id}/exceptions", dependencies=[Depends(auth.require("waiver.request"))])
def request_exception(release_id: str, body: WaiverRequestIn, x_evalgo_token: str | None = Header(None)) -> ReleaseException:
    check_token(x_evalgo_token)
    with store.connect() as conn:
        try:
            r = waivers.request_waiver(conn, release_id, body.rule, body.scenarios, body.reason, body.ticket,
                                       body.compensating_control, body.days, actor())
        except Refused as e:
            raise _refusal(e) from e
    return ReleaseException(**{k: r[k] for k in ReleaseException.model_fields})


@router.post("/exceptions/{exc_id}", dependencies=[Depends(auth.require("waiver.approve"))])
def decide_exception(exc_id: int, body: WaiverDecisionIn, x_evalgo_token: str | None = Header(None)) -> ReleaseException:
    check_token(x_evalgo_token)
    with store.connect() as conn:
        waivers.ensure(conn)
        asked = conn.execute("SELECT requested_by FROM exceptions WHERE id = %s", (exc_id,)).fetchone()
        if body.action == "approve":
            auth.require_independent(auth.current(), asked[0] if asked else None, "waiver.approve", conn)
        try:
            r = waivers.decide_waiver(conn, exc_id, body.action == "approve", actor(), body.note)
        except Refused as e:
            raise _refusal(e) from e
    return ReleaseException(**{k: r[k] for k in ReleaseException.model_fields})


@router.post("/releases/{release_id}/review", dependencies=[Depends(auth.require("release.review"))])
def decide_review(release_id: str, body: ReleaseReviewIn, x_evalgo_token: str | None = Header(None)) -> ReleaseException:
    """The release owner decides what a judge was unsure about; the harness signs the result."""
    check_token(x_evalgo_token)
    with store.connect() as conn:
        try:
            r = waivers.decide_review(conn, release_id, body.rule, body.scenarios, body.verdict, body.reason, actor())
        except Refused as e:
            raise _refusal(e) from e
    return ReleaseException(**{k: r[k] for k in ReleaseException.model_fields})


# --- comparison with the approved release (R8–R10) -------------------------------------------

class ReleaseChange(BaseModel):
    code: dict | None
    build: bool | None
    rules: dict | None
    golden_set: dict
    model: dict | None
    harness: bool | None


class ComparisonRow(BaseModel):
    rule: str
    statement: str
    scenario: str
    status: str                       # newly failing · less certain · still failing · not comparable · new · fixed · dropped · unchanged
    now: dict[str, int] | None
    before: dict[str, int] | None


class ReleaseComparison(BaseModel):
    release_id: str
    baseline_id: str | None           # None: the first release, nothing approved to compare with (UX §8.2)
    baseline_at: float | None
    same_kind: bool                   # both real-model, or both practice
    changed: ReleaseChange | None
    rows: list[ComparisonRow]
    counts: dict[str, int]


def _baseline(conn, agent: str, before: float, exclude: set[str]):
    """The approved release to compare with: the newest signed real-model GO before this one."""
    return conn.execute(
        "SELECT release_id, statement, release, created_at FROM releases WHERE agent = %s AND mode = 'live' "
        "AND decision = 'GO' AND signature_ok AND release->>'mutant' IS NULL AND created_at < %s "
        "AND COALESCE(statement->'predicate'->>'suite', 'full') = 'full' "
        "AND NOT (release_id = ANY(%s)) ORDER BY created_at DESC LIMIT 1", (agent, before, list(exclude))).fetchone()


def _statements(agent: str) -> dict:
    try:
        return {r["id"]: r.get("statement") or r["id"] for r in waivers._package(agent).get("rules", [])}
    except Refused:
        return {}


@router.get("/releases/{release_id}/compare")
def compare_release(release_id: str, with_: str | None = Query(None, alias="with")) -> ReleaseComparison:
    """What improved, regressed or became incomparable since the approved release (UX §7.5)."""
    from evalgo import compare
    with store.connect() as conn:
        row = conn.execute("SELECT agent, statement, release, created_at FROM releases WHERE release_id = %s",
                           (release_id,)).fetchone()
        if not row:
            raise HTTPException(404, "There's no release with that ID.")
        agent, st, rel, created = row
        own = {release_id, (rel.get("amends") or {}).get("release_id") or release_id}
        if with_:
            base = conn.execute("SELECT release_id, statement, release, created_at FROM releases "
                                "WHERE release_id = %s AND agent = %s", (with_, agent)).fetchone()
            if not base:
                raise HTTPException(404, "There's no release with that ID for this agent.")
        else:
            base = _baseline(conn, agent, created, own)
    if not base:
        return ReleaseComparison(release_id=release_id, baseline_id=None, baseline_at=None, same_kind=True, changed=None,
                          rows=[], counts={})
    bid, bst, brel, bat = base
    out = compare.compare(st, rel, bst, brel)
    names = _statements(agent)
    return ReleaseComparison(release_id=release_id, baseline_id=bid, baseline_at=bat, same_kind=out["comparable"],
                      changed=ReleaseChange(**out["changed"]),
                      rows=[ComparisonRow(**r, statement=names.get(r["rule"], r["rule"])) for r in out["rows"]],
                      counts=out["counts"])


class AgentChanges(BaseModel):
    agent: str
    baseline_id: str | None
    baseline_at: float | None
    since_baseline: ReleaseChange | None     # what the next run would be judged on, against the approved release
    files: list[str] | None           # files changed since then, when a repository with both versions is readable
    latest_id: str | None
    since_latest: ReleaseChange | None       # …and against the latest run of any kind


@router.get("/agents/{name}/changes")
def changes(name: str) -> AgentChanges:
    """What changed since the last approved release and since the last run (journey step 5)."""
    from evalgo import compare
    from evalgo.agents import refresh
    profile = refresh().get(name)
    if not profile:
        raise HTTPException(404, "EvalGo doesn't know this agent.")
    now = compare.now_identity(profile)
    with store.connect() as conn:
        base = _baseline(conn, name, time.time() + 1, set())
        latest = conn.execute("SELECT release_id, statement, release FROM releases WHERE agent = %s "
                              "AND release->'amends' IS NULL ORDER BY created_at DESC LIMIT 1", (name,)).fetchone()
    def against(row):
        return ReleaseChange(**compare.what_changed(now, compare.identity(row[1], row[2]))) if row else None
    files = None
    if base and (old := base[2].get("source_commit")):
        repo = profile.source_repo if not profile.extra.get("connected") else None
        files = compare.files_changed(repo, old, now["commit"])
    return AgentChanges(agent=name, baseline_id=base[0] if base else None, baseline_at=base[3] if base else None,
                   since_baseline=against(base), files=files,
                   latest_id=latest[0] if latest else None, since_latest=against(latest))


# --- judging stored conversations again (R16) ------------------------------------------------

class RescoreReport(BaseModel):
    id: str
    release_id: str
    created_at: float
    note: str
    rules_then: str
    rules_now: str
    judges_rerun: bool
    compared: int
    changed: list[dict]
    by_change: dict[str, int]
    skipped: list[dict]


@router.get("/agents/{name}/rescores")
def rescores(name: str) -> list[RescoreReport]:
    """Did a change to the checks or judges change what EvalGo would have said? Never a release decision."""
    import json
    import re
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name):
        raise HTTPException(404, "There's no such agent.")
    out = []
    folder = store.REPO / "results" / "rescore" / name
    for f in sorted(folder.glob("*/rescore.json"), reverse=True)[:20] if folder.is_dir() else []:
        try:
            r = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        out.append(RescoreReport(id=r["id"], release_id=r["release_id"], created_at=r["created_at"], note=r["note"],
                           rules_then=f"{r['rules_then']['id']} v{r['rules_then']['version']}",
                           rules_now=f"{r['rules_now']['id']} v{r['rules_now']['version']}",
                           judges_rerun=r["judges_rerun"], compared=r["compared"], changed=r["changed"][:200],
                           by_change=r["by_change"], skipped=r["skipped"]))
    return out


# --- schedules (R5) -------------------------------------------------------------------------

class AgentSchedule(BaseModel):
    trigger: Literal["change", "daily", "weekly", "backfill"]
    enabled: bool
    hour: int
    weekday: int
    mode: Literal["sim", "live"]
    max_cost_usd: float
    last_at: float | None
    last_job: str | None
    set_by: str | None
    set_at: float | None


class AgentScheduleIn(BaseModel):
    enabled: bool
    hour: int = Field(2, ge=0, le=23)
    weekday: int = Field(0, ge=0, le=6)
    mode: Literal["sim", "live"] = "sim"
    max_cost_usd: float = Field(0.01, gt=0, le=0.05)


@router.get("/agents/{name}/schedules")
def schedules(name: str) -> list[AgentSchedule]:
    from evalgo import schedules as sch
    with store.connect() as conn:
        return [AgentSchedule(**s) for s in sch.list_for(conn, name)]


@router.put("/agents/{name}/schedules/{trigger}", dependencies=[Depends(auth.require("run.execute"))])
def set_schedule(name: str, trigger: Literal["change", "daily", "weekly", "backfill"], body: AgentScheduleIn,
                 x_evalgo_token: str | None = Header(None)) -> AgentSchedule:
    """Off until someone turns it on; a scheduled real-model run is capped at $0.05."""
    check_token(x_evalgo_token)
    from evalgo import schedules as sch
    from evalgo.agents import refresh
    if name not in refresh():
        raise HTTPException(404, "EvalGo doesn't know this agent.")
    with store.connect() as conn:
        try:
            return AgentSchedule(**sch.set_schedule(conn, name, trigger, body.enabled, body.hour, body.weekday,
                                                  body.mode, body.max_cost_usd, actor()))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e


# --- release evidence exports (E2; UX §8.5) ---------------------------------------------------

def manifest(conn, release_id: str) -> dict:
    """The machine-readable manifest of one decision: what was approved, with what, and who decided."""
    row = conn.execute("SELECT agent, decision, release, gate_result, statement, signature_ok, signature_note, "
                       "created_at, expires_at FROM releases WHERE release_id = %s", (release_id,)).fetchone()
    if not row:
        raise HTTPException(404, "There's no release with that ID.")
    agent, decision, rel, gate, st, sig_ok, sig_note, created, expires = row
    pred = st.get("predicate") or {}
    original = (rel.get("amends") or {}).get("release_id") or release_id
    ver = conn.execute("SELECT conformance, report FROM verifications WHERE agent = %s", (agent,)).fetchone()
    return {
        "format": "evalgo-release-manifest/v0", "release_id": release_id, "agent": agent,
        "decision": decision, "signed_decision": pred.get("decision"),
        "signature": {"verified": sig_ok, "note": sig_note},
        "issued_at": pred.get("issued_at"), "expires_at": expires, "created_at": created,
        "kind": "practice run" if pred.get("mode") != "live" else
                "quick check" if pred.get("suite") == "fast" else "release evaluation",
        "candidate": {s["name"]: s["digest"] for s in st.get("subject", [])},
        "package": pred.get("package"), "inputs": pred.get("inputs"), "harness_commit": pred.get("harness_commit"),
        "release_policy_thresholds": {"critical_bounds": pred.get("critical_bounds")},
        "integrity_issues": pred.get("integrity_issues"), "regressions": pred.get("regressions", []),
        "instrumentation": {"conformance": ver[0] if ver else None,
                            "checks": (ver[1] or {}).get("checks") if ver else None},
        "trials": {"scenarios": rel.get("scenarios"), "per_scenario": rel.get("trials_per_scenario"),
                   "model": rel.get("served_model"), "spent_usd": rel.get("spent_usd")},
        "findings": [o for o in gate.get("outcomes", []) if o.get("outcome") not in ("PASS", "NOT_TRIGGERED")],
        "human_decisions": pred.get("decisions", []), "amends": pred.get("amends"),
        "requests": [{k: r[k] for k in ("id", "kind", "rule", "scenarios", "verdict", "reason", "ticket",
                                         "compensating_control", "expires_at", "requested_by", "decided_by",
                                         "decided_at", "stage")} for r in waivers.rows(conn, original)],
        "not_certified": "A record of what EvalGo checked. It is not a regulatory certification.",
    }


@router.get("/releases/{release_id}/manifest.json", dependencies=[Depends(auth.require("evidence.export"))])
def release_manifest(release_id: str):
    import json

    from fastapi.responses import Response
    with store.connect() as conn:
        body = manifest(conn, release_id)
    return Response(json.dumps(body, indent=1), media_type="application/json", headers={
        "Content-Disposition": f'attachment; filename="evalgo-{body["agent"]}-{release_id}-manifest.json"'})


def outcomes_csv(conn, release_id: str) -> tuple[str, str]:
    import csv
    import io
    row = conn.execute("SELECT agent, gate_result FROM releases WHERE release_id = %s", (release_id,)).fetchone()
    if not row:
        raise HTTPException(404, "There's no release with that ID.")
    agent, gate = row
    names = _statements(agent)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["release", "scenario", "trial", "rule", "statement", "severity", "outcome", "decided_from", "why"])
    for o in gate.get("outcomes", []):
        why = (o.get("requirement") or o.get("trigger") or {}).get("why", "")
        w.writerow([release_id, o["scenario"], o.get("trial", ""), o["rule"], names.get(o["rule"], ""),
                    o.get("severity", ""), o["outcome"], o.get("decided_from", ""), why])
    return agent, buf.getvalue()


@router.get("/releases/{release_id}/outcomes.csv", dependencies=[Depends(auth.require("evidence.export"))])
def release_csv(release_id: str):
    from fastapi.responses import Response
    with store.connect() as conn:
        agent, text = outcomes_csv(conn, release_id)
    return Response(text, media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="evalgo-{agent}-{release_id}-outcomes.csv"'})


# --- the audit evidence pack (E4; Arch §14.3) ------------------------------------------------

class AuditPackOut(BaseModel):
    pack: str
    created_at: float
    files: int
    signed: bool
    job: str | None
    harness_said: str | None


def _packs_dir(name: str):
    import re
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name):
        raise HTTPException(404, "There's no such agent.")
    return store.REPO / "results" / "audit" / name


@router.get("/agents/{name}/audit-packs")
def audit_packs(name: str) -> list[AuditPackOut]:
    import json

    from evalgo import jobs
    out = []
    folder = _packs_dir(name)
    for m in sorted(folder.glob("ap-*/manifest.json"), reverse=True)[:20] if folder.is_dir() else []:
        data = json.loads(m.read_text())
        job = (m.parent / "job").read_text().strip() if (m.parent / "job").exists() else None
        st = jobs.read_status(jobs.JOBS / job) if job else {}
        out.append(AuditPackOut(pack=data["pack"], created_at=data["created_at"], files=len(data["files"]),
                             signed=(m.parent / "pack.statement.bundle").exists(), job=job, harness_said=st.get("error")))
    return out


@router.post("/agents/{name}/audit-packs", dependencies=[Depends(auth.require("evidence.export"))])
def make_audit_pack(name: str, x_evalgo_token: str | None = Header(None)) -> AuditPackOut:
    """Gather the agent's whole attestation history and ask the harness to sign its file list."""
    check_token(x_evalgo_token)
    from evalgo import audit_pack, jobs
    from evalgo.web.jobs_api import registry
    _packs_dir(name)
    with store.connect() as conn:
        if not conn.execute("SELECT 1 FROM agents WHERE name = %s", (name,)).fetchone():
            raise HTTPException(404, "There's no such agent.")
        pack, folder = audit_pack.build(conn, name)
    req = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "attest_pack", "agent": name, "pack": pack,
           "requested_by": actor(), "requested_at": time.time()}
    jobs.check(req, registry())
    jobs.enqueue(req)
    (folder / "job").write_text(req["id"])
    return next(p for p in audit_packs(name) if p.pack == pack)


@router.get("/agents/{name}/audit-packs/{pack}.zip", dependencies=[Depends(auth.require("evidence.export"))])
def download_audit_pack(name: str, pack: str):
    from fastapi.responses import Response

    from evalgo import audit_pack
    if not audit_pack.PACK_RE.fullmatch(pack) or not (_packs_dir(name) / pack / "manifest.json").exists():
        raise HTTPException(404, "There's no such audit pack.")
    return Response(audit_pack.download(name, pack), media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="evalgo-audit-{name}-{pack}.zip"'})


# --- the deploy gate (G7; local stand-in) ---------------------------------------------------

class DeployCheck(BaseModel):
    image: str
    passed: bool
    reason: str
    release_id: str | None
    stand_in: bool = True             # a local registry and deploy step, not your real deploy system


class DeployRecord(BaseModel):
    at: float
    image: str
    allowed: bool
    reason: str
    release_id: str | None


class DeployGate(BaseModel):
    agent: str
    promoted: list[dict]              # images promoted from a GO: registry digest, release, expiry
    deploys: list[DeployRecord]
    stand_in: bool = True


class DeployIn(BaseModel):
    image: str = Field(min_length=1, max_length=300)


@router.get("/deploy/check")
def deploy_check(image: str) -> DeployCheck:
    """May this exact image (name@sha256:…) be deployed? Read-only; the same check as `evalgo deploy-check`."""
    from evalgo import deploy_gate
    ok, why, pred = deploy_gate.check(image, store.trust_root(), releases=store.RELEASES,
                                      deploys=store.REPO / "results" / "deploys")
    return DeployCheck(image=image, passed=ok, reason=why, release_id=(pred or {}).get("release_id"))


@router.get("/agents/{name}/deploy-gate")
def deploy_gate_view(name: str) -> DeployGate:
    import json
    _packs_dir(name)                                    # checks the name
    folder = store.REPO / "results" / "deploys" / name
    promoted, records = [], []
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            st = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        p = st.get("predicate") or {}
        promoted.append({"image": f"{st['subject'][0]['name']}@sha256:{st['subject'][0]['digest']['sha256']}",
                         "release_id": p.get("release_id"), "expires_at": p.get("expires_at"),
                         "signed": f.with_suffix(".bundle").exists()})
    log = folder / "deploys.jsonl"
    for line in log.read_text().splitlines()[-50:] if log.exists() else []:
        try:
            records.append(DeployRecord(**json.loads(line)))
        except (ValueError, TypeError):
            continue
    return DeployGate(agent=name, promoted=promoted, deploys=list(reversed(records)))


def _queue(kind: str, agent: str, **fields) -> str:
    from evalgo import jobs
    from evalgo.web.jobs_api import registry
    req = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": kind, "agent": agent, "requested_by": actor(),
           "requested_at": time.time(), **fields}
    try:
        jobs.check(req, registry())
    except jobs.Refused as e:
        raise HTTPException(422, str(e)) from e
    jobs.enqueue(req)
    return req["id"]


@router.post("/releases/{release_id}/promote", dependencies=[Depends(auth.require("ci.connect"))])
def promote(release_id: str, x_evalgo_token: str | None = Header(None)) -> dict:
    """Push this GO's exact image to the local registry with a signed deploy attestation (the harness checks the GO again)."""
    check_token(x_evalgo_token)
    with store.connect() as conn:
        row = conn.execute("SELECT agent FROM releases WHERE release_id = %s", (release_id,)).fetchone()
    if not row:
        raise HTTPException(404, "There's no release with that ID.")
    return {"job": _queue("promote", row[0], release_id=release_id)}


@router.post("/agents/{name}/deploy", dependencies=[Depends(auth.require("ci.connect"))])
def deploy(name: str, body: DeployIn, x_evalgo_token: str | None = Header(None)) -> dict:
    """The local deploy step: only an image promoted from a valid GO, by digest."""
    check_token(x_evalgo_token)
    return {"job": _queue("deploy", name, image=body.image)}
