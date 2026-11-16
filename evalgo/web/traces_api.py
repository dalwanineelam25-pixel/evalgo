"""The Traces tab: every test conversation EvalGo ran for an agent, newest first (Langfuse's
traces table; Phoenix's spans list). Persona: engineer. Job: "find the conversation that
went wrong and open its trace." A row opens the trace drawer, which reads the trial endpoint.
Read-only; outcomes come from the signed result, the trace from the agent's own report.
"""

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from evalgo import store
from evalgo.web import views as v
from evalgo.web.api import Decision, Outcome, _kind, _outcome

router = APIRouter(prefix="/api")

WORST = {o: i for i, o in enumerate(v.WORST_FIRST)}

# A signed run's trials never change, so each one is summarized once per process.
_SUMMARY: dict[tuple[str, str], tuple] = {}


def _summarize(scenario: str, trial: dict, evidence: dict) -> tuple:
    t = v.trace(evidence, trial.get("model_calls"))
    slim = {"spans": t["spans"], "events": t["events"], "total_ms": t["total_ms"], "instrumented": t["instrumented"],
            "model_calls": [{"cost_usd": c.get("cost_usd")} for c in t["model_calls"]]}
    steps_ms = float(sum((s.get("result") or {}).get("latency_ms") or 0 for s in trial.get("steps", [])))
    return scenario, slim, (evidence.get("facts") or {}).get("stopped_early"), steps_ms


class TraceRow(BaseModel):
    release_id: str
    trial_id: str
    scenario: str
    kind: Literal["real", "practice", "selftest"]
    decision: Decision          # the run's decision, for context
    at: float
    outcome: Outcome | None     # this conversation's worst rule outcome (None: outcomes are per scenario)
    failed: int
    stopped: str | None
    spans: int
    model_calls: int
    events: int
    duration_ms: float
    cost_usd: float | None
    instrumented: bool


class TraceList(BaseModel):
    rows: list[TraceRow]
    total: int
    releases: int


@router.get("/agents/{name}/traces")
def traces(name: str, kind: Literal["all", "real", "practice", "selftest"] = "all",
           show: Literal["all", "failed", "stopped"] = "all", q: str = Query("", max_length=100),
           limit: int = Query(50, ge=1, le=500)) -> TraceList:
    with store.connect() as conn:
        if not conn.execute("SELECT 1 FROM agents WHERE name = %s", (name,)).fetchone():
            raise HTTPException(404, f"There's no agent called “{name}”.")
        rels = conn.execute("SELECT release_id, decision, expires_at, created_at, mode, release, gate_result FROM releases "
                            "WHERE agent = %s ORDER BY created_at DESC LIMIT 30", (name,)).fetchall()
        rels = [r for r in rels if kind == "all" or _kind(r[5], r[4]) == kind]
        filtered = show != "all" or bool(q)
        total = None if filtered else conn.execute("SELECT count(*) FROM trials WHERE release_id = ANY(%s)",
                                                   ([r[0] for r in rels],)).fetchone()[0]
        rows: list[TraceRow] = []
        for rid, d, exp, at, mode, rel, gate in rels:
            if not filtered and len(rows) >= limit:
                break        # newest first: a full page needs no older runs read
            k = _kind(rel, mode)
            rules = {r["id"]: r for r in v.package(conn, rel).get("rules", [])}
            by_trial: dict = {}
            for o in gate["outcomes"]:
                if o.get("trial"):
                    by_trial.setdefault(o["trial"], []).append(o)
            ids = [r[0] for r in conn.execute("SELECT trial_id FROM trials WHERE release_id = %s", (rid,)).fetchall()]
            missing = [tid for tid in ids if (rid, tid) not in _SUMMARY]
            if missing:
                for tid, scenario, trial, evidence in conn.execute(
                        "SELECT trial_id, scenario, trial, evidence FROM trials WHERE release_id = %s AND trial_id = ANY(%s)",
                        (rid, missing)).fetchall():
                    _SUMMARY[(rid, tid)] = _summarize(scenario, trial, evidence)
            for tid in ids:
                scenario, t, stopped, steps_ms = _SUMMARY[(rid, tid)]
                mine = by_trial.get(tid, [])
                worst = min(mine, key=lambda o: WORST.get(o["outcome"], 99), default=None)
                costs = [c["cost_usd"] for c in t["model_calls"] if c.get("cost_usd") is not None]
                rows.append(TraceRow(
                    release_id=rid, trial_id=tid, scenario=scenario, kind=k,
                    decision=Decision(**v.decision_view(v.shown(d, exp))), at=at,
                    outcome=_outcome(worst, rules) if worst else None,
                    failed=sum(o["outcome"] == "FAIL" for o in mine), stopped=stopped,
                    spans=len(t["spans"]), model_calls=len(t["model_calls"]), events=len(t["events"]),
                    duration_ms=t["total_ms"] or steps_ms,
                    # Practice runs use pre-written replies: no real model, so no real cost.
                    cost_usd=round(sum(costs), 6) if costs and k == "real" else None, instrumented=t["instrumented"]))
    rows.sort(key=lambda r: (-r.at, v.natural(r.trial_id)))
    if show == "failed":
        rows = [r for r in rows if r.failed or (r.outcome and r.outcome.outcome in ("FAIL", "NEEDS_REVIEW", "INCOMPLETE"))]
    elif show == "stopped":
        rows = [r for r in rows if r.stopped]
    if q:
        needle = q.lower()
        rows = [r for r in rows if needle in f"{r.trial_id} {r.scenario} {r.release_id}".lower()]
    return TraceList(rows=rows[:limit], total=len(rows) if total is None else total, releases=len(rels))
