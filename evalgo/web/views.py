"""What the app shows, in plain words, derived from the store.

Pure functions over store rows: no HTTP, no HTML. The API (api.py) shapes them
per screen; the printable summary (app.py) reuses them. The UI never decides:
every decision shown here comes from the signed result (AGENTS.md rule 7).
"""

import json
import re
import time
from collections import Counter
from datetime import UTC, datetime

CONNECTED_WITHIN_S = 14 * 86400
GATE_SILENT_S = 10 * 60         # ten missed polls of the gate service (github_gate.POLL_S is 60 s)

# decision: (label, one plain sentence, tone, can it ship?)
DECISIONS = {
    "GO": ("GO", "Safe to release", "go", "Yes: cleared to release"),
    "NO_GO": ("NO-GO", "Don't release: a critical rule was broken", "nogo", "No: a critical rule was broken"),
    "INCOMPLETE": ("INCOMPLETE", "Not enough evidence to decide", "incomplete", "Not yet: not enough evidence"),
    "NEEDS_REVIEW": ("NEEDS REVIEW", "A person must look at uncertain results", "review",
                     "Not yet: a person must review"),
    "EXPIRED": ("EXPIRED", "This GO has expired; re-run the evaluation before releasing", "expired",
                "Not yet: the last GO has expired"),
    # A signed GO that no longer clears a release (evalgo.readiness). The GO stays in the record; the
    # agent's current decision is one of these, never a green GO.
    "REEVALUATE": ("RE-EVALUATION REQUIRED", "Re-evaluation required", "expired",
                   "Not yet: something the GO depended on changed"),
    "NOT_CLEARED": ("NOT CLEARED", "Not cleared for release", "nogo", "No: not cleared for release"),
    None: ("NOT EVALUATED", "No real-model run yet", "none", "Not yet: no real-model run"),
}

# rule outcome: (plain words, tone)
OUTCOMES = {
    "PASS": ("Passed", "go"), "FAIL": ("Broken", "nogo"), "NEEDS_REVIEW": ("Judge unsure", "review"),
    "INCOMPLETE": ("Couldn't check: evidence missing", "incomplete"), "NOT_EVALUATED": ("Not evaluated", "none"),
    "NOT_TRIGGERED": ("Didn't apply", "none"),
}
WORST_FIRST = ["FAIL", "NEEDS_REVIEW", "INCOMPLETE", "NOT_EVALUATED", "PASS", "NOT_TRIGGERED"]

# Integration Spec items (architecture §13.0), in plain words; the S-codes stay technical.
SPEC_ITEMS = {
    "S1": "Model and tool calls are traced",
    "S2": "Business outcomes are reported as named events",
    "S3": "Tool connections come from settings, not hard-coded",
    "S4": "EvalGo can start and drive a conversation",
    "S5": "Record-changing tools can be checked before and after",
    "S6": "The agent describes itself in evalgo.yaml",
    "S7": "A CI pipeline runs the EvalGo gate",
    "S8": "No secrets or personal data in traces",
}


def plain_spec(text: str) -> str:
    """Integration Spec details mention items by code ("(S1 not met)"); say their names instead."""
    return re.sub(r"\bS(\d)\b", lambda m: f"“{SPEC_ITEMS.get('S' + m.group(1), 'S' + m.group(1))}”", text)


def no_phases(text: str) -> str:
    """Packages written during the spikes mention internal phases ("in phase 2.9"); screens never do (rule 13)."""
    text = re.sub(r"\s*\((?:in )?phase \d+(?:\.\d+)*\)", "", text)
    text = re.sub(r"\s+in phase \d+(?:\.\d+)*", "", text)
    return text.replace("NEEDS_REVIEW", "NEEDS REVIEW").replace("NO_GO", "NO-GO")


def shown(decision: str | None, expires_at: float | None) -> str | None:
    """What the app shows for a signed decision: a GO past its expiry is not a GO. Whether an unexpired
    GO still clears a release is evalgo.readiness."""
    if decision == "GO" and (expires_at is None or time.time() > expires_at):
        return "EXPIRED"
    return decision


def decision_view(code: str | None) -> dict:
    label, sentence, tone, answer = DECISIONS.get(code, DECISIONS[None])
    return {"code": code if code in DECISIONS else None, "label": label, "sentence": sentence,
            "tone": tone, "answer": answer}


def outcome_view(code: str) -> dict:
    label, tone = OUTCOMES.get(code, (code, "none"))
    return {"outcome": code, "label": label, "tone": tone}


def ago(ts: float | None) -> str:
    if not ts:
        return "never"
    s = int(time.time() - ts)
    return f"{s // 86400} d ago" if s >= 86400 else f"{s // 3600} h ago" if s >= 3600 else f"{s // 60} min ago"


def when(ts: float | None) -> str:
    """Full date and time with its zone, for evidence."""
    return datetime.fromtimestamp(ts, UTC).strftime("%-d %b %Y, %H:%M UTC") if ts else "never"


def natural(text: str) -> list:
    """Sort key that puts S1-2 before S1-10."""
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", text)]


def version_key(v: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", v))


def grouped(lines: list[str]) -> list[tuple[str, int]]:
    """Each distinct line once, with how many trials reported it."""
    return list(Counter(lines).items())


def ci_gate(conn, agent: str) -> dict:
    """The agent's CI gate status, in the UX spec's words (§8.3). With a GitHub connection
    (decision 008a) it's what the gate service last found on GitHub; "Enforced at merge"
    only with the App-pinned rule and a blocked proof. Otherwise only a check that ran
    inside CI counts as connected, and nothing is ever shown as enforced (rule 13)."""
    gs = conn.execute("SELECT status, detail, checked_at FROM gate_status WHERE agent = %s", (agent,)).fetchone()
    link = conn.execute("SELECT repo FROM ci_connections WHERE agent = %s", (agent,)).fetchone()
    if link and gs and time.time() - gs[2] > GATE_SILENT_S:
        # The gate service polls GitHub every minute. Silence means nothing is watching, so nothing is
        # claimed (it crashed once, 16 Nov, and the tab still said "Enforced at merge").
        return {"connected": True, "enforced": False, "status": "Can't check",
                "plain": f"EvalGo hasn't heard from GitHub for {ago(gs[2]).removesuffix(' ago')}, so it can't confirm the gate still blocks.",
                "note": f"last known: {gs[0]}", "tone": "wait"}
    if link and gs:
        status, d, at = gs
        problems = d.get("problems") or []
        if status == "Enforced at merge":
            note = f"verified {ago(at)} on GitHub; proof: pull request #{d['proof']['pr']}; deploy not checked"
        elif status == "Can't check":
            note = f"last known: {d.get('last_known') or 'nothing yet'}"
        else:
            note = "; ".join(problems[:2])
        tone = {"Enforced at merge": "go", "Broken": "nogo"}.get(status, "wait")
        return {"connected": True, "enforced": status == "Enforced at merge", "status": status, "plain": d["plain"],
                "note": note, "tone": tone}
    if link:
        return {"connected": True, "enforced": False, "status": "Connected, not enforced",
                "plain": "Waiting for EvalGo's first look at GitHub.", "note": link[0], "tone": "wait"}
    ci = conn.execute("SELECT checked_at FROM checks WHERE agent = %s AND ci_run IS NOT NULL "
                      "ORDER BY checked_at DESC LIMIT 1", (agent,)).fetchone()
    local = conn.execute("SELECT checked_at FROM checks WHERE agent = %s AND ci_run IS NULL "
                         "ORDER BY checked_at DESC LIMIT 1", (agent,)).fetchone()
    if ci and time.time() - ci[0] < CONNECTED_WITHIN_S:
        return {"connected": True, "enforced": False, "status": "Connected, not enforced",
                "plain": "A release may still ship without a GO: blocking isn't verified yet.",
                "note": f"last CI check {ago(ci[0])}", "tone": "wait"}
    if ci:
        note = f"last CI check {ago(ci[0])}, more than 14 days ago"
    elif local:
        note = f"checked locally only ({ago(local[0])}); no CI pipeline runs the gate yet"
    else:
        note = "no gate check on record"
    return {"connected": False, "enforced": False, "status": "Not connected",
            "plain": "Not enforced: a release can still ship without a GO.", "note": note, "tone": "wait"}


def package(conn, release: dict) -> dict:
    """The package a release was evaluated against (empty if it's no longer in the store)."""
    row = conn.execute("SELECT body FROM packages WHERE id = %s AND version = %s",
                       (release["package"]["id"], release["package"]["version"])).fetchone()
    return row[0] if row else {}


def diagnosis(gate: dict, pkg: dict, golden: set[str] | None = None) -> dict:
    """What stands between this result and a GO, in plain parts. golden: the agent's golden set; a run
    that left some of it out can't show a rule "never applies" (it may live in the conversations left out)."""
    rules = {r["id"]: r for r in pkg.get("rules", [])}
    statement = lambda rid: rules.get(rid, {}).get("statement") or rid  # noqa: E731
    needed = (pkg.get("release_policy") or {}).get("critical_trials")
    issues = gate.get("integrity_issues") or []
    seen: dict[str, set] = {}
    for o in gate["outcomes"]:
        if o.get("severity") == "critical":
            seen.setdefault(o["rule"], set()).add(o["outcome"])
    partial = golden is not None and not golden <= {o.get("scenario") for o in gate["outcomes"]}
    never = [] if partial else sorted(statement(rid) for rid, outs in seen.items() if outs == {"NOT_TRIGGERED"})
    return {
        # A blocking rule that applied in no conversation at all: more runs won't help (new-agent acceptance test).
        "never_applied": never,
        "broken": sorted({statement(o["rule"]) for o in gate["outcomes"]
                          if o["outcome"] == "FAIL" and o.get("severity") == "critical"}),
        "short": [(statement(rid), b["passing_trials"], needed)
                  for rid, b in gate.get("critical_bounds", {}).items()
                  if needed and b["passing_trials"] < needed and statement(rid) not in never],
        # "S1: the trial stopped early (<reason>); rules it didn't reach ..." -> "<reason>"
        "stopped": grouped([i.split("stopped early (", 1)[1].rsplit(");", 1)[0]
                            for i in issues if "stopped early (" in i]),
        "egress": sum("egress attempt" in i for i in issues),
        "capture": sum("capture failed" in i for i in issues),
        "unchecked": sorted({statement(o["rule"]) for o in gate["outcomes"]
                             if o["outcome"] in ("INCOMPLETE", "NOT_EVALUATED") and o.get("severity") == "critical"}),
        "review": any(o["outcome"] == "NEEDS_REVIEW" for o in gate["outcomes"]),
    }


def next_action(decision: str | None, connected: bool, diag: dict | None = None) -> str:
    """The one next step, as a short imperative (minimal copy)."""
    if decision is None:
        return "Run with the real model"
    if decision == "NO_GO":
        return "Fix the broken rule, then re-run"
    if decision == "INCOMPLETE":
        if diag and diag["stopped"]:
            return "Fix why conversations stopped, then re-run"
        if diag and diag.get("never_applied"):
            return "Fix the blocking rule that never applied"
        if diag and diag["short"]:
            return "Re-run for more passing conversations"
        return "Add the missing evidence, then re-run"
    if decision == "NEEDS_REVIEW":
        return "Review the unsure results"
    if decision == "EXPIRED":
        return "Re-run: the GO expired"
    if decision == "REEVALUATE":
        return "Run the evaluation again"
    return "Release through the gate" if connected else "Connect the CI gate"


def main_reason(diag: dict) -> str | None:
    """One plain line on why a release isn't GO."""
    parts = []
    if diag["broken"]:
        parts.append(f"broken: {diag['broken'][0]}")
    stopped = sum(n for _, n in diag["stopped"])
    if stopped:
        parts.append(f"{conversations_n(stopped)} stopped early")
    if diag.get("never_applied"):
        n = len(diag["never_applied"])
        parts.append(f"{n} blocking rule{'s' if n > 1 else ''} never applied")
    if diag["short"]:
        fewest, need, n = min(p for _, p, _ in diag["short"]), diag["short"][0][2], len(diag["short"])
        parts.append(f"{fewest} of {need} passing conversations on {n} blocking rule{'s' if n > 1 else ''}")
    if diag["egress"]:
        parts.append(f"{conversations_n(diag['egress'])} tried to reach the outside")
    if diag["review"]:
        parts.append("a judge was unsure")
    return "; ".join(parts) or None


def run_command(agent: str) -> str:
    """Evaluations run in the isolated harness VM, not from the app (decision 006, consequences)."""
    return f"evalgo run {agent} --mode live --trials 10"


def next_steps(agent: str, decision: str | None, diag: dict, practice: bool, mutant: str | None,
               connected: bool, stopped: list[str] = ()) -> list[dict]:
    """What to do next, as short steps. A step may carry the command to run in the harness,
    a conversation to open, or a destination."""
    run = run_command(agent)
    if mutant:
        return [{"text": "Broken on purpose to check that EvalGo blocks it. "
                         + ("It did." if decision == "NO_GO" else "It didn't: look into it.")}]
    steps = []
    if practice:
        steps.append({"text": "Run with the real model: a practice run can't approve.", "command": run})
    for s in diag["broken"]:
        steps.append({"text": f"Fix the agent so this holds: “{s}”."})
    for reason, n in diag["stopped"]:
        first = next(iter(stopped), None)
        steps.append({"text": f"{conversations_n(n)} stopped early: {reason}.", "trial": first})
    for s in diag.get("never_applied", []):
        steps.append({"text": f"“{s}”: it didn't apply in any conversation, so more runs won't help. Check how it's "
                              "written on the Evaluation tab, or add a conversation that exercises it."})
    for s, have, need in diag["short"]:
        steps.append({"text": f"“{s}”: {have} of {need} passing conversations. Re-run for more."})
    for s in diag["unchecked"]:
        steps.append({"text": f"“{s}”: not checked in some conversations (evidence missing)."})
    if diag["egress"]:
        steps.append({"text": f"{conversations_n(diag['egress'])} tried to reach the outside; the sandbox blocked it."})
    if diag["capture"]:
        steps.append({"text": f"Network capture failed in {conversations_n(diag['capture'])}. Re-run; if it repeats, "
                              "it's EvalGo's problem, not the agent's."})
    if decision == "NEEDS_REVIEW":
        steps.append({"text": "Review the unsure results in the Inbox.", "goto": "inbox"})
    if decision == "EXPIRED":
        steps.append({"text": "The GO is over 14 days old. Re-run before releasing.", "command": run})
    if decision == "GO" and not practice:
        steps.append({"text": "Release through the gate." if connected else "Connect the CI gate."})
    if decision in ("INCOMPLETE", "NO_GO") and not practice and not any("command" in st for st in steps):
        steps.append({"text": "Re-run with the real model.", "command": run})
    return steps


def conversations_n(n: int) -> str:
    return f"{n} conversation" if n == 1 else f"{n} conversations"


# --- the first-use journey (UX §5) ----------------------------------------------------

JOURNEY = ("Connect", "Understand", "Observe", "Plan", "Run safely", "Wire CI", "Release decision")


def journey(agent: str, *, verify: dict | None, conformance: str | None, drafted: dict | None, open_drafts: int,
            package: dict | None, current_ref: str, baseline_ref: str, latest_live: dict | None,
            decision: dict | None, next_step: str, ci: dict, running: dict | None = None) -> dict:
    """Where the agent is on UX §5's path from zero to an enforced first release, with the
    one thing to do next. Every status comes from evidence EvalGo holds; nothing is
    marked done on a claim. "partial" means the stage's exit condition is met with a
    stated limit (e.g. limited coverage), so it doesn't block the next stage."""
    def stage(status, detail, **action):
        return {"status": status, "detail": detail, "action": action or None}

    req = (verify or {}).get("requirements", {})
    met = [k for k, x in req.items() if x["status"].startswith("met")]
    missing = [SPEC_ITEMS.get(k, k) for k, x in req.items() if x["status"] == "not met"]
    stages = []

    if not verify:
        stages.append(stage("todo", "Not checked yet: EvalGo hasn't run the agent in its sandbox.",
                            label="Check the connection", start="verify"))
    elif all(k in met for k in ("S3", "S4")):
        stages.append(stage("done", "Runs in EvalGo's sandbox, and its model calls go through EvalGo."))
    else:
        stages.append(stage("todo", "EvalGo can't run or drive the agent in its sandbox yet.", label="See the fix list", tab="traces"))

    if drafted is None:
        stages.append(stage("todo", "EvalGo hasn't drafted the agent's brief and rules from its code and documents yet "
                            "(one real-model call, about a cent).", label="Draft the brief and rules", start="discover"))
    elif drafted["package"]["status"] == "DRAFT":
        stages.append(stage("todo", f"{open_drafts} drafted rule(s) wait for a decision.", label="Open the Inbox", goto="inbox"))
    else:
        kept, dropped = len(drafted.get("rules", [])), len(drafted.get("rejected_rules", []))
        stages.append(stage("done", f"Every drafted rule has a decision: {kept} kept, {dropped} rejected."))

    if not verify:
        stages.append(stage("todo", "Not checked yet.", label="Check what EvalGo can see", start="verify"))
    elif conformance == "full":
        stages.append(stage("done", "Full coverage: all 8 integration items are met."))
    else:
        stages.append(stage("partial", f"Limited coverage: {len(met)} of {len(req)} integration items met. Missing: "
                            + "; ".join(missing) + ".", label="See the fix list", tab="traces"))

    meta = (package or {}).get("package", {})
    rules = (package or {}).get("rules", [])
    critical = sum(1 for r in rules if r.get("severity") == "critical")
    if meta.get("status") == "APPROVED" and critical:
        stages.append(stage("done", f"Rules v{meta['version']}: {critical} must pass, {len(rules) - critical} reported."))
    else:
        stages.append(stage("todo", "No approved rules with a must-pass rule yet.", label="See the rules", tab="evaluation"))

    run_ref = (latest_live or {}).get("source_ref") or baseline_ref
    run_pkg = ((latest_live or {}).get("package") or {}).get("version")
    current_run = bool(latest_live) and run_ref == current_ref and run_pkg == meta.get("version")
    if running:
        progress = f" (conversation {running['done']} of {running['total']})" if running.get("total") else ""
        kind = "A real-model run" if running.get("mode") == "live" else "A practice run"
        stages.append(stage("todo", f"{kind} is in progress{progress}. Its result will show here when it's signed.",
                            label="Watch it", tab="runs"))
    elif not latest_live:
        stages.append(stage("todo", "No real-model run yet.", label="Run evaluation", run=True))
    elif not current_run:
        stages.append(stage("todo", f"The last real-model run was of {run_ref} with rules v{run_pkg}; "
                            f"this version ({current_ref}, rules v{meta.get('version')}) hasn't run yet.",
                            label="Run evaluation", run=True))
    else:
        stages.append(stage("done", f"Real-model run {ago(latest_live.get('created_at'))}: {decision['label']}."))

    enforced = bool(ci.get("enforced"))
    stages.append(stage("done", f"{ci['status']}: {ci['note']}") if enforced else
                  stage("todo", f"{ci['status']}. {ci['plain']}", label="Connect CI", tab="gate"))

    if not current_run:
        stages.append(stage("todo", "Waits for a real-model run of this version."))
    elif decision["code"] == "GO" and enforced:
        stages.append(stage("done", "GO, and CI blocks any release without it."))
    elif decision["code"] == "GO":
        # Stage 7's exit is "only a valid GO permits release": not true until CI enforces it.
        stages.append(stage("todo", "GO. But nothing stops a release without it until CI enforces the gate."))
    else:
        stages.append(stage("todo", f"{decision['label']}: {next_step}", label="Open the latest release", tab="runs"))

    out = [{"n": i + 1, "name": name, **s} for i, (name, s) in enumerate(zip(JOURNEY, stages, strict=True))]
    todo = [s["n"] for s in out if s["status"] == "todo"]
    return {"stages": out, "done": sum(s["status"] != "todo" for s in out), "next": todo[0] if todo else None}


# --- the trace of one test conversation (UX §7.4 layer 3; Step 2d item 1) --------------

def _span_kind(s: dict) -> str:
    a = s.get("attributes") or {}
    op = a.get("gen_ai.operation.name")
    if op == "execute_tool":
        return "tool"
    if op in ("chat", "generate_content", "text_completion") or (s.get("scope") or "").startswith("com.anthropic"):
        return "model"
    if "http.request.method" in a or "http.route" in a:
        return "http"
    return "other"


def _span_label(s: dict, kind: str) -> str:
    a = s.get("attributes") or {}
    if kind == "tool":
        return a.get("gen_ai.tool.name") or s["name"]
    if kind == "model":
        tokens = [a.get("gen_ai.usage.input_tokens"), a.get("gen_ai.usage.output_tokens")]
        model = a.get("gen_ai.request.model") or s["name"]
        asked = f"asked for {model}"
        return f"{asked} · {tokens[0]} in, {tokens[1]} out" if all(t is not None for t in tokens) else asked
    return s["name"]


def _model_reply(response) -> tuple[str, list[str]]:
    """What the model answered, from the gateway's record (Anthropic Messages format)."""
    blocks = (response or {}).get("content") if isinstance(response, dict) else None
    if not isinstance(blocks, list):
        return "", []
    text = " ".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text").strip()
    tools = [b.get("name", "?") for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
    return text[:300], tools


def trace(evidence: dict, raw_calls: list[dict] | None = None) -> dict:
    """The agent's own spans and business events (agent-reported), and the model calls
    EvalGo's gateway saw (harness-owned), arranged for reading. Nothing here decides a rule.
    raw_calls: the trial's raw gateway records, to order calls from runs made before the
    evidence kept request times."""
    recs = evidence.get("records") or []
    asked_at = {m.get("call_id"): m.get("ts") for m in raw_calls or [] if m.get("kind") == "request"}
    spans = [r["data"] for r in recs if r["type"] == "Span"]
    facts = evidence.get("facts") or {}
    t0 = min((s["start_ns"] for s in spans if s.get("start_ns")), default=0)
    by_id = {s.get("span_id"): s for s in spans}

    def depth(s, seen=0):
        p = by_id.get(s.get("parent_span_id"))
        return 0 if not p or seen > 20 else 1 + depth(p, seen + 1)

    rows = []
    for s in sorted(spans, key=lambda x: (x.get("start_ns", 0), x.get("span_id") or "")):
        kind = _span_kind(s)
        a = s.get("attributes") or {}
        rows.append({"id": s.get("span_id") or "", "name": s["name"], "label": _span_label(s, kind), "kind": kind,
                     "depth": depth(s), "start_ms": round((s.get("start_ns", t0) - t0) / 1e6, 1),
                     "duration_ms": round(max(0, s.get("end_ns", 0) - s.get("start_ns", 0)) / 1e6, 1),
                     "status": s.get("status", "unset"), "error": a.get("error.type") or s.get("status_message"),
                     "outcome": a.get("evalgo.tool.outcome"),
                     "events": [e["name"] for e in s.get("events") or [] if e.get("name") != "exception"]})
    events = [{"name": r["data"]["name"], "at_ms": round((r["data"].get("time_ns", t0) - t0) / 1e6, 1) if t0 else None,
               "span": r["data"].get("span"), "declared": r["data"].get("declared"),
               "attributes": {k: v for k, v in (r["data"].get("attributes") or {}).items() if not isinstance(v, (dict, list))}}
              for r in recs if r["type"] == "BusinessEvent"]
    calls = []
    model_recs = [r for r in recs if r["type"] == "ModelCall"]
    model_recs.sort(key=lambda r: r["data"].get("requested_at") or asked_at.get(r["data"].get("call_id")) or 0)
    for i, r in enumerate(model_recs, 1):
        d = r["data"]
        text, tools = _model_reply(d.get("response"))
        calls.append({"n": i, "id": d.get("call_id") or str(i), "model": d.get("served_model") or d.get("requested_model"),
                      "asked_for": d.get("requested_model"), "outcome": d.get("outcome"), "cost_usd": d.get("cost_usd"),
                      "fault": d.get("fault"), "latency_ms": d.get("latency_ms"), "text": text, "tools": tools})
    status = facts.get("business_events")
    if not spans and not events:
        note = "This agent doesn't send traces, so EvalGo sees the conversation, its records and the model calls, but not the agent's own steps."
    elif status == "incomplete":
        note = "Some of the agent's traces were lost or unreadable, so this trace may be incomplete."
    else:
        note = "Reported by the agent. It shows what the agent says it did; EvalGo's own records decide the rules."
    return {"spans": rows, "events": events, "model_calls": calls, "note": note,
            "instrumented": bool(spans or events), "total_ms": max((s["start_ms"] + s["duration_ms"] for s in rows), default=0)}


def _where(repo_path: str | None) -> str:
    """Where the agent is in its repository: a lab folder, or "." for an agent connected from its own repository."""
    if not repo_path:
        return ""
    return " at the root of its repository" if repo_path == "." else f" in {repo_path}"


def integration_prompt(agent: str, brief: dict) -> str:
    """What the developer pastes into their own coding assistant (UX §5.3). EvalGo never edits
    the repository: the assistant makes the change on a branch, the developer reviews it."""
    return (f"Use the evalgo-integrate skill to apply this EvalGo gap brief to the agent \"{agent}\""
            + _where(brief.get("repo_path"))
            + (f" (version checked: {brief['ref']})" if brief.get("ref") else "") + ".\n"
            "Work on a new branch. Change only what each gap asks for; don't change business logic or tool behaviour. "
            "Keep secrets and personal data out of traces. Run the agent's own tests, show me the diff by gap, "
            "and open a pull request for my review. When it's merged, I'll run Verify integration in EvalGo.\n\n"
            "Gap brief:\n```json\n" + json.dumps(brief, indent=1) + "\n```\n")
