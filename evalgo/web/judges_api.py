"""Custom judge endpoints (W3): draft one of four kinds, see the inputs it needs, test it on
labelled cases, review disagreements, publish, label its results, revise."""

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from evalgo import auth, judges, library
from evalgo.web.library_api import DRAFT, act
from packages import standards

router = APIRouter(prefix="/api")


def _run(fn, *args):
    try:
        return fn(*args)
    except (library.Refused, judges.Refused) as e:
        raise HTTPException(422, str(e)) from None
    except ValueError as e:
        raise HTTPException(404, str(e)) from None


class JudgeTrustStatus(BaseModel):
    trusted: bool
    why: str
    kind: str
    status: str
    tested: bool = False
    n: int | None = None
    agreement: float | None
    kappa: float | None
    false_block_rate: float | None
    cases: int
    intent: str | None


class JudgeListRow(BaseModel):
    id: str
    title: str
    latest: str | None
    head: str
    status: JudgeTrustStatus
    used_by: list[dict]
    drafts: list[dict]


class JudgeStep(BaseModel):
    step: str
    done: bool
    current: bool
    note: str


class JudgeInputRow(BaseModel):
    input: str
    field: str
    what: str
    available: bool | None
    sample: str | None


class JudgeDetailView(BaseModel):
    id: str
    title: str
    versions: list[dict]
    reports: list[dict]
    annotations: dict
    lifecycle: list[JudgeStep]
    latest: dict
    queue_size: int
    disagreements: list[dict]
    report: dict | None
    inputs: list[JudgeInputRow]
    publishable: bool
    publish_note: str


class JudgeNewIn(BaseModel):
    kind: Literal["llm_rubric", "rule", "code_plugin", "external"]
    id: str = Field(max_length=80)
    title: str = Field(max_length=200)
    intent: Literal["diagnostic", "alert", "release_required"] = "diagnostic"
    judge: dict[str, Any]
    cases: list[dict[str, Any]] = []
    version: str | None = None


class JudgeTestIn(BaseModel):
    max_cost_usd: float = 0.05


class JudgeTestOut(BaseModel):
    report: dict | None
    job: str | None


class JudgeReviewIn(BaseModel):
    case: str
    finding: Literal["judge_wrong", "label_wrong", "ambiguous", "accepted"]
    note: str = Field("", max_length=500)


class JudgeQueueItem(BaseModel):
    record_id: str
    release_id: str
    trial_id: str
    agent: str
    ai_label: str
    votes: list | None
    version: str | None
    user: str
    reply: str
    context: str


class JudgeLabelIn(BaseModel):
    item: JudgeQueueItem
    verdict: Literal["correct", "incorrect", "unclear"]
    human_label: Literal["PASS", "FAIL", "UNCERTAIN"] | None = None
    reason: str = Field(max_length=1000)


class JudgeInboxItemOut(BaseModel):
    inbox_item: int


@router.get("/judges")
def list_judges() -> list[JudgeListRow]:
    out = []
    for c in library.catalog():
        if c["kind"] != "judge":
            continue
        head = c["latest"] or c["versions"][-1]["version"]
        obj = standards.read("judge", c["id"], c["versions"][-1]["version"])
        latest = standards.read("judge", c["id"], head)
        out.append(JudgeListRow(id=c["id"], title=c["title"], latest=c["latest"], head=obj["version"],
                            status=JudgeTrustStatus(**judges.status_summary(latest)), used_by=c["used_by"], drafts=c["drafts"]))
    return out


@router.get("/judges/inputs")
def inputs(agent: str) -> dict:
    return _run(judges.available_inputs, agent)


@router.get("/judges/{oid}")
def judge(oid: str, agent: str | None = None) -> JudgeDetailView:
    d = _run(judges.dashboard, oid)
    ok, note = judges.publishable(d["latest"]) if d["latest"]["status"] == "draft" else (False, d["latest"]["status"])
    rows = judges.input_check(d["latest"]["judge"], agent) if agent else judges.input_check(d["latest"]["judge"], None)
    return JudgeDetailView(**d, inputs=[JudgeInputRow(**r) for r in rows], publishable=ok, publish_note=note)


@router.post("/judges")
def new_judge(body: JudgeNewIn, p=Depends(DRAFT)) -> dict:
    fields = {"title": body.title, "intent": body.intent, "judge": body.judge, "cases": body.cases,
              **({"version": body.version} if body.version else {})}
    return _run(judges.new_judge, body.kind, body.id, fields, p.name)


@router.post("/judges/{oid}/{version}/test")
def test(oid: str, version: str, body: JudgeTestIn, p=Depends(act("check.draft", "run.execute"))) -> JudgeTestOut:
    if not 0 < body.max_cost_usd <= judges.MAX_JOB_USD:
        raise HTTPException(422, f"a test may spend at most ${judges.MAX_JOB_USD}")
    out = _run(judges.request_calibration, oid, version, p.name, body.max_cost_usd)
    return JudgeTestOut(report={k: v for k, v in out["report"].items() if k != "results"} if out["report"] else None,
                   job=out["job"])


@router.post("/judges/{oid}/{version}/disagreements")
def review(oid: str, version: str, body: JudgeReviewIn, p=Depends(auth.require("judge.label"))) -> dict:
    return _run(judges.review_disagreement, oid, version, body.case, body.finding, body.note, p.name)


@router.post("/judges/{oid}/{version}/publish-request")
def publish_request(oid: str, version: str, p=Depends(DRAFT)) -> JudgeInboxItemOut:
    return JudgeInboxItemOut(inbox_item=_run(library.request_publish, "judge", oid, version, p.name))


@router.get("/judges/{oid}/queue")
def queue(oid: str) -> list[JudgeQueueItem]:
    return [JudgeQueueItem(**q) for q in _run(judges.queue, oid)]


@router.post("/judges/{oid}/annotations")
def label(oid: str, body: JudgeLabelIn, p=Depends(auth.require("judge.label"))) -> dict:
    return {"id": _run(judges.add_annotation, oid, body.item.model_dump(), body.verdict, body.human_label, body.reason, p.name)}


@router.get("/judges/{oid}/annotations")
def labels(oid: str) -> list[dict]:
    return judges.annotations(oid)


@router.post("/judges/{oid}/revise")
def revise(oid: str, p=Depends(DRAFT)) -> dict:
    return _run(judges.revise, oid, p.name)


@router.get("/agents/{name}/judges/{jid}/trust")
def trust(name: str, jid: str) -> dict:
    return judges.trust(name, jid)


# --- E2 (PM session, Step 2f): test an agent's own judge from the check that uses it ------------
# The acceptance test (16 Nov, J1/J6): testing an agent's judge meant rebuilding it in the Library by
# hand and typing cases. Here the evaluation owner labels the judge's own past answers (the queue
# reads them from the agent's runs), and one click makes the Library draft with those labels as its
# cases and the exact definition the plan uses. Testing, a second person's publish and adopting it
# into the plan stay the existing Library steps: nothing here makes a judge trusted.

class CheckJudge(BaseModel):
    judge: str
    trusted: bool
    why: str
    to_label: int                    # conversations the judge answered on this agent's runs
    labelled: int
    library_status: str | None      # the Library draft or published version with this id, if any
    library_version: str | None
    adoptable: bool                  # published and passed its test, but the plan still uses its own copy


def _rule_judge(name: str, rule_id: str) -> tuple[dict, dict]:
    try:
        pkg = library.package_of(name)[1]
    except library.Refused as e:
        raise HTTPException(404, str(e)) from None
    rule = next((r for r in pkg.get("rules", []) if r.get("id") == rule_id), None)
    used = standards.judges_used((rule or {}).get("requirement"))
    entry = next((j for j in pkg.get("judges", []) if j.get("id") in used), None) if rule else None
    if not rule or not entry:
        raise HTTPException(404, "This check isn't decided by one of the agent's judges.")
    return rule, entry


def _answers(agent: str, jid: str, limit: int = 20) -> list[dict]:
    """The judge's own past answers on this agent's runs, unsure first, that nobody labelled yet:
    judges.queue, read for one agent (the all-agents scan took 15 s on the demo data)."""
    from evalgo import privacy
    from evalgo.golden import is_holdout
    with judges._db().connect() as conn:
        done = {r for (r,) in conn.execute("SELECT record_id FROM judge_annotations WHERE judge = %s", (jid,))}
        rows = conn.execute(
            "SELECT t.release_id, t.trial_id, t.scenario, t.evidence FROM trials t JOIN releases r USING (release_id) "
            "WHERE r.agent = %s AND t.evidence->'facts'->'judges_run' ? %s ORDER BY r.created_at DESC LIMIT 25",
            (agent, jid)).fetchall()
    items = []
    for rid, tid, sid, ev in rows:
        if is_holdout(agent, sid):
            continue           # a holdout conversation is never shown, and never becomes a judge case
        turns = {r["id"]: r for r in ev["records"] if r["type"] == "TranscriptTurn"}
        f = judges.fields_from_evidence(ev)
        for rec in ev["records"]:
            if rec["type"] != "JudgeLabel" or rec["data"].get("judge") != jid or rec["id"] in done:
                continue
            t = turns.get(rec["data"].get("turn")) or {}
            user = (t.get("data") or {}).get("input", {}).get("message") or f.get("conversation.user_message")
            reply = (t.get("data") or {}).get("output") or f.get("conversation.reply")
            label = rec["data"]["label"]
            ai = "PASS" if label == rec["data"].get("pass_label", "pass") else "FAIL" if label == rec["data"].get("fail_label", "fail") \
                else "ERROR" if label == "ERROR" else "UNCERTAIN"
            if ai == "ERROR":
                continue
            items.append({"record_id": rec["id"], "release_id": rid, "trial_id": tid, "agent": agent, "ai_label": ai,
                          "votes": rec["data"].get("votes"), "version": rec["data"].get("version"),
                          "user": privacy.redact(user or "")[:1000], "reply": privacy.redact(reply or "")[:2000],
                          "context": privacy.redact(f.get("tools.results") or "")[:1500]})
    order = {"UNCERTAIN": 0, "FAIL": 1, "PASS": 2}
    items.sort(key=lambda i: order[i["ai_label"]])
    return items[:limit]


def _labels(jid: str) -> list[dict]:
    return [r for r in judges.annotations(jid) if r["human_label"] in ("PASS", "FAIL", "UNCERTAIN") and not r["used_in"]]


@router.get("/agents/{name}/checks/{rule_id}/judge")
def check_judge(name: str, rule_id: str) -> CheckJudge:
    rule, entry = _rule_judge(name, rule_id)
    ok, why = standards.judge_trust(entry)
    try:       # how many of the agent's conversations the judge answered (a count; the answers load on demand)
        with judges._db().connect() as conn:
            queue = conn.execute("SELECT count(*) FROM trials t JOIN releases r USING (release_id) WHERE r.agent = %s "
                                 "AND t.evidence->'facts'->'judges_run' ? %s", (name, entry["id"])).fetchone()[0]
    except Exception:  # noqa: BLE001 - no runs to label from yet
        queue = 0
    vs = standards.versions("judge", entry["id"])
    head = standards.read("judge", entry["id"], vs[-1]) if vs else None
    tested = bool(head and head["status"] == "published" and judges.report_of(head))
    return CheckJudge(judge=entry["id"], trusted=ok, why=why, to_label=queue, labelled=len(_labels(entry["id"])),
                      library_status=head["status"] if head else None, library_version=head["version"] if head else None,
                      adoptable=bool(tested and not ok and (entry.get("library") or {}).get("version") != head["version"]))


@router.get("/agents/{name}/checks/{rule_id}/judge/answers")
def judge_answers(name: str, rule_id: str) -> list[JudgeQueueItem]:
    _, entry = _rule_judge(name, rule_id)
    return [JudgeQueueItem(**i) for i in _answers(name, entry["id"])]


class TestSetOut(BaseModel):
    judge: str
    version: str
    cases: int


@router.post("/agents/{name}/checks/{rule_id}/judge/test-set")
def judge_test_set(name: str, rule_id: str, p=Depends(DRAFT)) -> TestSetOut:
    """The agent's judge as a Library draft (same id, same definition), with the people's labels as cases."""
    rule, entry = _rule_judge(name, rule_id)
    jid = entry["id"]
    labels = _labels(jid)
    if not labels:
        raise HTTPException(422, "Label some of the judge's answers first.")
    cases = [{"id": f"label-{r['id']}", "inputs": r["inputs"], "expected": r["human_label"], "note": r["reason"],
              "labelled_by": r["by"], "source": f"{r['release_id']}/{r['trial_id']}"} for r in labels]
    vs = standards.versions("judge", jid)
    head = standards.read("judge", jid, vs[-1]) if vs else None
    defn = {k: v for k, v in standards.definition(entry).items() if k not in ("id", "kind")}
    if head and head["status"] in ("draft", "in_review"):
        have = {c["id"] for c in head.get("cases") or []}
        obj = _run(library.save_draft, "judge", jid, {"cases": (head.get("cases") or []) + [c for c in cases if c["id"] not in have]},
                   p.name, head["version"])
    elif head:
        obj = _run(library.save_draft, "judge", jid, {"cases": (head.get("cases") or []) + cases, "judge": head["judge"],
                                                     "changelog": f"adds {len(cases)} labels from {name}'s runs"}, p.name, head["version"])
    else:
        obj = _run(judges.new_judge, entry.get("kind", "llm_rubric"), jid,
                   {"title": rule.get("statement", jid)[:200], "intent": "release_required", "judge": defn, "cases": cases}, p.name)
    with judges._db().connect() as conn:
        conn.execute("UPDATE judge_annotations SET used_in = %s WHERE judge = %s AND used_in IS NULL AND id = ANY(%s)",
                     (obj["version"], jid, [r["id"] for r in labels]))
    return TestSetOut(judge=jid, version=obj["version"], cases=len(obj.get("cases") or []))
