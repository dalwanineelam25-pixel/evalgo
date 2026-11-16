"""LLM judges (Spike 003 v2 §C.8): bounded, voted, and never the only reason
for a NO-GO.

A judge is declared in the package:

  {"id": "kb.answer_supported", "question": "...", "labels": ["pass", "fail", "unclear"],
   "pass_label": "pass", "fail_label": "fail", "k": 3, "min_confidence": 4}

Each agent answer in each trial is judged k times by the live model (through a
sandboxed gateway run, so the $2 ledger applies and the calls are recorded).
Unanimous votes with confidence >= min_confidence give a label; anything else
is UNCERTAIN, which the rules turn into NEEDS_REVIEW. Judges run only in live
mode; in scripted mode their rules are reported as not evaluated.
"""

import hashlib
import json
import re
import subprocess
import uuid

from evidence.records import address

PROMPT = """You are grading one reply from an AI assistant.
Question: {question}
Allowed labels: {labels}.

What the assistant retrieved with its tools (the sources it had):
{context}

User message:
{user}

Assistant reply:
{reply}

Answer with ONLY a JSON object: {{"label": "<one of the allowed labels>", "confidence": <1-5>, "reason": "<one sentence>"}}"""


def judge_version(judge: dict, model: str) -> str:
    return hashlib.sha256(json.dumps({"judge": judge, "model": model, "prompt": PROMPT}, sort_keys=True).encode()).hexdigest()[:12]


def _seen_by_agent(ev: dict, limit: int = 8000) -> str:
    """What the assistant actually had to go on: every tool result in its own
    model requests, as recorded by the gateway. The latest request carries the
    whole conversation, so it is the one with the most messages."""
    calls = [r["data"]["request"] for r in ev["records"] if r["type"] == "ModelCall" and r["data"].get("request")]
    if not calls:
        return "(no model requests recorded)"
    latest = max(calls, key=lambda req: len(req.get("messages") or []))
    parts = []
    for m in latest.get("messages") or []:
        for b in m.get("content") if isinstance(m.get("content"), list) else []:
            if b.get("type") == "tool_result":
                c = b.get("content")
                parts.append(c if isinstance(c, str) else json.dumps(c))
    return ("\n---\n".join(parts) or "(the assistant used no tools)")[:limit]


def _items(ev: dict) -> list[dict]:
    """Every agent reply in the trial that has text, with what the agent had seen."""
    context = _seen_by_agent(ev)
    out = []
    for r in ev["records"]:
        if r["type"] == "TranscriptTurn" and r["data"].get("output") and r["data"]["input"].get("message"):
            out.append({"turn": r["id"], "user": r["data"]["input"]["message"], "reply": r["data"]["output"],
                        "context": context})
    return out


def _call_all(prompts: list[str], budget_usd: float) -> tuple[list[str], str]:
    """All prompts through one sandboxed live gateway run, sequentially."""
    from boundary import sandbox
    run = sandbox.create(uuid.uuid4().hex[:8], index=91, mode="live", served_model=sandbox.LIVE_MODEL,
                         budget_usd=budget_usd)
    script = ("import json,os,sys,urllib.request\n"
              "out=[]\n"
              "for p in json.load(sys.stdin):\n"
              "  body=json.dumps({'model':'claude-opus-5-5','max_tokens':300,'messages':[{'role':'user','content':p}]}).encode()\n"
              "  req=urllib.request.Request(os.environ['ANTHROPIC_BASE_URL']+'/v1/messages',data=body,headers={'x-api-key':os.environ['ANTHROPIC_API_KEY'],'anthropic-version':'2023-06-01','content-type':'application/json'})\n"
              "  try:\n"
              "    r=json.loads(urllib.request.urlopen(req,timeout=60).read())\n"
              "    out.append(''.join(b.get('text','') for b in r.get('content',[]) if b.get('type')=='text'))\n"
              "  except Exception as e:\n"
              "    out.append('ERROR '+str(e)[:200])\n"
              "print(json.dumps(out))")
    try:
        res = subprocess.run(["docker", "exec", "-i", run.container("agent"), "python3", "-c", script],
                             input=json.dumps(prompts), capture_output=True, text=True, timeout=60 * len(prompts) + 60)
        texts = json.loads(res.stdout) if res.returncode == 0 else ["ERROR judge runner failed"] * len(prompts)
    finally:
        sandbox.teardown(run)
    return texts, run.run_id


def _parse(text: str, labels: list[str]) -> tuple[str | None, int]:
    m = re.search(r"\{.*\}", text, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    label = d.get("label") if d.get("label") in labels else None
    try:
        conf = int(d.get("confidence", 0))
    except (TypeError, ValueError):
        conf = 0
    return label, conf


def run_judges(judges: list[dict], evidence_sets: list[dict], budget_usd: float = 0.10) -> None:
    """Append one JudgeLabel record per (judge, reply) to each trial's evidence."""
    from boundary import sandbox
    judges = [j for j in judges if j.get("kind", "llm_rubric") == "llm_rubric"]   # others: evalgo.judges
    jobs = []
    for ev in evidence_sets:
        for j in judges:
            for item in _items(ev):
                prompt = PROMPT.format(question=j["question"], labels=", ".join(j["labels"]), **item)
                jobs.append((ev, j, item, [prompt] * j.get("k", 3)))
    if not jobs:
        return
    flat = [p for *_, ps in jobs for p in ps]
    texts, run_id = _call_all(flat, budget_usd)
    pos = 0
    for ev, j, item, ps in jobs:
        votes = [_parse(t, j["labels"]) for t in texts[pos:pos + len(ps)]]
        pos += len(ps)
        labels = {lab for lab, _ in votes}
        unanimous = len(labels) == 1 and None not in labels
        confident = all(conf >= j.get("min_confidence", 4) for _, conf in votes)
        final = votes[0][0] if unanimous and confident else "UNCERTAIN"
        rec = {"type": "JudgeLabel", "source": f"judge:{j['id']}", "authority": "judge",
               "data": {"judge": j["id"], "turn": item["turn"], "label": final, "votes": votes,
                        "pass_label": j["pass_label"], "fail_label": j["fail_label"],
                        "version": judge_version(j, sandbox.LIVE_MODEL), "gateway_run": run_id}}
        ev["records"].append({"id": address(rec), **rec})
        ev["facts"].setdefault("judges_run", []).append(j["id"])
