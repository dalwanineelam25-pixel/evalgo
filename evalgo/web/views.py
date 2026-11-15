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
    """The agent's CI gate status, in the UX spec's words (§8.3). Only a check that
    ran inside CI counts; one run on a laptop or with ci/run-local.sh never does.
    EvalGo can't yet verify that a pipeline blocks a release without a GO, so no
    agent is shown as "Enforced" (AGENTS.md rule 13)."""
    ci = conn.execute("SELECT checked_at FROM checks WHERE agent = %s AND ci_run IS NOT NULL "
                      "ORDER BY checked_at DESC LIMIT 1", (agent,)).fetchone()
    local = conn.execute("SELECT checked_at FROM checks WHERE agent = %s AND ci_run IS NULL "
                         "ORDER BY checked_at DESC LIMIT 1", (agent,)).fetchone()
    if ci and time.time() - ci[0] < CONNECTED_WITHIN_S:
        return {"connected": True, "status": "Connected, not enforced",
                "plain": "A release may still ship without a GO: blocking isn't verified yet.",
                "note": f"last CI check {ago(ci[0])}"}
    if ci:
        note = f"last CI check {ago(ci[0])}, more than 14 days ago"
    elif local:
        note = f"checked locally only ({ago(local[0])}); no CI pipeline runs the gate yet"
    else:
        note = "no gate check on record"
    return {"connected": False, "status": "Not connected",
            "plain": "Not enforced: a release can still ship without a GO.", "note": note}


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
