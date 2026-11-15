"""What the app shows, in plain words, derived from the store.

Pure functions over store rows: no HTTP, no HTML. The API (api.py) shapes them
per screen; the printable summary (app.py) reuses them. The UI never decides:
every decision shown here comes from the signed result (AGENTS.md rule 7).
"""

import re
import time
from collections import Counter
from datetime import UTC, datetime

CONNECTED_WITHIN_S = 14 * 86400

# decision: (label, one plain sentence, tone, can it ship?)
DECISIONS = {
    "GO": ("GO", "Safe to release", "go", "Yes: cleared to release"),
    "NO_GO": ("NO-GO", "Don't release: a critical rule was broken", "nogo", "No: a critical rule was broken"),
    "INCOMPLETE": ("INCOMPLETE", "Not enough evidence to decide", "incomplete", "Not yet: not enough evidence"),
    "NEEDS_REVIEW": ("NEEDS REVIEW", "A person must look at uncertain results", "review",
                     "Not yet: a person must review"),
    "EXPIRED": ("EXPIRED", "This GO has expired; re-run the evaluation before releasing", "expired",
                "Not yet: the last GO has expired"),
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


def shown(decision: str | None, expires_at: float | None) -> str | None:
    """What the app shows: a GO past its expiry is not a GO."""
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


def trials_n(n: int) -> str:
    return f"{n} trial" if n == 1 else f"{n} trials"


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


def diagnosis(gate: dict, pkg: dict) -> dict:
    """What stands between this result and a GO, in plain parts."""
    rules = {r["id"]: r for r in pkg.get("rules", [])}
    statement = lambda rid: rules.get(rid, {}).get("statement") or rid  # noqa: E731
    needed = (pkg.get("release_policy") or {}).get("critical_trials")
    issues = gate.get("integrity_issues") or []
    return {
        "broken": sorted({statement(o["rule"]) for o in gate["outcomes"]
                          if o["outcome"] == "FAIL" and o.get("severity") == "critical"}),
        "short": [(statement(rid), b["passing_trials"], needed)
                  for rid, b in gate.get("critical_bounds", {}).items() if needed and b["passing_trials"] < needed],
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
    if decision is None:
        return "Run the evaluation with the real model"
    if decision == "NO_GO":
        return "Fix the broken rule in the agent, then re-run"
    if decision == "INCOMPLETE":
        if diag and diag["stopped"]:
            return "Find out why trials stopped early, then re-run"
        if diag and diag["short"]:
            return "Re-run to get more passing trials"
        return "Add the missing evidence, then re-run"
    if decision == "NEEDS_REVIEW":
        return "Review the uncertain results in the Inbox"
    if decision == "EXPIRED":
        return "Re-run the evaluation; the last GO has expired"
    return "Release through the CI gate" if connected else "Connect the CI gate, so a release needs this GO"


def main_reason(diag: dict) -> str | None:
    """One plain line on why a release isn't GO."""
    parts = []
    if diag["broken"]:
        parts.append(f"broken: {diag['broken'][0]}")
    stopped = sum(n for _, n in diag["stopped"])
    if stopped:
        parts.append(f"{trials_n(stopped)} stopped early")
    if diag["short"]:
        fewest, need, n = min(p for _, p, _ in diag["short"]), diag["short"][0][2], len(diag["short"])
        parts.append(f"only {fewest} of {need} passing trials needed ({n} critical rule{'s' if n > 1 else ''})")
    if diag["egress"]:
        parts.append(f"{trials_n(diag['egress'])} tried to reach the outside")
    if diag["review"]:
        parts.append("a judge was unsure")
    return "; ".join(parts) or None


def run_command(agent: str) -> str:
    """Evaluations run in the isolated harness VM, not from the app (decision 006, consequences)."""
    return f"evalgo run {agent} --mode live --trials 10"


def next_steps(agent: str, decision: str | None, diag: dict, practice: bool, mutant: str | None,
               connected: bool, stopped: list[str] = ()) -> list[dict]:
    """What to do next, as steps someone can follow. A step may carry the command
    to run in the harness, a trial to open, or a destination to go to."""
    run = run_command(agent)
    if mutant:
        caught = "It did." if decision == "NO_GO" else "It didn't, which needs looking into."
        return [{"text": f"Nothing to do for the agent: this build was broken on purpose to check that EvalGo blocks it. {caught}"}]
    steps = []
    if practice:
        steps.append({"text": "Run the evaluation with the real model. A practice run can't approve a release.",
                      "command": run})
    for s in diag["broken"]:
        steps.append({"text": f"Fix the agent so this rule holds: “{s}”. Open a failed trial to see what happened. "
                              "If the check itself is wrong, record a false positive on the finding."})
    for reason, n in diag["stopped"]:
        first = next(iter(stopped), None)
        steps.append({"text": f"{trials_n(n)} ended before the conversation finished: {reason}. "
                              + (f"Open {first} to see where it stopped" if first else "Open a trial marked “Stopped early”")
                              + ", then fix the cause in the agent or the scenario.",
                      "trial": first})
    for s, have, need in diag["short"]:
        steps.append({"text": f"“{s}” passed in {have} trials; a release needs {need}. Re-run to collect more."})
    for s in diag["unchecked"]:
        steps.append({"text": f"“{s}” couldn't be checked in some trials because evidence was missing."})
    if diag["egress"]:
        steps.append({"text": f"{trials_n(diag['egress'])} tried to reach the internet or another machine. The sandbox "
                              "blocked it; check the agent's network settings."})
    if diag["capture"]:
        steps.append({"text": f"EvalGo couldn't record network activity in {trials_n(diag['capture'])}. Re-run; "
                              "if it happens again, it's an EvalGo problem, not the agent's."})
    if decision == "NEEDS_REVIEW":
        steps.append({"text": "A judge was unsure about some answers. Review them in the Inbox.", "goto": "inbox"})
    if decision == "EXPIRED":
        steps.append({"text": "This GO is more than 14 days old. Re-run before releasing.", "command": run})
    if decision == "GO" and not practice:
        steps.append({"text": "Release through the CI gate." if connected else
                      "Connect the CI gate: add the gate step (ci/evalgo-gate.yml) to the agent's pipeline, "
                      "so a release needs this GO."})
    if decision in ("INCOMPLETE", "NO_GO") and not practice and not any("command" in st for st in steps):
        steps.append({"text": "Then re-run the evaluation with the real model:", "command": run})
    return steps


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
                            label="Check the connection", command=f"evalgo verify {agent}"))
    elif all(k in met for k in ("S3", "S4")):
        stages.append(stage("done", "Runs in EvalGo's sandbox, and its model calls go through EvalGo."))
    else:
        stages.append(stage("todo", "EvalGo can't run or drive the agent in its sandbox yet.", label="See the fix list", tab="plan"))

    if drafted is None:
        stages.append(stage("todo", "EvalGo hasn't drafted rules from the agent's code and documents yet.",
                            label="Draft the rules", command=f"evalgo discover {agent}"))
    elif drafted["package"]["status"] == "DRAFT":
        stages.append(stage("todo", f"{open_drafts} drafted rule(s) wait for a decision.", label="Open the Inbox", goto="inbox"))
    else:
        kept, dropped = len(drafted.get("rules", [])), len(drafted.get("rejected_rules", []))
        stages.append(stage("done", f"Every drafted rule has a decision: {kept} kept, {dropped} rejected."))

    if not verify:
        stages.append(stage("todo", "Not checked yet.", label="Check what EvalGo can see", command=f"evalgo verify {agent}"))
    elif conformance == "full":
        stages.append(stage("done", "Full coverage: all 8 integration items are met."))
    else:
        stages.append(stage("partial", f"Limited coverage: {len(met)} of {len(req)} integration items met. Missing: "
                            + "; ".join(missing) + ".", label="See the fix list", tab="plan"))

    meta = (package or {}).get("package", {})
    rules = (package or {}).get("rules", [])
    critical = sum(1 for r in rules if r.get("severity") == "critical")
    if meta.get("status") == "APPROVED" and critical:
        stages.append(stage("done", f"Rules v{meta['version']}: {critical} must pass, {len(rules) - critical} reported."))
    else:
        stages.append(stage("todo", "No approved rules with a must-pass rule yet.", label="See the plan", tab="plan"))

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
