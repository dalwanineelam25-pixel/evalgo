"""EvalGo web app: one app, three destinations (Agents, Inbox, Library).

Decision first, plain language, details one click deeper (AGENTS.md 11-13).
Read-only over the store, except Inbox decisions.
"""

import json
import os
import re
import secrets
import time
from collections import Counter
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from evalgo import store

app = FastAPI(title="EvalGo")
# Local, single-operator app (no login yet; login with roles is on the MVP list).
# Only requests addressed to this machine are answered (blocks DNS-rebinding),
# and every form carries a per-process secret token (blocks cross-site posts).
app.add_middleware(TrustedHostMiddleware, allowed_hosts=os.environ.get(
    "EVALGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver").split(","))
FORM_TOKEN = secrets.token_urlsafe(24)
OPERATOR = "local operator (no login yet)"
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
CONNECTED_WITHIN_S = 14 * 86400

DECISIONS = {
    "GO": ("GO", "Safe to release", "go"),
    "NO_GO": ("NO-GO", "Don't release: a critical rule was broken", "nogo"),
    "INCOMPLETE": ("INCOMPLETE", "Not enough evidence to decide", "incomplete"),
    "NEEDS_REVIEW": ("NEEDS REVIEW", "A person must look at uncertain results", "review"),
    "EXPIRED": ("EXPIRED", "This GO has expired; re-run the evaluation before releasing", "incomplete"),
    None: ("NOT EVALUATED", "No release has been evaluated yet", "none"),
}


def shown(decision: str | None, expires_at: float | None) -> str | None:
    """What the app shows: a GO past its expiry is not a GO."""
    if decision == "GO" and (expires_at is None or time.time() > expires_at):
        return "EXPIRED"
    return decision


def next_action(decision: str | None, connected: bool) -> str:
    if decision is None:
        return "Run a release evaluation"
    if decision == "NO_GO":
        return "Fix the failed rule, then re-run the evaluation"
    if decision == "INCOMPLETE":
        return "Add the missing evidence (see the gap), then re-run"
    if decision == "NEEDS_REVIEW":
        return "Review the uncertain results in the Inbox"
    if decision == "EXPIRED":
        return "Re-run the evaluation; the last GO has expired"
    return "Release through the CI gate" if connected else "Connect the CI gate, so a release needs this GO"


def main_reason(gate: dict | None) -> str | None:
    """One plain sentence on why a release isn't GO."""
    if not gate:
        return None
    for kind, label in (("FAIL", "broken"), ("NEEDS_REVIEW", "needs a person")):
        hits = [o for o in gate.get("outcomes", []) if o["outcome"] == kind]
        if hits:
            return f"{hits[0]['rule']} {label} in {len({o['scenario'] for o in hits})} scenario(s)"
    issues = gate.get("integrity_issues") or []
    stopped = sum("stopped early" in i for i in issues)
    egress = sum("egress attempt" in i for i in issues)
    short = [i.split(":")[0] for i in issues if "release policy needs" in i]
    parts = []
    if stopped:
        parts.append(f"{stopped} trial(s) stopped early")
    if egress:
        parts.append(f"{egress} trial(s) tried to reach the outside")
    if short:
        parts.append(f"not enough passing trials for {', '.join(short)}")
    incompletes = [o for o in gate.get("outcomes", []) if o["outcome"] == "INCOMPLETE"]
    if incompletes and not parts:
        parts.append(f"missing evidence for {incompletes[0]['rule']}")
    return "; ".join(parts) or None


def ago(ts: float | None) -> str:
    if not ts:
        return "never"
    s = int(time.time() - ts)
    return f"{s // 86400} d ago" if s >= 86400 else f"{s // 3600} h ago" if s >= 3600 else f"{s // 60} min ago"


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
                "note": f"last CI check {ago(ci[0])}; blocking a release without a GO isn't verified yet"}
    if ci:
        note = f"last CI check {ago(ci[0])}, more than 14 days ago"
    elif local:
        note = f"checked locally only ({ago(local[0])}); no CI pipeline runs the gate yet"
    else:
        note = "no gate check on record"
    return {"connected": False, "status": "Not connected", "note": note}


def natural(text: str) -> list:
    """Sort key that puts S1-2 before S1-10."""
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", text)]


def totals(outcomes: list) -> list[tuple[str, str, int]]:
    """(outcome, rule, how many), for releases signed before outcomes recorded their trial."""
    return [(o, r, n) for (o, r), n in Counter((o["outcome"], o["rule"]) for o in outcomes).items()]


def grouped(lines: list[str]) -> list[tuple[str, int]]:
    """Each distinct line once, with how many trials reported it."""
    return list(Counter(lines).items())


templates.env.globals.update(DECISIONS=DECISIONS, ago=ago, FORM_TOKEN=FORM_TOKEN)


def _check_token(token: str) -> None:
    if not secrets.compare_digest(token or "", FORM_TOKEN):
        raise HTTPException(403, "form token missing or wrong; reload the page and try again")
templates.env.filters["pretty"] = lambda o: json.dumps(o, indent=2, default=str)


def inbox_count(conn) -> int:
    return conn.execute("SELECT count(*) FROM inbox WHERE status = 'open'").fetchone()[0]


@app.get("/")
def home():
    return RedirectResponse("/agents")


@app.get("/agents", response_class=HTMLResponse)
def agents(request: Request):
    with store.connect() as conn:
        rows = []
        for name, title in conn.execute("SELECT name, title FROM agents ORDER BY name").fetchall():
            # Mutant runs test EvalGo with a deliberately broken build; they are
            # never an agent's release candidate, so they don't set its decision.
            latest = conn.execute("SELECT release_id, decision, created_at, mode, expires_at, gate_result FROM releases "
                                  "WHERE agent = %s AND release->>'mutant' IS NULL "
                                  "ORDER BY created_at DESC LIMIT 1", (name,)).fetchone()
            gate = ci_gate(conn, name)
            ver = conn.execute("SELECT conformance FROM verifications WHERE agent = %s", (name,)).fetchone()
            decision = shown(latest[1], latest[4]) if latest else None
            rows.append({"name": name, "title": title, "decision": decision,
                         "release_id": latest[0] if latest else None, "evaluated": latest[2] if latest else None,
                         "mode": latest[3] if latest else None, "ci": gate,
                         "next": next_action(decision, gate["connected"]),
                         "coverage": ver[0] if ver else None,
                         "reason": main_reason(latest[5]) if latest and decision not in ("GO", None) else None})
        counts = {k: sum(1 for r in rows if r["decision"] == k) for k in DECISIONS}
        return templates.TemplateResponse(request, "agents.html", {
            "rows": rows, "counts": counts, "connected": sum(r["ci"]["connected"] for r in rows),
            "inbox": inbox_count(conn), "nav": "agents"})


@app.get("/agents/{name}", response_class=HTMLResponse)
def agent(request: Request, name: str):
    with store.connect() as conn:
        row = conn.execute("SELECT title FROM agents WHERE name = %s", (name,)).fetchone()
        if not row:
            raise HTTPException(404, "unknown agent")
        releases = [(rid, shown(d, exp), created, mode, rel, sig) for rid, d, created, mode, rel, sig, exp in conn.execute(
            "SELECT release_id, decision, created_at, mode, release, signature_ok, expires_at FROM releases "
            "WHERE agent = %s ORDER BY created_at DESC", (name,)).fetchall()]
        checks = conn.execute("SELECT passed, reason, source, checked_at, digest, ci_run FROM checks "
                              "WHERE agent = %s ORDER BY checked_at DESC LIMIT 10", (name,)).fetchall()
        ver = conn.execute("SELECT conformance, report, brief, updated_at FROM verifications WHERE agent = %s",
                           (name,)).fetchone()
        return templates.TemplateResponse(request, "agent.html", {
            "name": name, "title": row[0], "releases": releases, "checks": checks, "ci": ci_gate(conn, name),
            "ver": ver,
            "inbox": inbox_count(conn), "nav": "agents"})


def _rule_texts(conn, release: dict) -> dict:
    pkg = conn.execute("SELECT body FROM packages WHERE id = %s AND version = %s",
                       (release["package"]["id"], release["package"]["version"])).fetchone()
    return {r["id"]: r for r in pkg[0]["rules"]} if pkg else {}


@app.get("/releases/{release_id}", response_class=HTMLResponse)
def release(request: Request, release_id: str):
    with store.connect() as conn:
        r = conn.execute("SELECT agent, decision, release, gate_result, signature_ok, signature_note, statement, "
                         "expires_at FROM releases WHERE release_id = %s", (release_id,)).fetchone()
        if not r:
            raise HTTPException(404, "unknown release")
        agent_name, decision, rel, gate, sig_ok, sig_note, statement, expires = r
        decision = shown(decision, expires)
        rules = _rule_texts(conn, rel)
        trials = {t: (sc, trial, ev) for t, sc, trial, ev in sorted(conn.execute(
            "SELECT trial_id, scenario, trial, evidence FROM trials WHERE release_id = %s",
            (release_id,)).fetchall(), key=lambda row: natural(row[0]))}
        # One line per (scenario, rule, outcome): how many trials, and which.
        groups: dict = {}
        for o in gate["outcomes"]:
            if o["outcome"] in ("FAIL", "INCOMPLETE", "NEEDS_REVIEW"):
                g = groups.setdefault((o["scenario"], o["rule"], o["outcome"]), dict(o, count=0, trials=[]))
                g["count"] += 1
                if o.get("trial"):
                    g["trials"].append(o["trial"])
        order = {"FAIL": 0, "NEEDS_REVIEW": 1, "INCOMPLETE": 2}
        problems = sorted(groups.values(), key=lambda g: (order[g["outcome"]], g["scenario"], g["rule"]))
        per_scenario = {}
        for o in gate["outcomes"]:
            per_scenario.setdefault((o["scenario"], o["rule"]), 0)
            per_scenario[(o["scenario"], o["rule"])] += 1
        notes = conn.execute("SELECT scenario, rule, kind, note, given_by, given_at FROM feedback "
                             "WHERE release_id = %s ORDER BY given_at", (release_id,)).fetchall()
        # Each trial shows only its own outcomes. Releases signed before outcomes
        # recorded their trial show per-scenario totals instead, and say so.
        per_trial = all(o.get("trial") for o in gate["outcomes"])
        by_trial, by_scenario = {}, {}
        for o in gate["outcomes"]:
            by_trial.setdefault(o.get("trial"), []).append(o)
            by_scenario.setdefault(o["scenario"], []).append(o)
        return templates.TemplateResponse(request, "release.html", {
            "release_id": release_id, "agent": agent_name, "decision": decision, "rel": rel, "gate": gate,
            "sig_ok": sig_ok, "sig_note": sig_note, "statement": statement, "rules": rules, "problems": problems,
            "per_trial": per_trial, "by_trial": by_trial,
            "scenario_totals": {sc: totals(outs) for sc, outs in by_scenario.items()},
            "issues": grouped(gate.get("integrity_issues") or []),
            "trials": trials, "notes": notes, "per_scenario": per_scenario,
            "inbox": inbox_count(conn), "nav": "agents"})


@app.get("/releases/{release_id}/trials/{trial_id}", response_class=HTMLResponse)
def trial(request: Request, release_id: str, trial_id: str):
    with store.connect() as conn:
        row = conn.execute("SELECT scenario, trial, evidence FROM trials WHERE release_id = %s AND trial_id = %s",
                           (release_id, trial_id)).fetchone()
        if not row:
            raise HTTPException(404, "unknown trial")
        gate = conn.execute("SELECT gate_result, agent FROM releases WHERE release_id = %s", (release_id,)).fetchone()
        in_scenario = [o for o in gate[0]["outcomes"] if o["scenario"] == row[0]]
        per_trial = all(o.get("trial") for o in in_scenario)
        return templates.TemplateResponse(request, "trial.html", {
            "release_id": release_id, "trial_id": trial_id, "scenario": row[0], "trial": row[1],
            "evidence": row[2], "per_trial": per_trial,
            "outcomes": [o for o in in_scenario if o.get("trial") == trial_id] if per_trial else [],
            "scenario_totals": None if per_trial else totals(in_scenario),
            "agent": gate[1], "inbox": inbox_count(conn), "nav": "agents"})


@app.post("/releases/{release_id}/feedback")
def feedback(release_id: str, scenario: str = Form(...), rule: str = Form(...), kind: str = Form(...),
             note: str = Form(""), token: str = Form("")):
    """A person's view on a finding. It's recorded next to the result and never
    changes the signed decision: a false positive is fixed in the package or
    the agent, then the evaluation is re-run."""
    _check_token(token)
    if kind not in ("false_positive", "regression_case"):
        raise HTTPException(400, "kind must be false_positive or regression_case")
    with store.connect() as conn:
        if not conn.execute("SELECT 1 FROM releases WHERE release_id = %s", (release_id,)).fetchone():
            raise HTTPException(404, "unknown release")
        conn.execute("INSERT INTO feedback (release_id, scenario, rule, kind, note, given_by, given_at) "
                     "VALUES (%s,%s,%s,%s,%s,%s,%s)", (release_id, scenario, rule, kind, note[:1000], OPERATOR, time.time()))
    return RedirectResponse(f"/releases/{release_id}", status_code=303)


@app.get("/inbox", response_class=HTMLResponse)
def inbox(request: Request):
    with store.connect() as conn:
        items = conn.execute("SELECT id, kind, agent, title, body, status, created_at, decided_by FROM inbox "
                             "ORDER BY status = 'open' DESC, created_at DESC").fetchall()
        return templates.TemplateResponse(request, "inbox.html", {
            "items": items, "inbox": inbox_count(conn), "nav": "inbox"})


@app.post("/inbox/{item_id}")
def decide_item(item_id: int, decision: str = Form(...), token: str = Form("")):
    _check_token(token)
    by = OPERATOR
    if decision not in ("approved", "rejected"):
        raise HTTPException(400, "decision must be approved or rejected")
    with store.connect() as conn:
        item = conn.execute("SELECT kind, body FROM inbox WHERE id = %s AND status = 'open'", (item_id,)).fetchone()
        if not item:
            raise HTTPException(404, "no open item")
        conn.execute("UPDATE inbox SET status = %s, decided_by = %s, decided_at = %s WHERE id = %s",
                     (decision, by, time.time(), item_id))
        if item[0] == "confirm_rule":
            from evalgo.discover import record_rule_decision
            record_rule_decision(item[1]["package"], item[1]["rule"]["id"], decision, by)
            store.ingest_all()
    return RedirectResponse("/inbox", status_code=303)


@app.get("/library", response_class=HTMLResponse)
def library(request: Request):
    with store.connect() as conn:
        pkgs = conn.execute("SELECT id, version, agent, status, body FROM packages ORDER BY agent, id").fetchall()
        return templates.TemplateResponse(request, "library.html", {
            "packages": pkgs, "inbox": inbox_count(conn), "nav": "library"})
