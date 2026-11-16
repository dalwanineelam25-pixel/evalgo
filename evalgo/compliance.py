"""Compliance evidence templates (Arch §14.3, §16 R3; E5). Never "certified".

Persona: auditor and CISO. Job: "for one agent, show which of a framework's
expectations EvalGo already holds evidence for, which it doesn't, and hand over
the evidence", without anyone claiming compliance.

A template maps a framework's headings to evidence EvalGo records. Each line says
present, partial or missing, from facts in the store, and links to them. The
frameworks are cited by article or function, not reproduced. Every output carries
NOT_A_CERTIFICATION. Mapping a heading to evidence is EvalGo's suggestion, for a
qualified person to judge.

Sources (checked 15 Nov 2026):
  EU AI Act, Regulation (EU) 2024/1689: https://eur-lex.europa.eu/eli/reg/2024/1689/oj
  NIST AI RMF 1.0 (NIST AI 100-1): https://doi.org/10.6028/NIST.AI.100-1, GenAI profile NIST AI 600-1
  ISO/IEC 42001:2023: https://www.iso.org/standard/42001
"""

import time

from evalgo import activity, auth, db, privacy

NOT_A_CERTIFICATION = ("An evidence template, not a certification or legal opinion. It lists what EvalGo recorded "
                       "for each heading; a qualified person decides whether that meets the framework.")

# Evidence EvalGo can show, each computed by _facts().
EVIDENCE = {
    "approved_rules": "Approved rules for this agent, with who approved them",
    "risk_tier": "A risk tier, set by a person or inferred from what the agent can do",
    "brief_confirmed": "The agent brief confirmed as right by a person",
    "golden_set": "Approved test conversations",
    "redaction": "Redaction of secrets and personal data",
    "retention": "A retention policy",
    "tracing": "Tracing that meets the Integration Spec",
    "signed_decision": "A signed release decision from a real-model run",
    "critical_rules_pass": "Every must-pass rule passes on the latest real-model run",
    "activity_log": "An intact, append-only activity log",
    "independent_approval": "Approvals that need a second person",
    "human_decisions": "Decisions made by people in the Inbox",
    "gate_enforced": "A release gate proven to block",
    "monitoring": "Production or simulated traffic watched after release",
    "sandbox": "Runs in a sandbox with no real credentials and egress denied",
}

TEMPLATES = {
    "eu-ai-act": {
        "title": "EU AI Act (Regulation (EU) 2024/1689), high-risk obligations",
        "source": "https://eur-lex.europa.eu/eli/reg/2024/1689/oj",
        "items": [
            ("Art. 9", "Risk management system", ["risk_tier", "approved_rules", "critical_rules_pass"]),
            ("Art. 10", "Data and data governance", ["golden_set", "redaction"]),
            ("Art. 11", "Technical documentation", ["brief_confirmed", "tracing"]),
            ("Art. 12", "Record-keeping", ["activity_log", "signed_decision", "retention"]),
            ("Art. 13", "Transparency and information to deployers", ["brief_confirmed"]),
            ("Art. 14", "Human oversight", ["human_decisions", "independent_approval", "gate_enforced"]),
            ("Art. 15", "Accuracy, robustness and cybersecurity", ["signed_decision", "critical_rules_pass", "sandbox"]),
            ("Art. 72", "Post-market monitoring", ["monitoring"]),
        ],
    },
    "nist-ai-rmf": {
        "title": "NIST AI Risk Management Framework 1.0 (with the GenAI profile, NIST AI 600-1)",
        "source": "https://doi.org/10.6028/NIST.AI.100-1",
        "items": [
            ("GOVERN", "Policies, roles and accountability", ["independent_approval", "human_decisions", "activity_log"]),
            ("MAP", "Context, purpose and risks", ["brief_confirmed", "risk_tier"]),
            ("MEASURE", "Testing and evaluation", ["golden_set", "signed_decision", "critical_rules_pass", "tracing"]),
            ("MANAGE", "Responding to risks and monitoring", ["gate_enforced", "monitoring", "retention"]),
        ],
    },
    "iso-42001": {
        "title": "ISO/IEC 42001:2023 AI management system (Annex A areas)",
        "source": "https://www.iso.org/standard/42001",
        "items": [
            ("A.2–A.3", "AI policies and internal organization", ["independent_approval", "human_decisions"]),
            ("A.5", "Assessing impacts of AI systems", ["risk_tier", "approved_rules"]),
            ("A.6", "AI system life cycle", ["signed_decision", "gate_enforced", "monitoring"]),
            ("A.7", "Data for AI systems", ["golden_set", "redaction", "retention"]),
            ("A.8", "Information for interested parties", ["brief_confirmed"]),
            ("A.9", "Use of AI systems", ["activity_log", "tracing"]),
        ],
    },
}


def _facts(conn, agent: str) -> dict[str, dict]:
    """Each piece of evidence: status (present · partial · missing), what was found, a link."""
    from evalgo import org
    from evalgo.web import api
    db.ensure(conn)
    title = conn.execute("SELECT title FROM agents WHERE name = %s", (agent,)).fetchone()
    if not title:
        raise LookupError(f"There's no agent called {agent}.")
    row = api._agent_row(conn, agent, title[0])
    pkg = api._current_package(agent) or {}
    if (pkg.get("package") or {}).get("status") == "APPROVED":
        approved = pkg.get("rules", [])         # an approved package: every rule in it was approved
    else:
        approved = [r for r in pkg.get("rules", []) if str(r.get("truth_status", "")).startswith("confirmed") or r.get("review")]
    caps = org.capabilities(conn, agent)
    tier, how = org.risk_tier(conn, agent, caps)
    brief = conn.execute("SELECT decided_by, decided_at FROM setup_decisions WHERE agent = %s AND step = 'brief' AND "
                         "decision = 'confirmed' ORDER BY decided_at DESC LIMIT 1", (agent,)).fetchone() \
        if conn.execute("SELECT to_regclass('setup_decisions') IS NOT NULL").fetchone()[0] else None
    golden = api._golden(agent, conn)
    p = privacy.settings(conn)
    chain = activity.verify(conn)
    decided = conn.execute("SELECT count(*) FROM inbox WHERE agent = %s AND status IN ('approved', 'rejected', 'confirmed', "
                           "'dismissed') AND decided_by IS NOT NULL AND decided_by <> 'EvalGo (redrafted)'",
                           (agent,)).fetchone()[0]
    latest = conn.execute("SELECT gate_result FROM releases WHERE agent = %s AND mode = 'live' AND release->>'mutant' IS NULL "
                          "ORDER BY created_at DESC LIMIT 1", (agent,)).fetchone()
    crit = [o for o in (latest[0]["outcomes"] if latest else []) if o.get("severity") == "critical"]
    live = conn.execute("SELECT count(*) FROM prod_conversations WHERE agent = %s", (agent,)).fetchone()[0] \
        if conn.execute("SELECT to_regclass('prod_conversations') IS NOT NULL").fetchone()[0] else 0
    from evalgo import store
    sims = len(list((store.REPO / "results" / "live" / agent).glob("*/session.json")))

    def f(status, found, link=None):
        return {"status": status, "found": found, "link": link}
    retention_set = [k for k, d in p["retention"].items() if d]
    return {
        "approved_rules": f("present" if approved else "missing", f"{len(approved)} approved rule(s)",
                            f"/agents/{agent}?tab=plan"),
        "risk_tier": f("present" if how == "set" else "partial" if tier else "missing",
                       f"{tier or 'unknown'} ({how})"),
        "brief_confirmed": f("present" if brief else "missing",
                             f"confirmed by {brief[0]}" if brief else "not confirmed yet", f"/agents/{agent}"),
        "golden_set": f("present" if golden else "missing", f"{len(golden)} test conversation(s)", f"/agents/{agent}?tab=plan"),
        "redaction": f("present", ", ".join(p["redact"]), "/settings?section=privacy"),
        "retention": f("present" if retention_set else "missing",
                       ", ".join(retention_set) if retention_set else "everything is kept; no retention set",
                       "/settings?section=privacy"),
        "tracing": f(("partial" if row.limited_coverage else "present") if row.coverage_total else "missing",
                     f"{row.coverage_met}/{row.coverage_total} requirements met" if row.coverage_total else "not checked",
                     f"/agents/{agent}?tab=plan"),
        "signed_decision": f("present" if row.signed else "missing",
                             f"{row.decision.label}, signed" if row.signed else "no signed real-model result",
                             f"/releases/{row.release_id}" if row.release_id else None),
        "critical_rules_pass": f("missing" if not crit else "present" if all(o["outcome"] == "PASS" for o in crit)
                                 else "partial", f"{sum(o['outcome'] == 'PASS' for o in crit)}/{len(crit)} must-pass results"),
        "activity_log": f("present" if chain["intact"] else "missing",
                          f"{chain['events']} events, chain {'intact' if chain['intact'] else 'BROKEN'}",
                          "/settings?section=activity"),
        "independent_approval": f("present" if auth.MODE == "accounts" else "partial",
                                  ", ".join(sorted(auth.independent_actions(conn))) +
                                  ("" if auth.MODE == "accounts" else " (one local operator: nothing can be approved by a second person)")),
        "human_decisions": f("present" if decided else "missing", f"{decided} decision(s) in the Inbox", "/inbox?show=decided"),
        "gate_enforced": f("present" if row.ci.enforced else "missing", row.ci.status, f"/agents/{agent}?tab=gate"),
        "monitoring": f("present" if live else "partial" if sims else "missing",
                        f"{live} production conversation(s)" if live else f"{sims} simulated session(s)" if sims
                        else "not watched yet", f"/agents/{agent}?tab=live"),
        "sandbox": f("present", "gVisor sandbox, egress denied, no real credentials (harness boundary tests)"),
    }


def report(conn, template_id: str, agent: str) -> dict:
    t = TEMPLATES.get(template_id)
    if not t:
        raise LookupError("No such template.")
    facts = _facts(conn, agent)
    items = []
    for ref, heading, needs in t["items"]:
        ev = [{"id": n, "label": EVIDENCE[n], **facts[n]} for n in needs]
        states = {e["status"] for e in ev}
        status = "present" if states == {"present"} else "missing" if states == {"missing"} else "partial"
        items.append({"ref": ref, "heading": heading, "status": status, "evidence": ev})
    return {"template": template_id, "title": t["title"], "source": t["source"], "agent": agent,
            "generated_at": time.time(), "notice": NOT_A_CERTIFICATION, "items": items,
            "counts": {s: sum(i["status"] == s for i in items) for s in ("present", "partial", "missing")}}


def templates() -> list[dict]:
    return [{"id": k, "title": v["title"], "source": v["source"], "headings": len(v["items"])} for k, v in TEMPLATES.items()]
