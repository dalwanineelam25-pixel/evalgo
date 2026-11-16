"""Is a GO still a GO? One answer for every screen (the owner's rule, 16 Nov 2026).

A signed GO is the record of one run, and it is never rewritten. What the app shows as an
agent's current decision is that GO only while it still matches everything a release depends on:

1. The organisation's required standards are adopted (decision 012). If not: NOT CLEARED.
2. The agent's code, its approved rules, its golden test conversations and the configured model are
   exactly the ones the GO was decided with. If any changed: RE-EVALUATION REQUIRED.
3. No newer full real-model run of the same inputs came out otherwise (decision 011). If one did: NOT CLEARED.
4. EvalGo's own gate accepts it for that code (`github_gate.judge`, the check behind the GitHub check,
   the gate API and the pre-push hook). If not: NOT CLEARED.

Anything EvalGo can't read counts as changed (fail closed).

Known limit: an agent connected from the app is compared by commit, because the app doesn't hold its
repository. The gate itself always checks the exact code tree.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass

AGAIN = "Run evaluation again."
# The model real-model runs use now: the owner's rule (14 Nov), gemini-2.5-flash-lite only. The sandbox
# enforces it as boundary.sandbox.LIVE_MODEL, which isn't installed with the app or the gate service, so
# it is kept here too, and tests/test_readiness.py checks that the two are the same.
LIVE_MODEL = "gemini-2.5-flash-lite"


@dataclass(frozen=True)
class Readiness:
    code: str                 # "REEVALUATE" or "NOT_CLEARED"
    why: str                  # standards | code | no_code | rules | golden | model | newer_run | gate | unknown
    reason: str               # one plain line for the screen
    newer: str | None = None  # the newer run that decides, for "Open result"


def _reevaluate(why: str, reason: str) -> Readiness:
    return Readiness("REEVALUATE", why, reason)


def live_model() -> str:
    """The model real-model runs use now. A GO decided with another one doesn't count."""
    return LIVE_MODEL


def current_code(profile) -> tuple[str | None, str | None]:
    """(commit, tree) of the version EvalGo would evaluate now. An agent connected from the app has
    only its commit here (its repository isn't in the app); a lab agent has both."""
    if profile.extra.get("connected"):
        return profile.ref or None, None
    r = subprocess.run(["git", "-C", str(profile.source_repo), "rev-parse", "--verify", "--quiet",
                        f"{profile.ref}^{{commit}}"], capture_output=True, text=True)
    commit = r.stdout.strip() if r.returncode == 0 else None
    return commit, (profile.source_tree(commit) if commit else None)


def superseded(conn, agent: str, release_id: str, st: dict | None = None) -> tuple[str | None, str] | None:
    """Decision 011: (the newer run, the gate's reason) if a newer full real-model run of the same code,
    rules and golden set came out anything but GO; None if this GO still decides. Fails closed."""
    import json

    from evalgo import newest, store
    try:
        st = st or conn.execute("SELECT statement FROM releases WHERE release_id = %s", (release_id,)).fetchone()[0]
        code = {k: next((s["digest"][k] for s in st["subject"] if s["digest"].get(k)), None) for k in ("gitTree", "sha256")}
        rows = conn.execute(
            "SELECT release_id FROM releases WHERE agent = %s AND (statement->'subject' @> %s::jsonb "
            "OR statement->'subject' @> %s::jsonb)",
            (agent, *(json.dumps([{"digest": {k: val}}]) for k, val in code.items()))).fetchall()
        inputs = st["predicate"].get("inputs") or {}
        s = newest.standing([store.RELEASES / agent / r for (r,) in rows], tree=code["gitTree"], digest=code["sha256"],
                            rules=inputs.get("package_sha256"), scenarios=inputs.get("scenarios"))
    except newest.Unclear as e:
        return None, f"Nothing passes until this is sorted out: {e}."
    except Exception:  # noqa: BLE001
        return None, "EvalGo couldn't check for newer runs of this code, so this GO can't be trusted."
    if s is None or s.decides.name == release_id or s.decision == "GO":
        return None
    return s.decides.name, newest.superseded(s, "")


def check(conn, agent: str, release_id: str) -> Readiness | None:
    """Why this signed GO doesn't clear a release now, or None if it does. Only a GO is checked;
    every other decision is shown as it was signed."""
    from evalgo import agents, github_gate
    row = conn.execute("SELECT decision, statement, release FROM releases WHERE release_id = %s", (release_id,)).fetchone()
    if not row or row[0] != "GO":
        return None
    st, rel = row[1], row[2] or {}
    try:
        if (problem := agents.standards_problem(agent)):
            return Readiness("NOT_CLEARED", "standards", problem)
    except Exception:  # noqa: BLE001
        return Readiness("NOT_CLEARED", "standards", "EvalGo couldn't check the required standards, so this GO can't be trusted.")
    profile = agents.AGENTS.get(agent)
    if profile is None:
        return _reevaluate("unknown", f"EvalGo doesn't know this agent's current version. {AGAIN}")
    try:
        inputs = (st.get("predicate") or {}).get("inputs") or {}
        go_tree = next((s["digest"]["gitTree"] for s in st.get("subject", []) if s["digest"].get("gitTree")), None)
        commit, tree = current_code(profile)
        rules, golden = agents.rules_digest(agent), agents.golden_digests(agent)
    except Exception:  # noqa: BLE001
        return _reevaluate("unknown", f"EvalGo couldn't compare this GO with the agent as it is now. {AGAIN}")
    if commit is None:
        return _reevaluate("unknown", f"EvalGo can't read the agent's current code, so it can't confirm this GO covers it. {AGAIN}")
    if go_tree is None:
        return _reevaluate("no_code", f"Previous GO doesn't name the code it approved. {AGAIN}")
    if (go_tree != tree) if tree else (rel.get("source_commit") != commit):
        return _reevaluate("code", f"Previous GO was for older code. {AGAIN}")
    if rules is None or golden is None:
        return _reevaluate("unknown", f"EvalGo can't read the agent's approved rules or test conversations. {AGAIN}")
    if inputs.get("package_sha256") != rules:
        return _reevaluate("rules", f"Previous GO used older rules. {AGAIN}")
    if inputs.get("scenarios") != golden:
        return _reevaluate("golden", f"Previous GO used older test conversations. {AGAIN}")
    if inputs.get("model") != live_model():
        return _reevaluate("model", f"Previous GO used another model ({inputs.get('model') or 'not recorded'}). {AGAIN}")
    if (newer := superseded(conn, agent, release_id, st)):
        return Readiness("NOT_CLEARED", "newer_run", newer[1], newer[0])
    ok, why, _ = github_gate.judge(conn, agent, go_tree, rules)
    if not ok:
        return Readiness("NOT_CLEARED", "gate", why)
    return None


NEXT_STEP = {
    "standards": "Adopt the required standards, then re-run",
    "newer_run": "Fix the agent, then re-run",
    "rules": "Re-run: the rules changed since the GO",
    "golden": "Re-run: the test conversations changed since the GO",
    "model": "Re-run: the model changed since the GO",
    "code": "Re-run: the code changed since the GO",
    "no_code": "Re-run: the GO doesn't name its code",
    "gate": "Re-run: the gate doesn't accept this GO",
    "unknown": "Re-run: EvalGo can't confirm the GO still holds",
}
