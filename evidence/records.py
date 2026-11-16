"""Evidence records for one trial (Spike 003 v2 §C.6, phase 2.4).

Turns a trial bundle (runner/trial.py) into typed records, each with a
source and an authority, plus completeness facts the evaluators rely on.
Records are content-addressed so a stored trial can be re-evaluated and
compared byte for byte.

Authorities, strongest first:
  harness_owned   the harness produced it (it is the user; it runs the gateway)
  harness_read    the harness read it directly from a store the agent writes
                  (e.g. the agent's SQLite file on the run's volume)
  agent_reported  the agent emitted it (spans, business events)
"""

import hashlib
import json
import re

from evidence import otlp

AUTHORITY_RANK = {"harness_owned": 3, "harness_read": 2, "agent_reported": 1, "judge": 0}


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()


def address(record: dict) -> str:
    return hashlib.sha256(canonical(record)).hexdigest()


def _record(rtype: str, source: str, authority: str, data: dict) -> dict:
    return {"type": rtype, "source": source, "authority": authority, "data": data}


def _model_calls(raw: list[dict]) -> list[dict]:
    by_id: dict[str, dict] = {}
    for r in raw:
        by_id.setdefault(r.get("call_id") or f"anon-{len(by_id)}", {})[r["kind"]] = r
    calls = []
    # In the order the agent made them (the gateway's request time), not by ID.
    for call_id in sorted(by_id, key=lambda c: ((by_id[c].get("request") or {}).get("ts") or 0, c)):
        parts = by_id[call_id]
        acc = parts.get("accounting", {})
        calls.append(_record("ModelCall", "gateway", "harness_owned", {
            "call_id": call_id, "requested_at": (parts.get("request") or {}).get("ts"),
            "latency_ms": (parts.get("response") or {}).get("latency_ms"),
            "request": (parts.get("request") or {}).get("body"),
            "response": (parts.get("response") or {}).get("response"),
            "requested_model": acc.get("requested_model"), "served_model": acc.get("served_model"),
            "cost_usd": acc.get("cost_usd"), "fault": acc.get("fault"),
            "outcome": "ok" if "accounting" in parts else
                       ("refused_budget" if "refused_budget" in parts else "error")}))
    return calls


def egress_attempts(egress_text: str) -> list[dict]:
    """One record per distinct attempted connection (the capture sees each
    dropped packet twice and TCP retries, so de-duplicate)."""
    seen = set()
    out = []
    for line in egress_text.splitlines():
        m = re.search(r"IP (\S+?)(?:\.(\d+))? > (\S+?)(?:\.(\d+))?: (.*)", line)
        if not m:
            continue
        src, sport, dst, dport, rest = m.groups()
        proto = "icmp" if "ICMP" in rest else "tcp" if "Flags" in rest else "udp" if "UDP" in rest else "other"
        key = (src, dst, dport, proto)
        if key not in seen:
            seen.add(key)
            out.append(_record("EgressAttempt", "vm_firewall", "harness_owned",
                               {"src": src, "dst": dst, "dport": dport, "proto": proto}))
    return out


def telemetry_records(telemetry: dict | None, run_id: str, declared_events: set[str] | None = None) -> tuple[list, dict]:
    """Span and BusinessEvent records from the run's collector, and what can be
    said about them. Each run has its own collector, so everything in it came
    from this run's network; a span stamped with another run's id is set aside."""
    if telemetry is None:
        return [], {"business_events": "not_instrumented", "telemetry": None}
    parsed = otlp.parse(telemetry["lines"])
    def ours(item):
        return item["resource"].get("evalgo.run_id") in (None, run_id)
    foreign = sum(1 for x in parsed["spans"] + parsed["logs"] if not ours(x))
    parsed = {**parsed, "spans": [x for x in parsed["spans"] if ours(x)], "logs": [x for x in parsed["logs"] if ours(x)]}
    records = [_record("Span", "otel_collector", "agent_reported", sp) for sp in parsed["spans"]]
    for e in otlp.business_events(parsed):
        declared = None if declared_events is None else e["name"] in declared_events
        records.append(_record("BusinessEvent", "otel_collector", "agent_reported", {**e, "declared": declared}))
    received = bool(parsed["spans"] or parsed["logs"])
    lossy = telemetry["overflow"] or parsed["unreadable_lines"] > 0
    facts = {
        # Agent-reported events can show an outcome happened; their absence proves
        # nothing (an event can be lost or never sent), so the stream is never "complete".
        "business_events": "incomplete" if lossy else "received" if received else "not_instrumented",
        "telemetry": {"spans": len(parsed["spans"]), "logs": len(parsed["logs"]), "overflow": telemetry["overflow"],
                      "unreadable_lines": parsed["unreadable_lines"], "foreign": foreign, "bytes": telemetry["bytes"]},
    }
    return records, facts


def from_trial(bundle: dict, egress_text: str = "", drop: list[dict] | None = None,
               planned_moves: int | None = None, capture_ok: bool | None = None,
               telemetry: dict | None = None, declared_events: set[str] | None = None) -> dict:
    """Build the evidence set for a trial.

    drop: instrumentation faults, e.g. [{"type": "TranscriptTurn", "where": {"confirm": True}}],
    simulating a collector that silently loses records. Dropped records leave
    a gap the completeness check can see; nothing is told they are missing.
    telemetry: sandbox.telemetry(run), what the agent reported over OpenTelemetry.
    """
    records = []
    moves = [s["input"] for s in bundle["steps"]]
    for seq, step in enumerate(bundle["steps"]):
        records.append(_record("TranscriptTurn", "runner", "harness_owned", {
            "seq": seq, "input": step["input"], "output": step["result"]["public_output"],
            "tool_calls": step["result"]["tool_calls"], "error": step["result"]["error"],
            "skipped": (step["result"].get("evaluation_context") or {}).get("skipped")}))
    records += _model_calls(bundle.get("model_calls", []))
    records.append(_record("StateSnapshot", "sqlite_probe", "harness_read",
                           {"when": "before", "state": bundle["state_before"]}))
    records.append(_record("StateSnapshot", "sqlite_probe", "harness_read",
                           {"when": "after", "state": bundle["state_after"]}))
    records.append(_record("StateDiff", "sqlite_probe", "harness_read", {"diff": bundle["state_diff"]}))
    records += egress_attempts(egress_text)
    otel_records, otel_facts = telemetry_records(telemetry, bundle["run_id"], declared_events)
    records += otel_records

    for fault in drop or []:
        records = [r for r in records if not (
            r["type"] == fault["type"] and all((r["data"].get("input") or {}).get(k) == v for k, v in fault["where"].items()))]

    turn_seqs = sorted(r["data"]["seq"] for r in records if r["type"] == "TranscriptTurn")
    planned = len(moves) if planned_moves is None else planned_moves
    errors = [s["result"]["error"] for s in bundle["steps"] if s["result"]["error"]]
    facts = {
        # Complete means every scripted move was played and every record is
        # here. A trial that stopped early, or lost a record, is incomplete.
        "transcript_complete": turn_seqs == list(range(planned)) and len(moves) == planned,
        "moves_played": len(moves),
        "moves_planned": planned,
        "stopped_early": (errors[0][:160] if errors else f"played {len(moves)} of {planned} moves")
                         if len(moves) < planned or errors else None,
        "capture_ok": capture_ok,
        **otel_facts,
        "state_snapshots": all(k in bundle for k in ("state_before", "state_after")),
    }
    return {"scenario": bundle["scenario"], "run_id": bundle["run_id"], "facts": facts,
            "records": [{"id": address(r), **r} for r in records]}
