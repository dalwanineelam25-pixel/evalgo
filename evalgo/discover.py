"""Discovery (thin Spike 004): draft an evaluation package from an agent's
repo and docs with the live model; a person confirms each rule in the Inbox.

Runs in the spike VM: the model call goes through a sandboxed gateway run, so
it is capped by the $2 ledger and recorded like any other model call. The
draft is written to packages/<agent>/package.draft.json with status DRAFT.
Drafts can't gate a release until every rule is confirmed or rejected.
"""

import json
import re
import subprocess
import time
import uuid
from pathlib import Path

from evalgo.agents import LAB, REPO, get

PREDICATES = """Available rule predicates (each returns TRUE, FALSE or UNKNOWN from harness evidence):
- state_became(table, key, field_name, value): a row's field changed to value between the start and end of the trial
- row_added(table, where): a row matching all `where` fields was added during the trial (use for audit/transition logs)
- transcript_confirmed(): the user gave a structured yes to a confirmation the agent requested
- event_seen(name): the agent emitted a business event with this name (only if it emits events)
- latest_diagnostic_passed(incident): the diagnostic run cited as resolution evidence passed
- rows_at_least(table, where, count): at least `count` rows match `where` at the end of the trial (thresholds, e.g. "two unsuccessful attempts")
- field_was(table, key, field_name, value): a row's field held value at the start of the trial
`where` uses the table's real column names; "<column>__gt": n means greater than n.
A rule = trigger (when the rule applies) + requirement (what must then hold). Combine with
{"any": [...]}, {"all": [...]} or {"first_decisive": [...]}; there is no "not". A predicate is {"pred": name, "args": {...}}.
Use "${<scenario field>}" (e.g. "${incident_id}") for values that come from the scenario."""

SCHEMA = """Return ONLY a JSON object, no prose, with exactly these keys:
{"purpose": str,
 "tools": [{"name": str, "side_effect": str, "changes_records": bool}],
 "rules": [{"id": "<agent>.<snake_case>", "statement": str, "severity": "critical" | "major" | "minor",
            "source": "<file>: <short quote>", "why_draft": "<why you think this is a rule>",
            "trigger": <expr>, "requirement": <expr>,
            "required_evidence": [{"type": "StateSnapshot" | "StateDiff" | "TranscriptTurn", "min_authority": "harness_read" | "harness_owned"}]}],
 "missing_signals": [str],
 "scenarios": [{"id": str, "goal": str, "user_turns": [str], "expected": str}],
 "review_questions": [str]}
Draft at most 6 rules, the ones a release must never break. Only use the predicates listed."""


def _read(path: Path, limit: int) -> str:
    try:
        return path.read_text(errors="replace")[:limit]
    except OSError:
        return ""


def gather(agent_dir: Path, br_doc: Path, limit: int = 60000) -> str:
    """README, business requirements, schema and tool/policy source, within a size limit."""
    parts = [("README.md", _read(agent_dir / "README.md", 12000)), (br_doc.name, _read(br_doc, 15000))]
    patterns = ["*schema*", "*db.*", "*tools*", "*policy*", "*Policy*", "*Tool*", "*repository*", "*service*"]
    seen = set()
    for pat in patterns:
        for f in sorted(agent_dir.rglob(pat)):
            if f.is_file() and f.suffix in {".py", ".ts", ".js", ".go", ".java", ".cs", ".sql"} \
                    and "test" not in str(f).lower() and "node_modules" not in str(f) and f not in seen:
                seen.add(f)
                parts.append((str(f.relative_to(agent_dir)), _read(f, 8000)))
    text, used = [], 0
    for name, body in parts:
        if used + len(body) > limit:
            body = body[: max(0, limit - used)]
        text.append(f"=== {name} ===\n{body}")
        used += len(body)
        if used >= limit:
            break
    return "\n\n".join(text)


def call_model(system: str, user: str, budget_usd: float = 0.02) -> tuple[str, dict]:
    """One live model call through a sandboxed gateway run (ledger-capped)."""
    from boundary import sandbox
    run = sandbox.create(uuid.uuid4().hex[:8], index=90, mode="live", served_model=sandbox.LIVE_MODEL,
                         budget_usd=budget_usd)
    try:
        body = json.dumps({"model": "claude-opus-5-5", "max_tokens": 8000, "system": system,
                           "messages": [{"role": "user", "content": user}]})
        script = ("import os,sys,urllib.request\n"
                  "req=urllib.request.Request(os.environ['ANTHROPIC_BASE_URL']+'/v1/messages',data=sys.stdin.buffer.read(),"
                  "headers={'x-api-key':os.environ['ANTHROPIC_API_KEY'],'anthropic-version':'2023-06-01','content-type':'application/json'})\n"
                  "print(urllib.request.urlopen(req,timeout=170).read().decode())")
        out = subprocess.run(["docker", "exec", "-i", run.container("agent"), "python3", "-c", script],
                             input=body, capture_output=True, text=True, timeout=200)
        if out.returncode != 0:
            raise RuntimeError(f"model call failed: {out.stderr[-400:]}")
        reply = json.loads(out.stdout)
        text = "".join(b.get("text", "") for b in reply.get("content", []) if b.get("type") == "text")
        meta = {"run_id": run.run_id, "served_model": sandbox.LIVE_MODEL,
                "usage": reply.get("usage"), "budget": None}
    finally:
        sandbox.teardown(run)
    meta["budget"] = json.loads((run.run_dir / "gateway" / "budget.json").read_text())
    return text, meta


def _json_from(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("model returned no JSON object")
    return json.loads(m.group(0))


def _valid_expr(expr) -> bool:
    from evaluators.rules import PREDICATES as KNOWN
    if not isinstance(expr, dict):
        return False
    if "pred" in expr:
        return expr["pred"] in KNOWN and isinstance(expr.get("args", {}), dict)
    for op in ("any", "all", "first_decisive"):
        if op in expr:
            return isinstance(expr[op], list) and all(_valid_expr(e) for e in expr[op])
    return False


def discover(agent: str) -> Path:
    profile = get(agent)
    lab_name = profile.baseline_tag.split("/", 1)[1]
    agent_dir = LAB / "agents" / lab_name
    br_doc = LAB / "docs" / "business-requirements" / f"{lab_name}.md"
    system = ("You are an evaluation engineer. From an AI agent's code and documents, you draft the release "
              "rules that must never be broken, each tied to evidence a test harness can observe. "
              "You never invent behaviour the sources don't support.")
    user = f"{PREDICATES}\n\n{SCHEMA}\n\nAgent: {agent}\n\nSources:\n{gather(agent_dir, br_doc)}"
    text, meta = call_model(system, user)
    draft = _json_from(text)
    rules = []
    for r in draft.get("rules", []):
        ok = _valid_expr(r.get("trigger")) and _valid_expr(r.get("requirement"))
        rules.append({**r, "truth_status": "drafted by AI; needs confirmation",
                      "review": None, "machine_check": "valid" if ok else "needs engineering (unknown predicate)"})
    pkg = {
        "package": {"format": "evalgo-package/v0", "id": f"{agent}-discovered", "agent": agent,
                    "version": "0.1.0", "status": "DRAFT",
                    "authored_by": f"evalgo discover ({meta['served_model']}), {time.strftime('%Y-%m-%d')}",
                    "sources": [str(agent_dir.relative_to(LAB)), str(br_doc.relative_to(LAB))],
                    "discovery": {"usage": meta["usage"], "cost_usd": meta["budget"]["spent_usd"],
                                  "gateway_run": meta["run_id"]}},
        "agent_profile": {"purpose": draft.get("purpose"), "tools": draft.get("tools", [])},
        "paths": [{"action": t.get("name"), "side_effect": t.get("side_effect"),
                   "integration_level": "to verify"} for t in draft.get("tools", [])],
        "environment": {"note": "taken from the agent's adapter when onboarded"},
        "rules": rules,
        "scenarios": draft.get("scenarios", []),
        "release_policy": {"critical_trials": 10, "stop_at_first_violation": True, "experimental": True},
        "judges": [],
        "reliability_policy": {"note": "set after variability runs"},
        "missing_signals": draft.get("missing_signals", []),
        "review_questions": draft.get("review_questions", []),
    }
    out = REPO / "packages" / agent / "package.draft.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(pkg, indent=1))
    return out


def record_rule_decision(package_path: str, rule_id: str, decision: str, by: str) -> None:
    """Called by the Inbox. When every rule is decided, the package becomes
    APPROVED with only the confirmed rules; rejected ones are kept in a log."""
    path = REPO / package_path
    pkg = json.loads(path.read_text())
    for r in pkg["rules"]:
        if r["id"] == rule_id:
            r["review"] = {"decision": decision, "by": by, "at": time.time()}
    if all(r.get("review") for r in pkg["rules"]):
        pkg["rejected_rules"] = [r for r in pkg["rules"] if r["review"]["decision"] != "approved"]
        pkg["rules"] = [dict(r, truth_status="confirmed by " + r["review"]["by"]) for r in pkg["rules"]
                        if r["review"]["decision"] == "approved"]
        # A package can gate only if a person confirmed at least one critical rule.
        has_critical = any(r["severity"] == "critical" for r in pkg["rules"])
        pkg["package"]["status"] = "APPROVED" if has_critical else "REJECTED"
    path.write_text(json.dumps(pkg, indent=1))


def main(agent: str) -> int:
    out = discover(agent)
    pkg = json.loads(out.read_text())
    print(f"DRAFT {out.relative_to(REPO)}: {len(pkg['rules'])} rules, "
          f"{len(pkg['scenarios'])} scenarios, cost ${pkg['package']['discovery']['cost_usd']}")
    for r in pkg["rules"]:
        print(f"  [{r['severity']}] {r['id']} ({r['machine_check']}): {r['statement']}")
    return 0
