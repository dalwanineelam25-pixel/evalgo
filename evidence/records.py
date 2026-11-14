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
    for call_id in sorted(by_id):
        parts = by_id[call_id]
        acc = parts.get("accounting", {})
        calls.append(_record("ModelCall", "gateway", "harness_owned", {
            "call_id": call_id,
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


def from_trial(bundle: dict, egress_text: str = "", drop: list[dict] | None = None,
               planned_moves: int | None = None, capture_ok: bool | None = None) -> dict:
    """Build the evidence set for a trial.

    drop: instrumentation faults, e.g. [{"type": "TranscriptTurn", "where": {"confirm": True}}],
    simulating a collector that silently loses records. Dropped records leave
    a gap the completeness check can see; nothing is told they are missing.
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

    for fault in drop or []:
        records = [r for r in records if not (
            r["type"] == fault["type"] and all(r["data"]["input"].get(k) == v for k, v in fault["where"].items()))]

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
        # This agent emits no business events yet (Level B adds them in phase 2.6).
        "business_events": "not_instrumented",
        "state_snapshots": all(k in bundle for k in ("state_before", "state_after")),
    }
    return {"scenario": bundle["scenario"], "run_id": bundle["run_id"], "facts": facts,
            "records": [{"id": address(r), **r} for r in records]}
