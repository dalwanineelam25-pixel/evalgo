"""The Live view: simulated traffic (owner decision O23; UX §9.1).

Persona: release owner, head of engineering, CISO. Job: "how is this agent behaving when people
use it?" Sessions are read from results/live/ (written by the harness, evalgo/live.py). This is
observation only: nothing here is signed or is a release decision, and every screen says the
traffic is simulated.
"""

import json
import re
from collections import Counter

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from evalgo import store
from evalgo.web import views as v
from evalgo.web.api import Outcome, Trace, TranscriptStep, _outcome, _transcript

router = APIRouter(prefix="/api")
LIVE = store.REPO / "results" / "live"
SAFE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


class LiveSession(BaseModel):
    id: str
    started_at: float
    finished_at: float | None
    planned: int
    conversations: int
    failed: int
    incomplete: int
    spent_usd: float
    avg_latency_ms: float | None
    stopped: str | None
    package: str | None


class LiveRule(BaseModel):
    rule: str
    statement: str
    severity: str | None
    passed: int
    failed: int
    incomplete: int
    not_triggered: int


class LiveConversationRow(BaseModel):
    session: str
    id: str
    scenario: str
    failed: list[str]
    incomplete: list[str]
    cost_usd: float
    latency_ms: int
    at: float


class LiveView(BaseModel):
    agent: str
    simulated: bool
    sessions: list[LiveSession]
    conversations: int
    failed: int
    spent_usd: float
    avg_latency_ms: float | None
    rules: list[LiveRule]
    recent: list[LiveConversationRow]


def _sessions(agent: str) -> list[dict]:
    folder = LIVE / agent
    out = []
    for f in sorted(folder.glob("*/session.json"), reverse=True) if folder.is_dir() else []:
        try:
            out.append(json.loads(f.read_text()))
        except (OSError, ValueError):
            continue
    return out


def _rules(agent: str) -> dict:
    from evalgo.web.api import _current_package
    return {r["id"]: r for r in (_current_package(agent) or {}).get("rules", [])}


@router.get("/agents/{name}/live")
def live(name: str) -> LiveView:
    if not SAFE.fullmatch(name):
        raise HTTPException(404, "There's no such agent.")
    sessions, rules = _sessions(name), _rules(name)
    rows = [c | {"session": s["session"]} for s in sessions for c in s.get("conversations", [])]
    counts: dict[str, Counter] = {}
    for s in sessions:
        for rid, c in (s.get("by_rule") or {}).items():
            counts.setdefault(rid, Counter()).update(c)
    lat = [c["latency_ms"] for c in rows if c.get("latency_ms")]
    return LiveView(
        agent=name, simulated=True,
        sessions=[LiveSession(
            id=s["session"], started_at=s["started_at"], finished_at=s.get("finished_at"), planned=s.get("planned", 0),
            conversations=len(s.get("conversations", [])), failed=sum(1 for c in s.get("conversations", []) if c["failed"]),
            incomplete=sum(1 for c in s.get("conversations", []) if c["incomplete"] and not c["failed"]),
            spent_usd=s.get("spent_usd", 0.0), stopped=s.get("stopped"),
            avg_latency_ms=(sum(c["latency_ms"] for c in s["conversations"]) / len(s["conversations"])) if s.get("conversations") else None,
            package=f"{s['package']['id']} v{s['package']['version']}" if s.get("package") else None) for s in sessions],
        conversations=len(rows), failed=sum(1 for c in rows if c["failed"]),
        spent_usd=round(sum(s.get("spent_usd", 0.0) for s in sessions), 6),
        avg_latency_ms=sum(lat) / len(lat) if lat else None,
        rules=[LiveRule(rule=rid, statement=v.no_phases((rules.get(rid) or {}).get("statement") or rid),
                        severity=(rules.get(rid) or {}).get("severity"), passed=c.get("PASS", 0), failed=c.get("FAIL", 0),
                        incomplete=c.get("INCOMPLETE", 0), not_triggered=c.get("NOT_TRIGGERED", 0))
               for rid, c in sorted(counts.items())],
        recent=[LiveConversationRow(session=c["session"], id=c["id"], scenario=c["scenario"], failed=c["failed"],
                                    incomplete=c["incomplete"], cost_usd=c["cost_usd"], latency_ms=c["latency_ms"], at=c["at"])
                for c in sorted(rows, key=lambda c: -c["at"])[:30]])


class LiveConversation(BaseModel):
    agent: str
    session: str
    id: str
    scenario: str
    simulated: bool
    outcomes: list[Outcome]
    transcript: list[TranscriptStep]
    trace: Trace


@router.get("/live/{agent}/{session}/{conversation}")
def live_conversation(agent: str, session: str, conversation: str) -> LiveConversation:
    if not all(SAFE.fullmatch(x) for x in (agent, session, conversation)):
        raise HTTPException(404, "There's no such conversation.")
    folder = LIVE / agent / session / "conversations" / conversation
    try:
        trial = json.loads((folder / "trial.json").read_text())
        evidence = json.loads((folder / "evidence.json").read_text())
        outcomes = json.loads((folder / "outcomes.json").read_text())
    except (OSError, ValueError):
        raise HTTPException(404, "There's no such conversation.") from None
    rules = _rules(agent)
    stopped = (evidence.get("facts") or {}).get("stopped_early")
    return LiveConversation(agent=agent, session=session, id=conversation, scenario=trial.get("scenario", ""), simulated=True,
                            outcomes=[_outcome(o, rules) for o in outcomes if o["outcome"] != "NOT_TRIGGERED"],
                            transcript=_transcript(trial, stopped), trace=Trace(**v.trace(evidence, trial.get("model_calls"))))
