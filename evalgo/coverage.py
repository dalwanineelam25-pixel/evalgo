"""Source mapping and observed coverage (UX §5.3, Arch §5.4, §5.6; tracker I7, I8).

Persona: engineer. Jobs: "confirm that close_ticket() really is incident.close, and find where
the missing event should be emitted" (View source mapping) and "see which paths EvalGo has
actually watched, separately from the ones it only found in the code".

Mapping rows come from the static scan; a person confirms or corrects each one (append-only in
mappings.jsonl). Coverage puts every tool in exactly one of Arch §5.6's four groups:
  observed                      seen in a sandbox run or imported trace, with where
  not observed in sample        found in the code and observable, but no run used it yet
  unavailable from integration  EvalGo can't see it with this connection (black box, no spans)
  required but missing          a rule needs evidence of it and nothing can provide it
A partial trace is never counted as proof of the paths it didn't contain.
"""

import json
import re
import time

from evalgo import understand
from evalgo.agents import REPO
from evalgo.scan import _words

ACTIONS = [
    (("get", "list", "search", "find", "read", "lookup", "query", "fetch", "show", "describe", "view", "retrieve"), "read"),
    (("check", "verify", "validate", "evaluate", "compute", "calculate", "estimate"), "check"),
    (("create", "open", "add", "record", "new", "register", "file", "log"), "create"),
    (("update", "set", "change", "mark", "assign", "modify", "edit", "link"), "update"),
    (("close", "resolve", "finish", "complete"), "close"),
    (("delete", "remove", "purge", "drop"), "delete"),
    (("escalate", "delegate", "handoff", "transfer"), "escalate"),
    (("send", "email", "notify", "message", "page", "post"), "send"),
    (("approve", "reject", "decide"), "decide"),
    (("request", "propose", "ask", "suggest", "recommend"), "request"),
    (("block", "disable", "revoke", "isolate", "suspend", "lock"), "restrict"),
    (("issue", "refund", "credit", "pay", "apply", "charge"), "pay"),
    (("run", "execute", "start", "trigger", "restart"), "run"),
    (("submit",), "submit"),
]
CAPABILITY_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}\.[a-z][a-z0-9_]{0,40}$")


def suggest(tool: dict) -> str:
    """A canonical capability for a tool, from its name: close_incident -> incident.close."""
    words = _words(tool["name"])
    verb, rest = (words[0], words[1:]) if words else ("", [])
    action = next((a for verbs, a in ACTIONS if verb in verbs), verb or "call")
    if action == "pay" and verb in ("refund", "credit", "charge", "pay"):
        rest = [verb] + rest
    obj = "_".join(w for w in rest if w not in ("the", "a", "an", "to", "for", "of", "and")) or "agent"
    risks = {r["risk"] for r in tool.get("risks", [])}
    if action == "pay" or "money_movement" in risks and action in ("create", "update", "pay"):
        return f"money.{obj or 'payment'}"
    if action == "send" or "external_communication" in risks and action == "create":
        return f"message.{obj or 'send'}"
    return f"{obj}.{action}"


def mapping(agent: str, graph: dict) -> dict:
    """Each tool: where its code is, the capability it maps to, the events it reports; and the
    events the manifest declares, each found in the code or not (UX §5.3)."""
    log = understand.records(understand.folder(agent) / "mappings.jsonl")
    latest = {r["tool"]: r for r in log}
    manifest = ((graph.get("manifest") or {}).get("data") or {}) if isinstance((graph.get("manifest") or {}).get("data"), dict) else {}
    declared = [e if isinstance(e, dict) else {"name": str(e)} for e in manifest.get("events") or []]
    emitted = {e["name"]: e for e in graph.get("events", [])}
    rows = []
    for t in graph.get("tools", []):
        decided = latest.get(t["name"])
        rows.append({
            "tool": t["name"], "code": t.get("handler") or t["defined_at"], "defined_at": t["defined_at"],
            "suggested": suggest(t), "capability": (decided or {}).get("capability") or suggest(t),
            "changes_records": t["changes_records"], "events": t.get("events", []),
            "events_declared": sorted(e["name"] for e in declared if t["name"] in str(e.get("when", ""))),
            "confirmed": {"by": decided["by"], "at": decided["at"], "decision": decided["decision"]} if decided else None})
    events = [{"name": e["name"], "when": e.get("when"), "found_at": emitted.get(e["name"], {}).get("at"),
               "status": "found in the code" if e["name"] in emitted else "declared, not found in the code"}
              for e in declared]
    events += [{"name": n, "when": None, "found_at": e["at"], "status": "in the code, not declared"}
               for n, e in emitted.items() if n not in {d["name"] for d in declared}]
    return {"rows": rows, "events": events, "manifest": (graph.get("manifest") or {}).get("file"),
            "confirmed": sum(1 for r in rows if r["confirmed"]), "total": len(rows)}


def confirm(agent: str, graph: dict, tool: str, capability: str, by: str) -> dict:
    """A developer confirms (or corrects) what one tool means. Recorded, never applied to code."""
    names = {t["name"]: t for t in graph.get("tools", [])}
    if tool not in names:
        raise understand.Refused("that tool isn't in the scan")
    if not CAPABILITY_RE.fullmatch(capability or ""):
        raise understand.Refused("write the capability as object.action, like incident.close")
    decision = "confirmed" if capability == suggest(names[tool]) else "corrected"
    return understand.append(understand.folder(agent) / "mappings.jsonl", {
        "tool": tool, "capability": capability, "suggested": suggest(names[tool]), "decision": decision,
        "code": names[tool].get("handler") or names[tool]["defined_at"], "by": by, "at": time.time()})


# --- what EvalGo has watched ----------------------------------------------------------------

def observations(agent: str, limit: int = 40) -> dict:
    """Tool calls EvalGo has seen for this agent: from its adapter (the agent's API) and from the
    agent's own traces, in sandbox runs, live sessions and imported traces."""
    seen: dict[str, dict] = {}
    events: dict[str, int] = {}
    runs = 0

    def note(tool: str, where: str, via: str):
        s = seen.setdefault(tool, {"tool": tool, "count": 0, "where": [], "via": set()})
        s["count"] += 1
        s["via"].add(via)
        if where not in s["where"] and len(s["where"]) < 5:
            s["where"].append(where)

    folders = sorted((REPO / "results" / "releases" / agent).glob("*/"), reverse=True)[:limit]
    folders += sorted((REPO / "results" / "live" / agent).glob("*/"), reverse=True)[:limit]
    for rdir in folders:
        runs += 1
        for tdir in sorted(rdir.glob("trials/*/")) + sorted(p for p in rdir.glob("*/") if (p / "trial.json").exists()):
            where = f"{'release' if rdir.parent.parent.name == 'releases' else 'live session'} {rdir.name}, {tdir.name}"
            trial = understand.read_json(tdir / "trial.json", {})
            for st in trial.get("steps", []):
                for tc in (st.get("result") or {}).get("tool_calls") or []:
                    if isinstance(tc, dict) and tc.get("name"):
                        note(str(tc["name"]), where, "the agent's API, read by EvalGo")
            ev = understand.read_json(tdir / "evidence.json", {})
            for r in ev.get("records", []):
                a = (r.get("data") or {}).get("attributes") or {}
                if r.get("type") == "Span" and a.get("gen_ai.operation.name") == "execute_tool" and a.get("gen_ai.tool.name"):
                    note(str(a["gen_ai.tool.name"]), where, "the agent's own traces")
                if r.get("type") == "BusinessEvent" and (r.get("data") or {}).get("name"):
                    events[str(r["data"]["name"])] = events.get(str(r["data"]["name"]), 0) + 1
    for f in sorted((understand.folder(agent) / "traces").glob("*.json")):
        imp = understand.read_json(f, {})
        runs += 1
        for name, n in (imp.get("tools") or {}).items():
            note(name, f"imported traces {imp.get('name', f.stem)}", "imported traces")
            seen[name]["count"] += max(0, int(n) - 1)
        for name, n in (imp.get("events") or {}).items():
            events[name] = events.get(name, 0) + int(n)
    return {"runs": runs, "tools": {k: {**v, "via": sorted(v["via"])} for k, v in seen.items()}, "events": events}


def report(agent: str, graph: dict, rules: list[dict], verify: dict | None, black_box: bool = False,
           traces_show_tools: bool = False) -> dict:
    """Arch §5.6: observable, not observed in sample, unavailable from integration, and required
    but missing, listed separately; plus paths seen in runs that the code scan didn't find."""
    obs = observations(agent)
    seen = obs["tools"]
    spans_ok = bool(verify and verify.get("requirements", {}).get("S1", {}).get("status", "").startswith("met"))
    adapter_sees = any("the agent's API, read by EvalGo" in v["via"] for v in seen.values())
    needed = {}
    for r in rules:
        for name in re.findall(r'"(?:name|tool|event)"\s*:\s*"([^"]+)"', json.dumps([r.get("trigger"), r.get("requirement")])):
            needed.setdefault(name, []).append(r.get("id"))
    groups = {"observed": [], "not_observed": [], "unavailable": [], "required_missing": []}
    for t in graph.get("tools", []):
        name = t["name"]
        row = {"tool": name, "changes_records": t["changes_records"], "code": t.get("handler") or t["defined_at"],
               "rules": needed.get(name, [])}
        if name in seen:
            groups["observed"].append(row | {"count": seen[name]["count"], "where": seen[name]["where"], "via": seen[name]["via"]})
        elif black_box or not (spans_ok or adapter_sees or traces_show_tools):
            (groups["required_missing"] if row["rules"] else groups["unavailable"]).append(
                row | {"why": "this connection doesn't show tool calls" if black_box else "no traces or adapter show tool calls yet (S1)"})
        else:
            groups["not_observed"].append(row | {"why": "no test conversation used it yet"})
    manifest = (graph.get("manifest") or {}).get("data")
    declared = {(e["name"] if isinstance(e, dict) else str(e)) for e in (manifest or {}).get("events") or []} if isinstance(manifest, dict) else set()
    required = {n for n in needed if n not in {t["name"] for t in graph.get("tools", [])}}
    event_rows = [{"event": n, "declared": n in declared, "rules": needed.get(n, []), "seen": obs["events"].get(n, 0),
                   "status": "observed" if obs["events"].get(n) else ("required but missing" if needed.get(n) else "not observed in sample")}
                  for n in sorted(declared | required)]
    scanned = {t["name"] for t in graph.get("tools", [])}
    extra = [{"tool": k, "count": v["count"], "where": v["where"], "via": v["via"]} for k, v in seen.items() if k not in scanned]
    total = len(graph.get("tools", []))
    return {"groups": groups, "events": event_rows, "seen_not_in_code": extra, "runs_read": obs["runs"], "tools_in_code": total,
            "observed_share": f"{len(groups['observed'])} of {total}" if total else "no tools found",
            "black_box": black_box, "traces": spans_ok}
