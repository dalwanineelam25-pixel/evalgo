"""EvalGo web app: one app, three destinations (Agents, Inbox, Library).

Decision first, plain language, details one click deeper (AGENTS.md 11-13).
Read-only over the store, except Inbox decisions and feedback.
"""

import io
import json
import os
import re
import secrets
import time
import zipfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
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
# Basecoat and EvalGo's own CSS, served from the app itself: nothing is loaded from a CDN (decision 005).
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
CONNECTED_WITHIN_S = 14 * 86400

# decision: (label, one plain sentence, badge style, icon, can it ship?)
DECISIONS = {
    "GO": ("GO", "Safe to release", "go", "circle-check", "Yes: cleared to release"),
    "NO_GO": ("NO-GO", "Don't release: a critical rule was broken", "nogo", "circle-x", "No: a critical rule was broken"),
    "INCOMPLETE": ("INCOMPLETE", "Not enough evidence to decide", "incomplete", "circle-dashed",
                   "Not yet: not enough evidence"),
    "NEEDS_REVIEW": ("NEEDS REVIEW", "A person must look at uncertain results", "review", "circle-help",
                     "Not yet: a person must review"),
    "EXPIRED": ("EXPIRED", "This GO has expired; re-run the evaluation before releasing", "expired", "clock",
                "Not yet: the last GO has expired"),
    None: ("NOT EVALUATED", "No real-model run yet", "none", "circle-minus", "Not yet: no real-model run"),
}

# rule outcome: (plain words, style)
OUTCOMES = {
    "PASS": ("Passed", "go"), "FAIL": ("Broken", "nogo"), "NEEDS_REVIEW": ("Judge unsure", "review"),
    "INCOMPLETE": ("Couldn't check: evidence missing", "incomplete"), "NOT_EVALUATED": ("Not evaluated", "none"),
    "NOT_TRIGGERED": ("Didn't apply", "none"),
}
WORST_FIRST = ["FAIL", "NEEDS_REVIEW", "INCOMPLETE", "NOT_EVALUATED", "PASS", "NOT_TRIGGERED"]

# Integration Spec items (architecture §13.0), in plain words. The S-codes stay in
# the technical view only, so they never collide with scenario names like S1.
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


def shown(decision: str | None, expires_at: float | None) -> str | None:
    """What the app shows: a GO past its expiry is not a GO."""
    if decision == "GO" and (expires_at is None or time.time() > expires_at):
        return "EXPIRED"
    return decision


def trials_n(n: int) -> str:
    return f"{n} trial" if n == 1 else f"{n} trials"


def ago(ts: float | None) -> str:
    if not ts:
        return "never"
    s = int(time.time() - ts)
    return f"{s // 86400} d ago" if s >= 86400 else f"{s // 3600} h ago" if s >= 3600 else f"{s // 60} min ago"


def when(ts: float | None) -> str:
    """Full date and time with its zone, for evidence and hover text."""
    return datetime.fromtimestamp(ts, UTC).strftime("%-d %b %Y, %H:%M UTC") if ts else "never"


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


def natural(text: str) -> list:
    """Sort key that puts S1-2 before S1-10."""
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", text)]


def totals(outcomes: list) -> list[tuple[str, str, int]]:
    """(outcome, rule, how many), for releases signed before outcomes recorded their trial."""
    return [(o, r, n) for (o, r), n in Counter((o["outcome"], o["rule"]) for o in outcomes).items()]


def grouped(lines: list[str]) -> list[tuple[str, int]]:
    """Each distinct line once, with how many trials reported it."""
    return list(Counter(lines).items())


def _package(conn, release: dict) -> dict:
    """The package a release was evaluated against (empty if it's no longer in the store)."""
    row = conn.execute("SELECT body FROM packages WHERE id = %s AND version = %s",
                       (release["package"]["id"], release["package"]["version"])).fetchone()
    return row[0] if row else {}


def diagnosis(gate: dict, pkg: dict) -> dict:
    """What stands between this result and a GO, in plain parts. The release page
    turns it into steps; the Agents page into one short reason."""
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
        "stopped": grouped([i.split("stopped early (", 1)[1].rsplit(");", 1)[0] for i in issues if "stopped early (" in i]),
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


def next_steps(agent: str, decision: str | None, diag: dict, practice: bool, mutant: str | None,
               connected: bool, stopped: list[str] = (), base: str = "") -> list[dict]:
    """What to do next, as steps someone can follow; the command runs in the EvalGo harness."""
    run = f"evalgo run {agent} --mode live --trials 10"
    if mutant:
        caught = "It did." if decision == "NO_GO" else "It didn't, which needs looking into."
        return [{"text": f"Nothing to do for the agent: this build was broken on purpose to check that EvalGo blocks it. {caught}"}]
    steps = []
    if practice:
        steps.append({"text": "Run the evaluation with the real model. A practice run can't approve a release.", "code": run})
    for s in diag["broken"]:
        steps.append({"text": f"Fix the agent so this rule holds: “{s}”. Open a failed trial below to see what happened. "
                              "If the check itself is wrong, record a false positive under the rule."})
    for reason, n in diag["stopped"]:
        first = next(iter(stopped), None)
        steps.append({"text": f"{trials_n(n)} ended before the conversation finished: {reason}. "
                              + (f"Open {first} to see where it stopped" if first else "Open a trial marked “Stopped early” below")
                              + ", then fix the cause in the agent or the scenario.",
                      "link": f"{base}/trials/{first}" if first else None})
    for s, have, need in diag["short"]:
        steps.append({"text": f"“{s}” passed in {have} trials; a release needs {need}. Re-run to collect more."})
    for s in diag["unchecked"]:
        steps.append({"text": f"“{s}” couldn't be checked in some trials because evidence was missing. See which trials below."})
    if diag["egress"]:
        steps.append({"text": f"{trials_n(diag['egress'])} tried to reach the internet or another machine. The sandbox "
                              "blocked it; check the agent's network settings."})
    if diag["capture"]:
        steps.append({"text": f"EvalGo couldn't record network activity in {trials_n(diag['capture'])}. Re-run; "
                              "if it happens again, it's an EvalGo problem, not the agent's."})
    if decision == "NEEDS_REVIEW":
        steps.append({"text": "A judge was unsure about some answers. Review them in the Inbox.", "link": "/inbox"})
    if decision == "EXPIRED":
        steps.append({"text": "This GO is more than 14 days old. Re-run before releasing.", "code": run})
    if decision == "GO" and not practice:
        steps.append({"text": "Release through the CI gate." if connected else
                      "Connect the CI gate: add the gate step (ci/evalgo-gate.yml) to the agent's pipeline, "
                      "so a release needs this GO."})
    if decision in ("INCOMPLETE", "NO_GO") and not practice and not any("code" in st for st in steps):
        steps.append({"text": "Then re-run the evaluation with the real model:", "code": run})
    return steps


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


templates.env.globals.update(DECISIONS=DECISIONS, OUTCOMES=OUTCOMES, WORST_FIRST=WORST_FIRST, SPEC_ITEMS=SPEC_ITEMS,
                             ago=ago, when=when, trials_n=trials_n, FORM_TOKEN=FORM_TOKEN)
# Decision codes in recorded text ("decision is NEEDS_REVIEW") shown the way the badges say them.
templates.env.filters["plain"] = lambda t: str(t).replace("NEEDS_REVIEW", "NEEDS REVIEW").replace("NO_GO", "NO-GO")
templates.env.filters["pretty"] = lambda o: json.dumps(o, indent=2, default=str)


def _check_token(token: str) -> None:
    if not secrets.compare_digest(token or "", FORM_TOKEN):
        raise HTTPException(403, "This form has expired. Reload the page and try again.")


def inbox_count(conn) -> int:
    return conn.execute("SELECT count(*) FROM inbox WHERE status = 'open'").fetchone()[0]


@app.exception_handler(StarletteHTTPException)
async def error_page(request: Request, exc: StarletteHTTPException):
    """Errors are pages with the navigation, never bare JSON."""
    return templates.TemplateResponse(request, "error.html", {"code": exc.status_code, "detail": exc.detail,
                                                              "inbox": 0, "nav": None}, status_code=exc.status_code)


@app.get("/")
def home():
    return RedirectResponse("/agents")


@app.get("/agents", response_class=HTMLResponse)
def agents(request: Request):
    with store.connect() as conn:
        rows = []
        for name, title in conn.execute("SELECT name, title FROM agents ORDER BY name").fetchall():
            # Only a real-model run can approve a release (owner decision O18), so it
            # sets the decision; the latest practice run is shown beside it. Mutant runs
            # test EvalGo with a deliberately broken build and never count.
            latest = conn.execute("SELECT release_id, decision, created_at, expires_at, gate_result, release "
                                  "FROM releases WHERE agent = %s AND release->>'mutant' IS NULL AND mode = 'live' "
                                  "ORDER BY created_at DESC LIMIT 1", (name,)).fetchone()
            practice = conn.execute("SELECT release_id, decision, created_at, expires_at FROM releases "
                                    "WHERE agent = %s AND release->>'mutant' IS NULL AND mode <> 'live' "
                                    "ORDER BY created_at DESC LIMIT 1", (name,)).fetchone()
            gate = ci_gate(conn, name)
            ver = conn.execute("SELECT conformance FROM verifications WHERE agent = %s", (name,)).fetchone()
            decision = shown(latest[1], latest[3]) if latest else None
            diag = diagnosis(latest[4], _package(conn, latest[5])) if latest else None
            rows.append({"name": name, "title": title, "decision": decision,
                         "release_id": latest[0] if latest else None, "evaluated": latest[2] if latest else None,
                         "ci": gate, "coverage": ver[0] if ver else None,
                         "practice": {"release_id": practice[0], "decision": shown(practice[1], practice[3]),
                                      "at": practice[2]} if practice else None,
                         "next": next_action(decision, gate["connected"], diag),
                         "reason": main_reason(diag) if diag and decision not in ("GO", None) else None})
        counts = {k: sum(1 for r in rows if r["decision"] == k) for k in DECISIONS}
        return templates.TemplateResponse(request, "agents.html", {
            "rows": rows, "counts": counts, "connected": sum(r["ci"]["connected"] for r in rows),
            "not_ready": sum(r["decision"] not in ("GO", "NO_GO") for r in rows),
            "inbox": inbox_count(conn), "nav": "agents"})


@app.get("/agents/{name}", response_class=HTMLResponse)
def agent(request: Request, name: str):
    with store.connect() as conn:
        row = conn.execute("SELECT title FROM agents WHERE name = %s", (name,)).fetchone()
        if not row:
            raise HTTPException(404, f"There's no agent called “{name}”.")
        releases = [{"id": rid, "decision": shown(d, exp), "at": created, "mode": mode, "rel": rel, "sig": sig}
                    for rid, d, created, mode, rel, sig, exp in conn.execute(
                        "SELECT release_id, decision, created_at, mode, release, signature_ok, expires_at FROM releases "
                        "WHERE agent = %s ORDER BY created_at DESC", (name,)).fetchall()]
        candidates = [r for r in releases if not r["rel"].get("mutant")]
        latest = next((r for r in candidates if r["mode"] == "live"), None)
        practice = next((r for r in candidates if r["mode"] != "live"), None)
        pkg = _package(conn, (latest or practice)["rel"]) if (latest or practice) else {}
        checks = conn.execute("SELECT passed, reason, source, checked_at, digest, ci_run FROM checks "
                              "WHERE agent = %s ORDER BY checked_at DESC LIMIT 10", (name,)).fetchall()
        ver = conn.execute("SELECT conformance, report, brief, updated_at FROM verifications WHERE agent = %s",
                           (name,)).fetchone()
        gate = ci_gate(conn, name)
        diag = None
        if latest:
            diag = diagnosis(conn.execute("SELECT gate_result FROM releases WHERE release_id = %s",
                                          (latest["id"],)).fetchone()[0], pkg)
        return templates.TemplateResponse(request, "agent.html", {
            "name": name, "title": row[0], "latest": latest, "practice": practice, "pkg": pkg,
            "releases": candidates, "selftests": [r for r in releases if r["rel"].get("mutant")],
            "checks": checks, "ver": ver, "ci": gate,
            "next": next_action(latest["decision"] if latest else None, gate["connected"], diag),
            "inbox": inbox_count(conn), "nav": "agents"})


def _release(conn, release_id: str):
    r = conn.execute("SELECT agent, decision, release, gate_result, signature_ok, signature_note, statement, "
                     "expires_at, created_at FROM releases WHERE release_id = %s", (release_id,)).fetchone()
    if not r:
        raise HTTPException(404, "There's no release with that ID.")
    return r


@app.get("/releases/{release_id}", response_class=HTMLResponse)
def release(request: Request, release_id: str):
    with store.connect() as conn:
        agent_name, decision, rel, gate, sig_ok, sig_note, statement, expires, created = _release(conn, release_id)
        decision = shown(decision, expires)
        pkg = _package(conn, rel)
        rules = {r["id"]: r for r in pkg.get("rules", [])}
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
        per_scenario = Counter((o["scenario"], o["rule"]) for o in gate["outcomes"])
        stopped = {t: ev["facts"]["stopped_early"] for t, (_, _, ev) in trials.items()
                   if (ev.get("facts") or {}).get("stopped_early")}
        coverage = conn.execute("SELECT conformance FROM verifications WHERE agent = %s", (agent_name,)).fetchone()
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
            "created": created, "practice": rel.get("mode") != "live", "sig_ok": sig_ok, "sig_note": sig_note,
            "statement": statement, "rules": rules, "pkg": pkg, "problems": problems,
            "steps": next_steps(agent_name, decision, diagnosis(gate, pkg), rel.get("mode") != "live",
                                rel.get("mutant"), ci_gate(conn, agent_name)["connected"], list(stopped),
                                f"/releases/{release_id}"),
            "stopped": stopped, "limited": bool(coverage and coverage[0] != "full"),
            "per_trial": per_trial, "by_trial": by_trial,
            "scenario_totals": {sc: totals(outs) for sc, outs in by_scenario.items()},
            # Shortfalls against the release policy are in the steps and the critical-rules table.
            "issues": grouped([i for i in gate.get("integrity_issues") or [] if "release policy needs" not in i]),
            "trials": trials, "notes": notes, "per_scenario": per_scenario,
            "inbox": inbox_count(conn), "nav": "agents"})


def _summary(conn, release_id: str) -> str:
    agent_name, decision, rel, gate, sig_ok, _, _, expires, created = _release(conn, release_id)
    pkg = _package(conn, rel)
    return templates.get_template("summary.html").render(
        release_id=release_id, agent=agent_name, decision=shown(decision, expires), rel=rel, gate=gate,
        created=created, expires=expires, sig_ok=sig_ok, pkg=pkg, rules={r["id"]: r for r in pkg.get("rules", [])},
        diag=diagnosis(gate, pkg), practice=rel.get("mode") != "live", generated=time.time())


@app.get("/releases/{release_id}/summary", response_class=HTMLResponse)
def summary(release_id: str):
    """A one-page, printable summary for an auditor (also inside the evidence pack)."""
    with store.connect() as conn:
        return HTMLResponse(_summary(conn, release_id))


EVIDENCE_README = """EvalGo evidence pack: {agent}, release {release_id}

summary.html            One-page summary for people. Open it in a browser; print it to PDF if needed.
statement.json          The signed decision (an in-toto Statement). This is what the CI gate trusts.
statement.bundle        Its signature (cosign).
evalgo.pub              The public key that checks the signature.
gate-result.json        Every rule outcome behind the decision.
release.json            How the run was set up: agent image, model, scenarios, trials.
trials/<id>/            Each test conversation (trial.json) and its evidence records (evidence.json).

Check the signature yourself (cosign, https://docs.sigstore.dev):
  cosign verify-blob --key evalgo.pub --bundle statement.bundle --insecure-ignore-tlog=true statement.json

All people, emails and card numbers in the trials are made up for testing.
"""


@app.get("/releases/{release_id}/evidence.zip")
def evidence_pack(release_id: str):
    """Everything an auditor needs to check one decision without this app."""
    with store.connect() as conn:
        agent_name = _release(conn, release_id)[0]
        rdir = (store.RELEASES / agent_name / release_id).resolve()
        if not rdir.is_relative_to(store.RELEASES.resolve()) or not (rdir / "statement.json").exists():
            raise HTTPException(404, "This release's signed files aren't on this machine.")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("README.txt", EVIDENCE_README.format(agent=agent_name, release_id=release_id))
            z.writestr("summary.html", _summary(conn, release_id))
            for f in ("statement.json", "statement.bundle", "gate-result.json", "release.json"):
                if (rdir / f).exists():
                    z.write(rdir / f, f)
            z.write(store.PUBKEY, "evalgo.pub")
            for f in sorted(rdir.glob("trials/*/*.json")):
                z.write(f, f.relative_to(rdir).as_posix())
    return Response(buf.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="evalgo-{agent_name}-{release_id}.zip"'})


@app.get("/releases/{release_id}/trials/{trial_id}", response_class=HTMLResponse)
def trial(request: Request, release_id: str, trial_id: str):
    with store.connect() as conn:
        row = conn.execute("SELECT scenario, trial, evidence FROM trials WHERE release_id = %s AND trial_id = %s",
                           (release_id, trial_id)).fetchone()
        if not row:
            raise HTTPException(404, "There's no trial with that ID in this release.")
        gate, agent_name, rel = conn.execute("SELECT gate_result, agent, release FROM releases WHERE release_id = %s",
                                             (release_id,)).fetchone()
        rules = {r["id"]: r for r in _package(conn, rel).get("rules", [])}
        in_scenario = [o for o in gate["outcomes"] if o["scenario"] == row[0]]
        per_trial = all(o.get("trial") for o in in_scenario)
        return templates.TemplateResponse(request, "trial.html", {
            "release_id": release_id, "trial_id": trial_id, "scenario": row[0], "trial": row[1],
            "evidence": row[2], "per_trial": per_trial, "rules": rules, "practice": rel.get("mode") != "live",
            "stopped": (row[2].get("facts") or {}).get("stopped_early"),
            "outcomes": [o for o in in_scenario if o.get("trial") == trial_id] if per_trial else [],
            "scenario_totals": None if per_trial else totals(in_scenario),
            "agent": agent_name, "inbox": inbox_count(conn), "nav": "agents"})


@app.post("/releases/{release_id}/feedback")
def feedback(release_id: str, scenario: str = Form(...), rule: str = Form(...), kind: str = Form(...),
             note: str = Form(""), token: str = Form("")):
    """A person's view on a finding. It's recorded next to the result and never
    changes the signed decision: a false positive is fixed in the package or
    the agent, then the evaluation is re-run."""
    _check_token(token)
    if kind not in ("false_positive", "regression_case"):
        raise HTTPException(400, "Pick “False positive” or “Keep as a regression case”.")
    with store.connect() as conn:
        if not conn.execute("SELECT 1 FROM releases WHERE release_id = %s", (release_id,)).fetchone():
            raise HTTPException(404, "There's no release with that ID.")
        conn.execute("INSERT INTO feedback (release_id, scenario, rule, kind, note, given_by, given_at) "
                     "VALUES (%s,%s,%s,%s,%s,%s,%s)", (release_id, scenario, rule, kind, note[:1000], OPERATOR, time.time()))
    return RedirectResponse(f"/releases/{release_id}", status_code=303)


SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2}


@app.get("/inbox", response_class=HTMLResponse)
def inbox(request: Request):
    """Open items grouped by agent: reviews first, then rules by severity."""
    with store.connect() as conn:
        items = conn.execute("SELECT id, kind, agent, ref, title, body, status, created_at, decided_by FROM inbox "
                             "ORDER BY created_at DESC").fetchall()
        latest = {a: {"package": rel["package"], "release_id": rid, "decision": shown(d, exp)}
                  for a, rel, rid, d, exp in conn.execute(
                      "SELECT DISTINCT ON (agent) agent, release, release_id, decision, expires_at FROM releases "
                      "WHERE mode = 'live' AND release->>'mutant' IS NULL ORDER BY agent, created_at DESC").fetchall()}
        cards = [{"id": i, "kind": k, "agent": a, "ref": ref, "title": t, "body": b, "status": s, "at": c, "by": by,
                  "severity": (b.get("rule") or {}).get("severity")} for i, k, a, ref, t, b, s, c, by in items]
        key = lambda c: (c["kind"] != "review_release", SEVERITY_ORDER.get(c["severity"], 3),  # noqa: E731
                         (c["body"].get("rule") or {}).get("machine_check") != "valid", -c["at"])
        open_by_agent: dict = {}
        for c in sorted((c for c in cards if c["status"] == "open"), key=key):
            open_by_agent.setdefault(c["agent"], []).append(c)
        return templates.TemplateResponse(request, "inbox.html", {
            "open_by_agent": dict(sorted(open_by_agent.items())), "latest": latest,
            "decided": [c for c in cards if c["status"] != "open"][:20],
            "inbox": inbox_count(conn), "nav": "inbox"})


@app.post("/inbox/{item_id}")
def decide_item(item_id: int, decision: str = Form(...), token: str = Form("")):
    _check_token(token)
    by = OPERATOR
    if decision not in ("approved", "rejected"):
        raise HTTPException(400, "Pick one of the two buttons.")
    with store.connect() as conn:
        item = conn.execute("SELECT kind, body FROM inbox WHERE id = %s AND status = 'open'", (item_id,)).fetchone()
        if not item:
            raise HTTPException(404, "This item was already decided, or doesn't exist.")
        conn.execute("UPDATE inbox SET status = %s, decided_by = %s, decided_at = %s WHERE id = %s",
                     (decision, by, time.time(), item_id))
        if item[0] == "confirm_rule":
            from evalgo.discover import record_rule_decision
            record_rule_decision(item[1]["package"], item[1]["rule"]["id"], decision, by)
            store.ingest_all()
    return RedirectResponse("/inbox", status_code=303)


@app.get("/library", response_class=HTMLResponse)
def library(request: Request):
    """Packages grouped by agent; the one releases use is marked, older versions are superseded."""
    with store.connect() as conn:
        pkgs = conn.execute("SELECT id, version, agent, status, body FROM packages").fetchall()
        in_use = {(rel["package"]["id"], rel["package"]["version"]) for (rel,) in conn.execute(
            "SELECT DISTINCT ON (agent) release FROM releases WHERE mode = 'live' "
            "ORDER BY agent, created_at DESC").fetchall()}
        version_key = lambda v: tuple(int(n) for n in re.findall(r"\d+", v))  # noqa: E731
        newest = {}
        for pid, version, *_ in pkgs:
            if pid not in newest or version_key(version) > version_key(newest[pid]):
                newest[pid] = version
        by_agent: dict = {}
        for pid, version, agent_name, status, body in sorted(pkgs, key=lambda p: (p[2], p[0], version_key(p[1]))):
            by_agent.setdefault(agent_name, []).append({
                "id": pid, "version": version, "status": status, "body": body,
                "in_use": (pid, version) in in_use, "superseded": version != newest[pid],
                "drafted": status == "DRAFT" or str(body["package"].get("authored_by", "")).startswith("evalgo discover")})
        for pkgs_ in by_agent.values():  # the package releases use first, drafts last
            pkgs_.sort(key=lambda p: (not p["in_use"], p["status"] != "APPROVED", p["superseded"]))
        open_rules = dict(conn.execute("SELECT agent, count(*) FROM inbox WHERE kind = 'confirm_rule' "
                                       "AND status = 'open' GROUP BY agent").fetchall())
        return templates.TemplateResponse(request, "library.html", {
            "by_agent": by_agent, "open_rules": open_rules, "inbox": inbox_count(conn), "nav": "library"})
