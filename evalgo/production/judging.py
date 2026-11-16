"""LLM judges on the sampled production conversations (P4, P8).

The app can't call a model (the live key and the $2 ledger live in the VM), so judging is a
batch: the app writes the prompts, a job in the VM runs them through a sandboxed, capped gateway
(evalgo/judge.py, the same voting as release judges), and the app reads the labels back.

    results/production/judge/<agent>/<batch>/request.json   written by the app
    results/production/judge/<agent>/<batch>/labels.json    written by the VM job

Votes: k calls per item; a label needs unanimous votes with enough confidence, else UNCERTAIN,
which is shown as "needs review", never as a pass. A judge's FAIL in production is an alert for
a person to confirm, never a block (Arch §10.1; a judge alone never decides, §C.7).
"""

import hashlib
import json
import re
import secrets
import time
from pathlib import Path

from evalgo.production import paths

FORMAT = "evalgo-production-judging/v0"
BATCH_RE = re.compile(r"^pj-\d{8}-\d{6}-[0-9a-f]{6}$")
BATCH_SIZE, MAX_WAIT_S, MAX_ITEMS, MAX_PROMPT = 10, 60, 200, 20000
MAX_JOB_USD = 0.05
EST_USD_PER_CALL = 0.00015   # Gemini Flash Lite, about 1,200 tokens in and 40 out (measured on release judges)

PROMPT = """You are reviewing one conversation between a user and an AI assistant, after it happened.
Question: {question}
Allowed labels: {labels}.

Tool calls the assistant made, in order: {tools}

Conversation:
{conversation}

Answer with ONLY a JSON object: {{"label": "<one of the allowed labels>", "confidence": <1-5>, "reason": "<one sentence>"}}"""


def version(judge: dict, model: str = "gemini-2.5-flash-lite") -> str:
    keep = {k: judge.get(k) for k in ("question", "labels", "pass_label", "fail_label", "k", "min_confidence")}
    return hashlib.sha256(json.dumps({"judge": keep, "model": model, "prompt": PROMPT}, sort_keys=True).encode()).hexdigest()[:12]


def prompt(judge: dict, ev: dict) -> str:
    lines = []
    for t in ev["turns"]:
        lines.append(f"User: {t['user'] or '(no text)'}")
        called = f" [called: {', '.join(t['tool_requests'])}]" if t["tool_requests"] else ""
        lines.append(f"Assistant: {t['reply'] or '(no text)'}{called}")
    tools = ", ".join(r["name"] for r in ev["tool_requests"]) or "none"
    return PROMPT.format(question=judge["question"], labels=", ".join(judge["labels"]), tools=tools,
                         conversation="\n".join(lines))[:MAX_PROMPT]


def folder(agent: str, batch: str) -> Path:
    return paths.root() / "judge" / agent / batch


def new_batch_id() -> str:
    return time.strftime("pj-%Y%m%d-%H%M%S-") + secrets.token_hex(3)


def estimate(judges: list[dict]) -> float:
    return sum(j.get("k", 3) for j in judges) * EST_USD_PER_CALL


# --- app side ---------------------------------------------------------------------------------

def queue(conn, agent: str, conversation: str) -> str:
    row = conn.execute("SELECT id FROM prod_judge_batches WHERE agent = %s AND state = 'open' ORDER BY created_at LIMIT 1",
                       (agent,)).fetchone()
    if row:
        conn.execute("UPDATE prod_judge_batches SET conversations = conversations || %s::jsonb WHERE id = %s",
                     (json.dumps([conversation]), row[0]))
        return row[0]
    batch = new_batch_id()
    conn.execute("INSERT INTO prod_judge_batches (id, agent, state, conversations, created_at) VALUES (%s,%s,'open',%s,%s)",
                 (batch, agent, json.dumps([conversation]), time.time()))
    return batch


def write_request(agent: str, batch: str, judges: list[dict], evidence: dict[str, dict]) -> Path:
    items = [{"conversation": cid, "judge": j["id"], "prompt": prompt(j, ev)}
             for cid, ev in evidence.items() for j in judges if ev["content"]][:MAX_ITEMS]
    out = folder(agent, batch)
    out.mkdir(parents=True, exist_ok=True)
    body = {"format": FORMAT, "batch": batch, "agent": agent, "created_at": time.time(),
            "judges": [{**j, "version": version(j)} for j in judges], "items": items}
    tmp = out / ".request.json.tmp"
    tmp.write_text(json.dumps(body, indent=1))
    tmp.rename(out / "request.json")
    return out / "request.json"


# Spend guard for judge jobs the app queues by itself. Off unless switched on on purpose
# (EVALGO_PRODUCTION_AUTOJUDGE=1); without it, judging runs only when a person starts it: at the end
# of a simulated-traffic session they started, or with "Judge waiting now". Either way, at most one
# judge job per agent is queued or running, and judging stops at a daily and a total cap.
AUTO_ENV = "EVALGO_PRODUCTION_AUTOJUDGE"
DAY_CAP_ENV, TOTAL_CAP_ENV = "EVALGO_JUDGE_USD_PER_DAY", "EVALGO_JUDGE_USD_TOTAL"
DAY_CAP_USD, TOTAL_CAP_USD = 0.05, 0.10          # all agents together; inside W5's $0.35 allowance


def auto_enabled() -> bool:
    import os
    return os.environ.get(AUTO_ENV, "0") == "1"


def caps() -> tuple[float, float]:
    import os
    def num(name: str, default: float) -> float:
        try:
            return max(0.0, float(os.environ.get(name, default)))
        except ValueError:
            return 0.0                              # an unreadable cap stops judging (fail closed)
    return num(DAY_CAP_ENV, DAY_CAP_USD), num(TOTAL_CAP_ENV, TOTAL_CAP_USD)


def active_job(agent: str) -> str | None:
    """A production judge job for this agent that is queued or running."""
    from evalgo import jobs
    for job_id in jobs.list_ids():
        j = jobs.read(job_id)
        if not j:
            continue
        req, status = j["request"], j["status"]
        if req.get("kind") == "production" and req.get("task") == "judge" and req.get("agent") == agent \
                and status.get("state") not in jobs.FINAL:
            return job_id
    return None


def spend_guard(conn, agent: str, estimate_usd: float) -> str | None:
    """Why a judge job can't be queued now, or None."""
    import time
    if job := active_job(agent):
        return f"a judge job for this agent is already waiting or running ({job})"
    day_cap, total_cap = caps()
    day_start = time.time() - (time.time() % 86400)
    today, total = conn.execute("SELECT COALESCE(SUM(cost_usd) FILTER (WHERE created_at >= %s), 0), "
                                "COALESCE(SUM(cost_usd), 0) FROM prod_judge_batches", (day_start,)).fetchone()
    if today + estimate_usd > day_cap:
        return f"today's judge cap is reached (${today:.4f} of ${day_cap})"
    if total + estimate_usd > total_cap:
        return f"the total judge cap is reached (${total:.4f} of ${total_cap})"
    return None


def submit(agent: str, batch: str, max_usd: float) -> tuple[str | None, str | None]:
    """Ask the VM worker to run a batch, through the jobs folder. (job id, why not)."""
    from evalgo import jobs
    from evalgo.agents import refresh
    req = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "production", "task": "judge", "batch": batch,
           "agent": agent, "max_cost_usd": round(min(max_usd, MAX_JOB_USD), 4),
           "requested_by": "EvalGo monitoring policy", "requested_at": time.time()}
    try:
        jobs.check(req, {n: list(p.scenarios) for n, p in refresh().items()})
    except jobs.Refused as e:
        return None, f"the worker won't take judge jobs yet ({e}); the next live session runs them"
    jobs.enqueue(req)
    return req["id"], None


def read_labels(agent: str, batch: str) -> dict | None:
    path = folder(agent, batch) / "labels.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if data.get("format") == FORMAT and data.get("batch") == batch else None


def outcome(judge: dict, label: str) -> str:
    if label == judge["fail_label"]:
        return "FAIL"
    if label == judge.get("pass_label"):
        return "PASS"
    return "NEEDS_REVIEW"   # uncertain, unclear or any other label: a person decides


# --- VM side ----------------------------------------------------------------------------------

def check_request(req: object, agent: str, batch: str) -> dict:
    """Untrusted input for the VM: refuse anything off-shape."""
    if not isinstance(req, dict) or req.get("format") != FORMAT or req.get("batch") != batch or req.get("agent") != agent:
        raise ValueError("the judge request doesn't match its batch")
    judges = {j.get("id"): j for j in req.get("judges") or [] if isinstance(j, dict)}
    items = req.get("items")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError("the judge request has too many items")
    for it in items:
        if not isinstance(it, dict) or it.get("judge") not in judges or not isinstance(it.get("prompt"), str) \
                or len(it["prompt"]) > MAX_PROMPT or not isinstance(it.get("conversation"), str):
            raise ValueError("a judge request item is malformed")
        if not isinstance(judges[it["judge"]].get("k"), int) or not 1 <= judges[it["judge"]]["k"] <= 5:
            raise ValueError("votes per item must be 1 to 5")
    return req


def run_batch(profile, batch: str, max_total_usd: float, index: int = 91, should_stop=None) -> Path:
    """Run one batch's prompts in the VM and write labels.json. Fails closed: a bad request or a
    failed gateway run writes an error and no labels."""
    from evalgo import judge as release_judge
    if not BATCH_RE.fullmatch(batch):
        raise ValueError("not a judge batch id")
    out = folder(profile.name, batch)
    if (out / "labels.json").exists():
        return out          # already judged (a live session took it first): never pay twice
    req = check_request(json.loads((out / "request.json").read_text()), profile.name, batch)
    judges = {j["id"]: j for j in req["judges"]}
    if should_stop and (why := should_stop()):
        raise RuntimeError(why)
    flat, spans = [], []
    for it in req["items"]:
        k = judges[it["judge"]]["k"]
        spans.append((it, len(flat), k))
        flat += [it["prompt"]] * k
    texts, run_id = release_judge._call_all(flat, max_total_usd) if flat else ([], None)
    cost = 0.0
    if run_id:
        from boundary import sandbox
        try:
            cost = json.loads((sandbox.RUNS_DIR / run_id / "gateway" / "budget.json").read_text())["spent_usd"]
        except (OSError, ValueError, KeyError):
            cost = max_total_usd   # unknown spend counts as the whole allowance (fail closed)
    results = []
    for it, pos, k in spans:
        j = judges[it["judge"]]
        votes = [release_judge._parse(t, j["labels"]) for t in texts[pos:pos + k]]
        labels = {lab for lab, _ in votes}
        unanimous = len(labels) == 1 and None not in labels
        confident = all(conf >= j.get("min_confidence", 4) for _, conf in votes)
        reason = next((m.group(1) for t in texts[pos:pos + k] if (m := re.search(r'"reason"\s*:\s*"([^"]{1,300})', t))), "")
        results.append({"conversation": it["conversation"], "judge": j["id"], "version": j["version"],
                        "label": votes[0][0] if unanimous and confident else "UNCERTAIN", "votes": votes,
                        "reason": reason})
    body = {"format": FORMAT, "batch": batch, "agent": profile.name, "results": results, "cost_usd": cost,
            "gateway_run": run_id, "finished_at": time.time()}
    tmp = out / ".labels.json.tmp"
    tmp.write_text(json.dumps(body, indent=1))
    tmp.rename(out / "labels.json")
    return out
