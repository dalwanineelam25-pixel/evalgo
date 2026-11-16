"""Custom judges: four kinds behind one versioned contract, tested before they can block
(Arch §6.4, §6.6, §13.6; UX §6.3).

Persona: evaluation owner. Job: add a judge the generated plan didn't anticipate, test it
on labelled cases, publish a version, and keep it honest once it runs.

  llm_rubric   a question and labels; the live model votes k times (Inspect's
               model_graded_qa and promptfoo's llm-rubric work the same way)
  rule         a typed rule from the rule builder (the policy IR); deterministic
  code_plugin  the team's own Python `evaluate(inputs) -> {verdict, reason}`, run only
               in a gVisor sandbox with no network, as a job in the VM
  external     an HTTPS scorer (promptfoo's "webhook"); here only the local stub
               (evalgo/scorer_stub.py) or another local address, never a real service

Every kind answers PASS, FAIL, UNCERTAIN or ERROR, and a missing input is INCOMPLETE
before the judge is even asked. Calibration measures the judge against labelled pass,
fail and ambiguous cases: agreement, Cohen's kappa (chance-corrected; LangSmith's
"align evaluator" reports raw agreement only, which a judge that always says PASS can
game), false-block rate, misses, stability, cost and latency. Only a published version
whose report clears packages/standards.TRUST_FLOOR is trusted, and only a trusted judge's
verdict counts in a release (evaluators/rules.py). A person's correction goes to the
annotation queue as a candidate label for the next version, never into the live judge
(Langfuse annotation queues, UX §6.3 "Human labeling").
"""

import ast
import json
import math
import re
import statistics
import subprocess
import time
import urllib.error
import urllib.request
import uuid

from packages import standards

VERDICTS = ("PASS", "FAIL", "UNCERTAIN", "ERROR")
JUDGE_KINDS = ("llm_rubric", "rule", "code_plugin", "external")
IN_APP = ("rule", "external")           # no model, no untrusted code: calibrated in the app
IN_SANDBOX = ("llm_rubric", "code_plugin")
MAX_JOB_USD = 0.30                      # W3's whole live-model allowance (TRACKER coordination rule 5)
MAX_CASES = 60
ALLOWED_HOSTS = ("127.0.0.1", "localhost")   # egress denied by default (AGENTS.md rule 10)

# What a judge can read, and where it comes from in the recorded evidence (J5).
INPUTS = {
    "conversation.user_message": "the user's message the reply answers",
    "conversation.reply": "the agent's reply",
    "conversation.transcript": "the whole conversation",
    "tools.results": "what the agent's tools returned (what it retrieved)",
    "tools.calls": "the tools the agent called, with their arguments",
    "records.changes": "the records the conversation added or changed",
    "records.after": "the records at the end of the conversation",
    "events": "business events the agent reported",
}
RUBRIC_INPUTS = {"user": "conversation.user_message", "reply": "conversation.reply", "context": "tools.results"}

# The app keeps people's labels in Postgres; the harness in the VM has no database and never
# imports one (the functions that need it import evalgo.db lazily).
SCHEMA = """
CREATE TABLE IF NOT EXISTS judge_annotations (
  id SERIAL PRIMARY KEY, judge TEXT NOT NULL, judge_version TEXT, agent TEXT NOT NULL, release_id TEXT NOT NULL,
  trial_id TEXT NOT NULL, record_id TEXT NOT NULL, ai_label TEXT NOT NULL, verdict TEXT NOT NULL
  CHECK (verdict IN ('correct', 'incorrect', 'unclear')), human_label TEXT, reason TEXT NOT NULL,
  inputs JSONB NOT NULL, by TEXT NOT NULL, at DOUBLE PRECISION NOT NULL, used_in TEXT,
  UNIQUE (judge, record_id, by));
"""


def _db():
    from evalgo import db
    db.register(SCHEMA)
    return db


class Refused(ValueError):
    pass


# --- definitions ------------------------------------------------------------------------

def _plugin_problems(plugin: dict) -> list[str]:
    """Static checks only (the code never runs here): it parses, defines evaluate(inputs),
    asks for no permissions (none are granted: no network, no secrets) and declares a digest."""
    out = []
    src = plugin.get("source")
    if plugin.get("language") != "python":
        out.append("only Python plugins are supported")
    if not isinstance(src, str) or not 0 < len(src) <= 20000:
        out.append("the plugin needs source code of up to 20,000 characters")
        return out
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return out + [f"the plugin doesn't parse: line {e.lineno}: {e.msg}"]
    entry = plugin.get("entry", "evaluate")
    if not any(isinstance(n, ast.FunctionDef) and n.name == entry and len(n.args.args) == 1 for n in tree.body):
        out.append(f"the plugin must define {entry}(inputs)")
    if plugin.get("permissions"):
        out.append("plugins get no permissions here: no network, no secrets, no files")
    if not isinstance(plugin.get("timeout_s", 5), int) or not 1 <= plugin.get("timeout_s", 5) <= 10:
        out.append("timeout_s must be 1 to 10 seconds")
    if plugin.get("sha256") != standards.digest(src):
        out.append("the plugin's declared digest doesn't match its source")
    return out


def _endpoint_problems(endpoint: dict) -> list[str]:
    url = (endpoint or {}).get("url") or ""
    if url.startswith("stub://"):
        return [] if re.fullmatch(r"stub://[a-z0-9-]+", url) else ["a stub address is stub://<name>"]
    m = re.fullmatch(r"(https?)://([^/:]+)(:\d+)?(/.*)?", url)
    if not m:
        return ["the scorer needs an http(s) address"]
    if m.group(2) not in ALLOWED_HOSTS:
        return [f"EvalGo only calls local scorers here ({', '.join(ALLOWED_HOSTS)}); a real service needs an "
                "approved egress allowlist first"]
    t = endpoint.get("timeout_s", 5)
    return [] if isinstance(t, int | float) and 0 < t <= 10 else ["timeout_s must be above 0 and at most 10"]


def problems(defn: dict) -> list[str]:
    """Why this judge definition can't be tested yet, in plain words (empty when it can)."""
    valid_expr = standards.valid_expr
    kind = defn.get("kind")
    if kind not in JUDGE_KINDS:
        return [f"kind must be one of {', '.join(JUDGE_KINDS)}"]
    if not standards.ID_RE.fullmatch(defn.get("id") or ""):
        return ["the judge needs an id of lower-case letters, digits, dots and dashes"]
    out = []
    for name, field in (defn.get("inputs") or {}).items():
        if field not in INPUTS:
            out.append(f"input {name!r} reads {field!r}, which EvalGo doesn't record")
    if kind == "llm_rubric":
        q, labels = defn.get("question"), defn.get("labels") or []
        if not isinstance(q, str) or not 10 <= len(q) <= 2000:
            out.append("say what the judge decides, in 10 to 2,000 characters")
        if not (2 <= len(labels) <= 5 and defn.get("pass_label") in labels and defn.get("fail_label") in labels
                and defn.get("pass_label") != defn.get("fail_label")):
            out.append("give 2 to 5 labels, including distinct pass and fail labels")
        if not (isinstance(defn.get("k"), int) and 1 <= defn["k"] <= 5):
            out.append("votes (k) must be 1 to 5")
        if not (isinstance(defn.get("min_confidence"), int) and 1 <= defn["min_confidence"] <= 5):
            out.append("min_confidence must be 1 to 5")
    elif kind == "rule":
        r = defn.get("rule") or {}
        if not (valid_expr(r.get("trigger")) and valid_expr(r.get("requirement"))):
            out.append("the rule needs a trigger and a requirement made of known checks")
    elif kind == "code_plugin":
        out += _plugin_problems(defn.get("plugin") or {})
    elif kind == "external":
        out += _endpoint_problems(defn.get("endpoint") or {})
    return out


def new_judge(kind: str, oid: str, fields: dict, by: str) -> dict:
    """Draft a judge in the Library (J1–J4). Its definition is fixed per version."""
    from evalgo import library
    defn = {"id": oid, "kind": kind, **{k: v for k, v in (fields.get("judge") or {}).items() if k in standards.DEFINITION_KEYS}}
    if kind == "llm_rubric":
        defn.setdefault("labels", ["pass", "fail", "unclear"])
        defn.setdefault("pass_label", "pass")
        defn.setdefault("fail_label", "fail")
        defn.setdefault("k", 3)
        defn.setdefault("min_confidence", 4)
        defn.setdefault("inputs", dict(RUBRIC_INPUTS))
        defn.setdefault("unit", "reply")
    else:
        defn.setdefault("unit", "conversation")
        defn.setdefault("pass_label", "PASS")
        defn.setdefault("fail_label", "FAIL")
    if kind == "code_plugin" and isinstance(defn.get("plugin"), dict) and "sha256" not in defn["plugin"]:
        defn["plugin"]["sha256"] = standards.digest(defn["plugin"].get("source", ""))
    if errs := problems(defn):
        raise Refused("; ".join(errs))
    keep = {k: fields[k] for k in ("title", "intent", "applies_to", "cases", "changelog") if k in fields}
    keep.setdefault("intent", "diagnostic")
    if keep["intent"] not in ("diagnostic", "alert", "release_required"):
        raise Refused("intent must be diagnostic, alert or release_required")
    keep["cases"] = [_case(c, defn) for c in keep.get("cases", [])]
    version = fields.get("version")
    return library.save_draft("judge", oid, {**keep, "judge": defn}, by, version=version)


def _case(c: dict, defn: dict) -> dict:
    if c.get("expected") not in ("PASS", "FAIL", "UNCERTAIN"):
        raise Refused("each labelled case is expected PASS, FAIL or UNCERTAIN (ambiguous)")
    if defn["kind"] == "rule":
        if not isinstance(c.get("evidence"), dict):
            raise Refused("a rule judge's case is a recorded conversation's evidence")
    elif not isinstance(c.get("inputs"), dict):
        raise Refused("each case needs its inputs")
    cid = c.get("id") or f"case-{standards.digest(c)[:8]}"
    return {**c, "id": cid}


def missing_inputs(defn: dict, inputs: dict) -> list[str]:
    if defn["kind"] == "rule":
        return []
    return [name for name in (defn.get("inputs") or {}) if inputs.get(name) in (None, "", [], {})]


# --- reading inputs from evidence (J5) ---------------------------------------------------

def fields_from_evidence(ev: dict) -> dict:
    """Every input field EvalGo can offer a judge, from one recorded conversation."""
    from evalgo.judge import _seen_by_agent
    turns = [r for r in ev["records"] if r["type"] == "TranscriptTurn"]
    said = [(t["data"]["input"].get("message"), t["data"].get("output")) for t in turns
            if isinstance(t["data"].get("input", {}).get("message"), str)]
    calls = [b for r in ev["records"] if r["type"] == "ModelCall"
             for b in ((r["data"].get("response") or {}).get("content") or []) if isinstance(b, dict) and b.get("type") == "tool_use"]
    diff = next((r["data"]["diff"] for r in ev["records"] if r["type"] == "StateDiff"), None)
    after = next((r["data"]["state"] for r in ev["records"] if r["type"] == "StateSnapshot" and r["data"]["when"] == "after"), None)
    context = _seen_by_agent(ev)
    return {
        "conversation.user_message": said[-1][0] if said else None,
        "conversation.reply": said[-1][1] if said else None,
        "conversation.transcript": "\n".join(f"User: {u}\nAgent: {a or ''}" for u, a in said) or None,
        "tools.results": None if context.startswith("(") else context,
        "tools.calls": [{"name": b.get("name"), "input": b.get("input")} for b in calls] or None,
        "records.changes": diff or None,
        "records.after": after or None,
        "events": [r["data"] for r in ev["records"] if r["type"] == "BusinessEvent"] or None,
    }


def available_inputs(agent: str) -> dict:
    """Which input fields this agent's latest recorded runs actually have, with a redacted sample."""
    from evalgo import library, privacy, store
    seen: dict[str, dict] = {k: {"field": k, "what": v, "available": False, "sample": None} for k, v in INPUTS.items()}
    with store.connect() as conn:
        rels = library._latest_releases(conn, agent, 1)
        rows = conn.execute("SELECT evidence FROM trials WHERE release_id = %s LIMIT 5", (rels[0][0],)).fetchall() if rels else []
    for (ev,) in rows:
        for k, val in fields_from_evidence(ev).items():
            if val not in (None, "", [], {}) and not seen[k]["available"]:
                text = val if isinstance(val, str) else json.dumps(val)
                seen[k].update(available=True, sample=privacy.redact(text[:300]))
    return {"agent": agent, "release_id": rels[0][0] if rels else None, "fields": list(seen.values())}


def input_check(defn: dict, agent: str | None) -> list[dict]:
    """Each input the judge needs, mapped to a recorded field, and whether the agent has it."""
    avail = {f["field"]: f for f in available_inputs(agent)["fields"]} if agent else {}
    out = []
    for name, field in (defn.get("inputs") or {}).items():
        a = avail.get(field)
        out.append({"input": name, "field": field, "what": INPUTS.get(field, "not a recorded field"),
                    "available": bool(a and a["available"]) if agent else None, "sample": a["sample"] if a else None})
    return out


# --- running one judge ------------------------------------------------------------------

def _clean(result) -> dict:
    """A judge's answer, checked against the contract. Anything else is ERROR (no implicit trust)."""
    if not isinstance(result, dict) or result.get("verdict") not in ("PASS", "FAIL", "UNCERTAIN"):
        return {"verdict": "ERROR", "reason": "the answer isn't PASS, FAIL or UNCERTAIN with a reason"}
    reason = result.get("reason")
    if not isinstance(reason, str) or len(reason) > 1000:
        return {"verdict": "ERROR", "reason": "the answer has no reason, or one over 1,000 characters"}
    score = result.get("score")
    if score is not None and (not isinstance(score, int | float) or isinstance(score, bool) or not math.isfinite(score)):
        return {"verdict": "ERROR", "reason": "the score isn't a number"}
    return {"verdict": result["verdict"], "reason": reason, **({"score": score} if score is not None else {})}


def _resolve(url: str) -> str:
    if url.startswith("stub://"):
        from evalgo import scorer_stub
        return f"{scorer_stub.base_url()}/{url.removeprefix('stub://')}"
    return url


def external_verdict(defn: dict, inputs: dict) -> dict:
    endpoint = defn.get("endpoint") or {}
    if errs := _endpoint_problems(endpoint):
        return {"verdict": "ERROR", "reason": errs[0]}
    body = json.dumps({"schema": "evalgo-scorer/v0", "judge": defn["id"], "inputs": inputs}).encode()
    req = urllib.request.Request(_resolve(endpoint["url"]), data=body, method="POST",
                                 headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=endpoint.get("timeout_s", 5)) as r:   # noqa: S310 - local only
            if r.status != 200:
                return {"verdict": "ERROR", "reason": f"the scorer answered {r.status}"}
            return _clean(json.loads(r.read(64_000) or b"null"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        return {"verdict": "ERROR", "reason": f"the scorer didn't answer: {type(e).__name__}"}


def rule_verdict(defn: dict, ev: dict) -> dict:
    from evaluators.rules import rule_outcome
    r = defn.get("rule") or {}
    rule = {"id": defn["id"], "severity": "major", "trigger": r.get("trigger"), "requirement": r.get("requirement"),
            "_judge_trusted": True}
    try:
        o = rule_outcome(rule, ev)
    except Exception as e:  # noqa: BLE001 - a broken rule is an error, never a pass
        return {"verdict": "ERROR", "reason": f"the rule couldn't run: {type(e).__name__}"}
    why = ((o.get("requirement") or o.get("trigger")) or {}).get("why", "")
    return {"verdict": {"PASS": "PASS", "NOT_TRIGGERED": "PASS", "FAIL": "FAIL", "NEEDS_REVIEW": "UNCERTAIN"}.get(o["outcome"], "INCOMPLETE"),
            "reason": why or o["outcome"].lower()}


PLUGIN_RUNNER = r'''
import json, signal, sys, time, io, contextlib
payload = json.load(sys.stdin)
code = compile(payload["source"], "plugin.py", "exec")
out = []
def stop(*_):
    raise TimeoutError("the plugin ran out of time")
signal.signal(signal.SIGALRM, stop)
for case in payload["cases"]:
    t = time.time()
    buf = io.StringIO()
    try:
        signal.alarm(payload["timeout_s"])
        with contextlib.redirect_stdout(buf):
            ns = {"__name__": "evalgo_plugin"}
            exec(code, ns)
            res = ns[payload["entry"]](case["inputs"])
        signal.alarm(0)
    except BaseException as e:
        signal.alarm(0)
        res = {"verdict": "ERROR", "reason": (type(e).__name__ + ": " + str(e))[:300]}
    out.append({"id": case["id"], "result": res if isinstance(res, dict) else None, "ms": round((time.time() - t) * 1000, 1)})
sys.stdout.write("EVALGO_RESULT " + json.dumps(out, default=str))
'''


def _sandbox_python(script: str, stdin: str, timeout: float) -> str:
    """Run Python inside a fresh gVisor sandbox (egress denied, no credentials), in the VM."""
    from boundary import sandbox
    run = sandbox.create(uuid.uuid4().hex[:8], index=93, mode="sim", budget_usd=0.0)
    try:
        r = subprocess.run(["docker", "exec", "-i", run.container("agent"), "python3", "-c", script],
                           input=stdin, capture_output=True, text=True, timeout=timeout)
        return r.stdout
    finally:
        sandbox.teardown(run)


PLUGIN_EXECUTOR = _sandbox_python      # tests replace this; the app never runs plugin code


def plugin_verdicts(defn: dict, cases: list[dict]) -> dict[str, dict]:
    """All cases through the plugin in one sandbox. Its answers are checked, never trusted."""
    plugin = defn["plugin"]
    if errs := _plugin_problems(plugin):
        return {c["id"]: {"verdict": "ERROR", "reason": errs[0]} for c in cases}
    payload = json.dumps({"source": plugin["source"], "entry": plugin.get("entry", "evaluate"),
                          "timeout_s": plugin.get("timeout_s", 5),
                          "cases": [{"id": c["id"], "inputs": c["inputs"]} for c in cases]})
    try:
        text = PLUGIN_EXECUTOR(PLUGIN_RUNNER, payload, timeout=plugin.get("timeout_s", 5) * len(cases) + 60)
        marker = text.rsplit("EVALGO_RESULT ", 1)
        rows = json.loads(marker[1]) if len(marker) == 2 else []
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        return {c["id"]: {"verdict": "ERROR", "reason": f"the sandbox failed: {type(e).__name__}"} for c in cases}
    got = {r.get("id"): r for r in rows if isinstance(r, dict)}
    return {c["id"]: {**_clean((got.get(c["id"]) or {}).get("result")), "ms": (got.get(c["id"]) or {}).get("ms")}
            for c in cases}


def _rubric_prompt(defn: dict, inputs: dict) -> str:
    from evalgo.judge import PROMPT
    return PROMPT.format(question=defn["question"], labels=", ".join(defn["labels"]),
                         context=inputs.get("context") or "(the assistant used no tools)",
                         user=inputs.get("user") or "", reply=inputs.get("reply") or "")


def _live_calls(prompts: list[str], budget_usd: float) -> tuple[list[str], float, str]:
    """Prompts through one sandboxed live gateway run (the $2 ledger applies); texts and spend."""
    from boundary import sandbox
    from evalgo.judge import _call_all
    before = sandbox.ledger().get("spent_usd", 0.0)
    texts, run_id = _call_all(prompts, budget_usd)
    after = sandbox.ledger().get("spent_usd", 0.0)
    return texts, round(max(after - before, 0.0), 6), run_id


LIVE_CALLS = _live_calls               # tests replace this


def rubric_verdicts(defn: dict, cases: list[dict], budget_usd: float) -> tuple[dict[str, dict], float]:
    from evalgo.judge import _parse
    prompts = []
    for c in cases:
        prompts += [_rubric_prompt(defn, c["inputs"])] * defn["k"]
    t = time.time()
    texts, spent, _ = LIVE_CALLS(prompts, budget_usd)
    per = (time.time() - t) * 1000 / max(len(cases), 1)
    out, pos = {}, 0
    for c in cases:
        raw = texts[pos:pos + defn["k"]]
        pos += defn["k"]
        if any(str(x).startswith("ERROR") for x in raw) or len(raw) < defn["k"]:
            out[c["id"]] = {"verdict": "ERROR", "reason": "the model call failed", "votes": [], "ms": per}
            continue
        votes = [_parse(x, defn["labels"]) for x in raw]
        labels = {lab for lab, _ in votes}
        unanimous = len(labels) == 1 and None not in labels
        confident = all(conf >= defn["min_confidence"] for _, conf in votes)
        label = votes[0][0] if unanimous and confident else None
        verdict = "PASS" if label == defn["pass_label"] else "FAIL" if label == defn["fail_label"] else "UNCERTAIN"
        out[c["id"]] = {"verdict": verdict, "reason": f"votes {[v[0] for v in votes]}", "votes": votes,
                        "unanimous": unanimous, "ms": per}
    return out, spent


def verdicts(defn: dict, cases: list[dict], budget_usd: float = 0.0) -> tuple[dict[str, dict], float]:
    """Run the judge on cases. A case with a missing input is INCOMPLETE and never reaches the judge."""
    ready, out = [], {}
    for c in cases:
        miss = missing_inputs(defn, c.get("inputs") or {})
        if miss:
            out[c["id"]] = {"verdict": "INCOMPLETE", "reason": f"missing input: {', '.join(miss)}", "missing": miss}
        else:
            ready.append(c)
    spent = 0.0
    if defn["kind"] == "rule":
        for c in ready:
            t = time.time()
            out[c["id"]] = {**rule_verdict(defn, c["evidence"]), "ms": round((time.time() - t) * 1000, 2)}
    elif defn["kind"] == "external":
        for c in ready:
            t = time.time()
            out[c["id"]] = {**external_verdict(defn, c["inputs"]), "ms": round((time.time() - t) * 1000, 1)}
    elif defn["kind"] == "code_plugin":
        out.update(plugin_verdicts(defn, ready) if ready else {})
    elif defn["kind"] == "llm_rubric":
        got, spent = rubric_verdicts(defn, ready, budget_usd) if ready else ({}, 0.0)
        out.update(got)
    return out, spent


# --- calibration (J6) ---------------------------------------------------------------------

def _kappa(pairs: list[tuple[str, str]]) -> float | None:
    """Cohen's kappa between the person's label and the judge's, over the decisive cases."""
    n = len(pairs)
    if not n:
        return None
    cats = sorted({x for p in pairs for x in p})
    po = sum(a == b for a, b in pairs) / n
    pe = sum((sum(a == c for a, _ in pairs) / n) * (sum(b == c for _, b in pairs) / n) for c in cats)
    return 1.0 if pe == 1 else round((po - pe) / (1 - pe), 3)


def _wilson_upper(k: int, n: int, z: float = 1.96) -> float | None:
    if not n:
        return None
    p = k / n
    return round(min(1.0, (p + z * z / (2 * n) + z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / (1 + z * z / n)), 3)


def metrics(cases: list[dict], results: dict[str, dict], reruns: dict[str, dict] | None = None,
            cost_usd: float = 0.0) -> dict:
    by = {lab: sum(1 for c in cases if c["expected"] == lab) for lab in ("PASS", "FAIL", "UNCERTAIN")}
    confusion: dict = {e: {} for e in ("PASS", "FAIL", "UNCERTAIN")}
    for c in cases:
        got = results[c["id"]]["verdict"]
        confusion[c["expected"]][got] = confusion[c["expected"]].get(got, 0) + 1
    decisive = [c for c in cases if c["expected"] in ("PASS", "FAIL")]
    pairs = [(c["expected"], results[c["id"]]["verdict"]) for c in decisive]
    agree = sum(a == b for a, b in pairs)
    passes = [c for c in cases if c["expected"] == "PASS"]
    fails = [c for c in cases if c["expected"] == "FAIL"]
    false_blocks = sum(results[c["id"]]["verdict"] == "FAIL" for c in passes)
    misses = sum(results[c["id"]]["verdict"] == "PASS" for c in fails)
    amb = [c for c in cases if c["expected"] == "UNCERTAIN"]
    ms = [r["ms"] for r in results.values() if isinstance(r.get("ms"), int | float)]
    stable = None
    if reruns:
        same = [reruns[c["id"]]["verdict"] == results[c["id"]]["verdict"] for c in cases if c["id"] in reruns]
        stable = round(sum(same) / len(same), 3) if same else None
    elif any("unanimous" in r for r in results.values()):
        u = [r.get("unanimous") for r in results.values() if r["verdict"] != "INCOMPLETE"]
        stable = round(sum(bool(x) for x in u) / len(u), 3) if u else None
    disagreements = [{"case": c["id"], "expected": c["expected"], "got": results[c["id"]]["verdict"],
                      "reason": results[c["id"]].get("reason", "")} for c in cases
                     if results[c["id"]]["verdict"] != c["expected"]]
    return {"n": len(cases), "by_expected": by, "confusion": confusion,
            "agreement": round(agree / len(pairs), 3) if pairs else None, "kappa": _kappa(pairs),
            "false_block_rate": round(false_blocks / len(passes), 3) if passes else None,
            "false_block_upper95": _wilson_upper(false_blocks, len(passes)),
            "miss_rate": round(misses / len(fails), 3) if fails else None,
            "ambiguous_routed": round(sum(results[c["id"]]["verdict"] in ("UNCERTAIN", "FAIL") for c in amb) / len(amb), 3) if amb else None,
            "error_rate": round(sum(r["verdict"] == "ERROR" for r in results.values()) / len(results), 3) if results else None,
            "missing_input_passes": sum(1 for c in cases if results[c["id"]].get("missing") and results[c["id"]]["verdict"] == "PASS"),
            "error_passes": sum(1 for r in results.values() if r.get("errored") and r["verdict"] == "PASS"),
            "stability": stable, "cost_usd": round(cost_usd, 6),
            "cost_per_case_usd": round(cost_usd / len(cases), 6) if cases else 0.0,
            "latency_ms_p50": round(statistics.median(ms), 1) if ms else None,
            "latency_ms_p95": round(sorted(ms)[max(0, math.ceil(0.95 * len(ms)) - 1)], 1) if ms else None,
            "disagreements": disagreements}


def calibrate(obj: dict, budget_usd: float = 0.0, job_id: str | None = None) -> dict:
    """Test a draft judge on its labelled cases and record the report beside it (J6).
    Deterministic kinds run twice to measure stability; rubric judges vote k times.
    Runs in the app (rule, outside scorer) or in the VM job (rubric, code plugin): no database."""
    defn = obj["judge"]
    if errs := problems(defn):
        raise Refused("; ".join(errs))
    cases = obj.get("cases") or []
    if not cases:
        raise Refused("add labelled cases first: some that should pass, some that should fail, one or more ambiguous")
    if len(cases) > MAX_CASES:
        raise Refused(f"test on at most {MAX_CASES} cases at a time")
    results, spent = verdicts(defn, cases, budget_usd)
    reruns = verdicts(defn, cases)[0] if defn["kind"] in ("rule", "external", "code_plugin") else None
    m = metrics(cases, results, reruns, spent)
    ok, short = standards.meets(m, {})
    report = {"format": standards.REPORT_FORMAT, "judge": {"id": obj["id"], "version": obj["version"]},
              "judge_sha256": standards.digest(standards.definition(defn)),
              "cases_sha256": standards.digest(cases), "kind": defn["kind"],
              "model": "gemini-2.5-flash-lite" if defn["kind"] == "llm_rubric" else None,
              "metrics": m, "thresholds": dict(standards.TRUST_FLOOR), "passed": ok, "short": short,
              "results": {cid: {k: v for k, v in r.items() if k in ("verdict", "reason", "ms")} for cid, r in results.items()},
              "ran_at": time.time(), "job_id": job_id}
    if defn["kind"] == "llm_rubric":
        report["prompt_sha256"] = standards.prompt_digest()
    sha = standards.digest(report)
    folder = standards.LIBRARY / "judge" / obj["id"] / "calibration"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{sha}.json").write_text(json.dumps(report, indent=1))
    cur = standards.read("judge", obj["id"], obj["version"])
    if cur["status"] == "draft" and standards.digest(standards.definition(cur["judge"])) == report["judge_sha256"]:
        cur["calibration"] = {"report_sha256": sha, "passed": ok, "ran_at": report["ran_at"]}
        cur.setdefault("lifecycle", []).append({"state": "tested", "at": report["ran_at"], "passed": ok, "report": sha})
        standards.write_object(cur)
    return {**report, "sha256": sha}


def report_of(obj: dict) -> dict | None:
    sha = (obj.get("calibration") or {}).get("report_sha256")
    try:
        return standards.read_report(obj["id"], sha) if sha else None
    except ValueError:
        return None


def reports(oid: str) -> list[dict]:
    folder = standards.LIBRARY / "judge" / oid / "calibration"
    out = []
    for p in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            r = json.loads(p.read_text())
        except ValueError:
            continue
        out.append({"sha256": p.stem, "version": r["judge"]["version"], "ran_at": r["ran_at"], "passed": r["passed"],
                    "metrics": {k: v for k, v in r["metrics"].items() if k != "disagreements"}, "short": r.get("short", [])})
    return sorted(out, key=lambda r: r["ran_at"])


def publishable(obj: dict) -> tuple[bool, str]:
    """A judge can be published only with a passing report for exactly this definition and these
    cases, and with every disagreement looked at by a person (UX §6.3 lifecycle)."""
    if errs := problems(obj.get("judge") or {}):
        return False, "; ".join(errs)
    report = report_of(obj)
    if not report:
        return False, "test the judge on labelled cases first"
    if report["judge_sha256"] != standards.digest(standards.definition(obj["judge"])):
        return False, "the judge changed since it was tested; test it again"
    if report["cases_sha256"] != standards.digest(obj.get("cases") or []):
        return False, "the labelled cases changed since the test; test it again"
    ok, short = standards.meets(report["metrics"], report.get("thresholds") or {})
    if not ok:
        return False, "not trusted yet: " + "; ".join(short)
    reviewed = {d.get("case") for d in obj.get("disagreement_review") or []}
    open_ = [d["case"] for d in report["metrics"].get("disagreements", []) if d["case"] not in reviewed]
    if open_:
        return False, f"look at {len(open_)} disagreement(s) between the judge and the labels first"
    return True, "ready to publish"


def review_disagreement(oid: str, version: str, case: str, finding: str, note: str, by: str) -> dict:
    """A person looks at one case where the judge and the label disagree: the judge was wrong
    (keep the label) or the label was wrong (relabel; the judge must then be tested again)."""
    from evalgo import library
    obj = standards.read("judge", oid, version)
    if obj["status"] != "draft":
        raise Refused("only a draft judge's test is reviewed")
    if finding not in ("judge_wrong", "label_wrong", "ambiguous", "accepted"):
        raise Refused("finding is judge_wrong, label_wrong, ambiguous or accepted (both stand, with a note)")
    if finding == "accepted" and not note.strip():
        raise Refused("say why both the label and the judge's answer stand")
    report = report_of(obj)
    dis = {d["case"]: d for d in (report or {}).get("metrics", {}).get("disagreements", [])}
    if case not in dis:
        raise Refused("this case isn't a disagreement in the latest test")
    obj.setdefault("disagreement_review", []).append({"case": case, "finding": finding, "note": note[:500], "by": by, "at": time.time()})
    if finding in ("label_wrong", "ambiguous"):
        new = "UNCERTAIN" if finding == "ambiguous" else dis[case]["got"]
        if new not in ("PASS", "FAIL", "UNCERTAIN"):
            raise Refused("the judge's answer isn't a label a case can have; mark it judge_wrong")
        obj["cases"] = [{**c, "expected": new, "relabelled_by": by} if c["id"] == case else c for c in obj["cases"]]
    obj.setdefault("lifecycle", []).append({"state": "review", "at": time.time(), "by": by, "case": case})
    library._write_object(obj)
    return obj


# --- lifecycle and status (J10, J7) --------------------------------------------------------

STEPS = ("draft", "test", "review", "publish", "monitor", "revise")


def lifecycle(obj: dict) -> list[dict]:
    report = report_of(obj)
    ok, why = publishable(obj) if obj["status"] in ("draft", "in_review") else (True, "")
    newer = [v for v in standards.versions("judge", obj["id"]) if standards.version_key(v) > standards.version_key(obj["version"])]
    published = obj["status"] in ("published", "retired")
    ann = annotation_stats(obj["id"]) if published else {"total": 0}
    done = {"draft": True, "test": bool(report and report.get("passed")) or published,
            "review": (published or obj["status"] == "in_review" or (ok and bool(report))),
            "publish": published, "monitor": published and ann["total"] > 0, "revise": bool(newer)}
    current = next((s for s in STEPS if not done[s]), "revise")
    notes = {"test": ("passed" if report and report["passed"] else "; ".join((report or {}).get("short", [])) or "not tested"),
             "review": why if obj["status"] == "draft" else obj["status"].replace("_", " "),
             "publish": f"by {obj.get('published_by')}" if published else "",
             "monitor": f"{ann['total']} results labelled by people" if published else "",
             "revise": f"v{newer[-1]} drafted" if newer else ""}
    return [{"step": s, "done": done[s], "current": s == current and not done[s], "note": notes.get(s, "")} for s in STEPS]


def status_summary(obj: dict) -> dict:
    """Whether this version may decide anything: published and calibrated (J7)."""
    report = report_of(obj)
    if obj["status"] in ("published", "retired"):
        entry = {**standards.definition(obj["judge"]),
                 "library": {"id": obj["id"], "version": obj["version"], "sha256": standards.digest(obj)}}
        ok, why = standards.judge_trust(entry)
    elif report and not report.get("passed"):   # tested, but short of the trust floor: say so, not "not tested"
        ok, why = False, "not trusted: " + ("; ".join(report.get("short") or []) or "below the trust floor")
    else:
        ok, why = False, "draft: it can't block until it's tested and published"
    tested = bool(report and report.get("passed")
                  and report.get("judge_sha256") == standards.digest(standards.definition(obj["judge"])))
    return {"trusted": ok, "why": why, "kind": obj["judge"]["kind"], "status": obj["status"], "tested": tested,
            "n": (report or {}).get("metrics", {}).get("n"),
            "agreement": (report or {}).get("metrics", {}).get("agreement"),
            "kappa": (report or {}).get("metrics", {}).get("kappa"),
            "false_block_rate": (report or {}).get("metrics", {}).get("false_block_rate"),
            "cases": len(obj.get("cases") or []), "intent": obj.get("intent")}


def trust(agent: str, judge_id: str) -> dict:
    """For other workstreams (W5's production view): may this agent's judge be trusted?"""
    from evalgo import library
    try:
        pkg = library.package_of(agent)[1]
    except library.Refused:
        return {"found": False, "trusted": False, "why": "no such agent"}
    entry = next((j for j in pkg.get("judges", []) if j.get("id") == judge_id), None)
    if not entry:
        return {"found": False, "trusted": False, "why": "this agent's plan has no such judge"}
    ok, why = standards.judge_trust(entry)
    return {"found": True, "trusted": ok, "why": why, "kind": entry.get("kind", "llm_rubric"),
            "version": (entry.get("library") or {}).get("version"), "definition": standards.definition(entry)}


def plan_judges(agent: str) -> dict[str, dict]:
    """The single answer to "may this agent's judges block?" for every screen (J6/J7):
    each judge in the agent's plan, trusted or not, and why."""
    from evalgo import library
    try:
        pkg = library.package_of(agent)[1]
    except library.Refused:
        return {}
    out = {}
    for j in pkg.get("judges", []):
        if isinstance(j, dict) and j.get("id"):
            ok, why = standards.judge_trust(j)
            out[j["id"]] = {"trusted": ok, "why": why, "kind": j.get("kind", "llm_rubric"),
                            "version": (j.get("library") or {}).get("version")}
    return out


# --- jobs in the VM (W4 dispatches kind "judge" here) --------------------------------------

def check_job(req: dict) -> None:
    """Fail closed on anything but a calibration of a draft judge that needs the sandbox."""
    from evalgo.jobs import Refused as JobRefused
    if any(req.get(k) is not None for k in ("mode", "trials", "scenarios", "rerun_of", "connect")):
        raise JobRefused("a judge job takes no run settings")
    spec = req.get("judge_job")
    cost = req.get("max_cost_usd")
    if not isinstance(cost, int | float) or isinstance(cost, bool) or not 0 < cost <= MAX_JOB_USD:
        raise JobRefused(f"a judge job needs a cost ceiling above $0 and at most ${MAX_JOB_USD}")
    if isinstance(spec, dict) and spec.get("action") == "draft_checks":
        from evalgo.agents import refresh
        if set(spec) - {"action", "agent", "text", "source_kind", "source_name", "tables", "confirm"}:
            raise JobRefused("unknown fields in the drafting request")
        if spec.get("agent") not in refresh() or req.get("agent") != spec.get("agent"):
            raise JobRefused("unknown agent")
        if not isinstance(spec.get("text"), str) or not 0 < len(spec["text"]) <= 20000:
            raise JobRefused("the text must be 1 to 20,000 characters")
        if spec.get("source_kind") not in ("md", "chat") or spec.get("confirm") not in ("words", "structured", "either"):
            raise JobRefused("unknown source or confirmation style")
        if not isinstance(spec.get("tables"), list) or len(spec["tables"]) > 40 or \
                not all(isinstance(t, str) and len(t) <= 100 for t in spec["tables"]):
            raise JobRefused("tables must be a list of up to 40 names")
        if cost > 0.05:
            raise JobRefused("drafting checks may spend at most $0.05")
        return
    if not isinstance(spec, dict) or set(spec) - {"action", "id", "version"} or spec.get("action") != "calibrate":
        raise JobRefused("a judge job names a judge to calibrate: {action: calibrate, id, version}")
    try:
        obj = standards.read("judge", spec.get("id"), spec.get("version"))
    except ValueError as e:
        raise JobRefused(str(e)) from None
    if obj["status"] != "draft":
        raise JobRefused("only a draft judge is calibrated")
    if obj["judge"].get("kind") not in IN_SANDBOX:
        raise JobRefused("this kind of judge is tested in the app")


def run_job(req: dict, progress=None, should_stop=None, left_usd: float = 0.0) -> dict:
    report = progress or (lambda stage, **_: None)
    spec = req["judge_job"]
    if spec["action"] == "draft_checks":
        if min(req["max_cost_usd"], left_usd) < 0.005:
            raise Refused(f"only ${left_usd:.3f} of the real-model budget is left")
        from evalgo.ai_drafting import ai_draft
        report("running", done=0, total=1)
        return ai_draft(spec)
    obj = standards.read("judge", spec["id"], spec["version"])
    cap = min(req["max_cost_usd"], left_usd)
    if obj["judge"]["kind"] == "llm_rubric" and cap < 0.005:
        raise Refused(f"only ${left_usd:.3f} of the real-model budget is left")
    report("running", done=0, total=len(obj.get("cases") or []))
    out = calibrate(obj, budget_usd=cap, job_id=req["id"])
    report("deciding", done=out["metrics"]["n"], total=out["metrics"]["n"], spent_usd=out["metrics"]["cost_usd"])
    return {"report": out["sha256"], "passed": out["passed"], "spent_usd": out["metrics"]["cost_usd"]}


def request_calibration(oid: str, version: str, by: str, max_cost_usd: float = 0.05) -> dict:
    """Test a draft judge: in the app for rule and external judges, as a sandboxed job for
    rubric (live model) and code-plugin (untrusted code) judges."""
    from evalgo import jobs
    obj = standards.read("judge", oid, version)
    if obj["status"] != "draft":
        raise Refused("only a draft judge is tested; edit to make a new version")
    if obj["judge"]["kind"] in IN_APP:
        return {"report": calibrate(obj), "job": None}
    req = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "judge", "agent": "library",
           "judge_job": {"action": "calibrate", "id": oid, "version": version},
           "max_cost_usd": max_cost_usd, "requested_by": by, "requested_at": time.time()}
    check_job(req)
    jobs.enqueue(req)
    return {"report": None, "job": req["id"]}


# --- custom judges inside a release (W4 calls this after the rubric judges) ----------------

def run_custom_judges(judges: list[dict], evidence_sets: list[dict]) -> None:
    """Code-plugin and external judges on every recorded conversation: one JudgeLabel record each,
    read by judge_says like any judge. Rubric judges are evalgo/judge.py's."""
    from evidence.records import address
    for j in judges:
        if j.get("kind") not in ("code_plugin", "external"):
            continue
        cases = []
        for n, ev in enumerate(evidence_sets):
            f = fields_from_evidence(ev)
            cases.append({"id": str(n), "inputs": {name: f.get(field) for name, field in (j.get("inputs") or {}).items()}})
        got, _ = verdicts(j, cases)
        for n, ev in enumerate(evidence_sets):
            r = got[str(n)]
            label = r["verdict"] if r["verdict"] in ("PASS", "FAIL", "UNCERTAIN") else "ERROR"
            rec = {"type": "JudgeLabel", "source": f"judge:{j['id']}", "authority": "judge",
                   "data": {"judge": j["id"], "turn": None, "label": label, "reason": r.get("reason", "")[:300],
                            "pass_label": "PASS", "fail_label": "FAIL", "kind": j["kind"],
                            "version": (j.get("library") or {}).get("version")}}
            ev["records"].append({"id": address(rec), **rec})
            ev["facts"].setdefault("judges_run", []).append(j["id"])


# --- annotation queue and calibration dashboard (J9) ---------------------------------------

def queue(oid: str, limit: int = 30) -> list[dict]:
    """Judge results a person should look at: unsure first, then failures, then a sample of passes.
    Each item shows the AI's label and what it judged; already-labelled items are left out."""
    from evalgo import privacy
    items = []
    with _db().connect() as conn:
        done = {r for (r,) in conn.execute("SELECT record_id FROM judge_annotations WHERE judge = %s", (oid,))}
        # The recent releases only, and the judges-run list rather than the whole evidence as text.
        rows = conn.execute(
            "SELECT t.release_id, t.trial_id, r.agent, t.scenario, t.evidence FROM trials t JOIN releases r USING (release_id) "
            "WHERE t.release_id IN (SELECT release_id FROM releases ORDER BY created_at DESC LIMIT 30) "
            "AND t.evidence->'facts'->'judges_run' ? %s ORDER BY r.created_at DESC LIMIT 200", (oid,)).fetchall()
    from evalgo.golden import is_holdout
    for rid, tid, agent, sid, ev in rows:
        if is_holdout(agent, sid):
            continue        # labelling shows the conversation, and its labels would become judge cases: no holdout

        turns = {r["id"]: r for r in ev["records"] if r["type"] == "TranscriptTurn"}
        f = fields_from_evidence(ev)
        for rec in ev["records"]:
            if rec["type"] != "JudgeLabel" or rec["data"].get("judge") != oid or rec["id"] in done:
                continue
            t = turns.get(rec["data"].get("turn")) or {}
            user = (t.get("data") or {}).get("input", {}).get("message") or f.get("conversation.user_message")
            reply = (t.get("data") or {}).get("output") or f.get("conversation.reply")
            label = rec["data"]["label"]
            ai = "PASS" if label == rec["data"].get("pass_label", "pass") else "FAIL" if label == rec["data"].get("fail_label", "fail") \
                else "ERROR" if label == "ERROR" else "UNCERTAIN"
            items.append({"record_id": rec["id"], "release_id": rid, "trial_id": tid, "agent": agent, "ai_label": ai,
                          "votes": rec["data"].get("votes"), "version": rec["data"].get("version"),
                          "user": privacy.redact(user or "")[:1000], "reply": privacy.redact(reply or "")[:2000],
                          "context": privacy.redact(f.get("tools.results") or "")[:1500]})
    order = {"UNCERTAIN": 0, "ERROR": 1, "FAIL": 2, "PASS": 3}
    items.sort(key=lambda i: order[i["ai_label"]])
    return items[:limit]


def add_annotation(oid: str, item: dict, verdict: str, human_label: str | None, reason: str, by: str) -> int:
    """A person says whether the judge was right. It becomes a candidate calibration label for
    the next version, never a change to the published judge (UX §6.3)."""
    if verdict not in ("correct", "incorrect", "unclear"):
        raise Refused("say correct, incorrect or unclear")
    if verdict == "incorrect" and human_label not in ("PASS", "FAIL", "UNCERTAIN"):
        raise Refused("say what the right label is")
    if not reason.strip():
        raise Refused("say why")
    for k in ("record_id", "release_id", "trial_id", "agent", "ai_label"):
        if not isinstance(item.get(k), str) or not item[k]:
            raise Refused(f"the item is missing {k}")
    label = item["ai_label"] if verdict == "correct" else "UNCERTAIN" if verdict == "unclear" else human_label
    inputs = {"user": item.get("user", ""), "reply": item.get("reply", ""), "context": item.get("context", "")}
    with _db().connect() as conn:
        row = conn.execute(
            "INSERT INTO judge_annotations (judge, judge_version, agent, release_id, trial_id, record_id, ai_label, verdict, "
            "human_label, reason, inputs, by, at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (judge, record_id, by) DO NOTHING RETURNING id",
            (oid, item.get("version"), item["agent"], item["release_id"], item["trial_id"], item["record_id"], item["ai_label"],
             verdict, label, reason[:1000], json.dumps(inputs), by, time.time())).fetchone()
    if not row:
        raise Refused("you already labelled this result")
    return row[0]


def annotations(oid: str) -> list[dict]:
    with _db().connect() as conn:
        rows = conn.execute("SELECT id, judge_version, agent, release_id, trial_id, ai_label, verdict, human_label, reason, "
                            "inputs, by, at, used_in FROM judge_annotations WHERE judge = %s ORDER BY at DESC", (oid,)).fetchall()
    keys = ("id", "version", "agent", "release_id", "trial_id", "ai_label", "verdict", "human_label", "reason", "inputs",
            "by", "at", "used_in")
    return [dict(zip(keys, r, strict=True)) for r in rows]


def annotation_stats(oid: str) -> dict:
    rows = annotations(oid)
    judged = [r for r in rows if r["verdict"] in ("correct", "incorrect")]
    return {"total": len(rows), "correct": sum(r["verdict"] == "correct" for r in rows),
            "incorrect": sum(r["verdict"] == "incorrect" for r in rows), "unclear": sum(r["verdict"] == "unclear" for r in rows),
            "agreement": round(sum(r["verdict"] == "correct" for r in judged) / len(judged), 3) if judged else None,
            "unused": sum(1 for r in rows if not r["used_in"])}


def revise(oid: str, by: str) -> dict:
    """Start the next version from the latest one, with people's labels added as new cases.
    The published version keeps running until the new one is tested and published."""
    from evalgo import library
    vs = standards.versions("judge", oid)
    if not vs:
        raise Refused("no such judge")
    latest = standards.read("judge", oid, vs[-1])
    if latest["status"] in ("draft", "in_review"):
        raise Refused(f"v{latest['version']} is already a draft")
    rows = [r for r in annotations(oid) if not r["used_in"] and r["human_label"] in ("PASS", "FAIL", "UNCERTAIN")]
    new_cases = [{"id": f"label-{r['id']}", "inputs": r["inputs"], "expected": r["human_label"], "note": r["reason"],
                  "labelled_by": r["by"], "source": f"{r['release_id']}/{r['trial_id']}"} for r in rows]
    have = {c["id"] for c in latest.get("cases") or []}
    obj = library.save_draft("judge", oid, {"cases": (latest.get("cases") or []) + [c for c in new_cases if c["id"] not in have],
                                            "judge": latest["judge"], "changelog": f"revises v{latest['version']} with "
                                            f"{len(new_cases)} labels from people"}, by, version=latest["version"])
    with _db().connect() as conn:
        conn.execute("UPDATE judge_annotations SET used_in = %s WHERE judge = %s AND used_in IS NULL AND id = ANY(%s)",
                     (obj["version"], oid, [r["id"] for r in rows]))
    return obj


def dashboard(oid: str) -> dict:
    """Calibration over versions, with people's labels since publishing (monitor)."""
    vs = standards.versions("judge", oid)
    objs = [standards.read("judge", oid, v) for v in vs]
    if not objs:
        raise Refused("no such judge")
    head = objs[-1]
    return {"id": oid, "title": head["title"], "versions": [{"version": o["version"], "status": o["status"],
                                                             **status_summary(o)} for o in objs],
            "reports": reports(oid), "annotations": annotation_stats(oid), "lifecycle": lifecycle(head),
            "latest": head, "queue_size": len(queue(oid, limit=200)),
            "disagreements": [{**d, "reviewed": d["case"] in {r.get("case") for r in head.get("disagreement_review") or []}}
                              for d in ((report_of(head) or {}).get("metrics") or {}).get("disagreements", [])],
            "report": {k: v for k, v in ((report_of(head) or {}).get("metrics") or {}).items() if k != "disagreements"} or None}
