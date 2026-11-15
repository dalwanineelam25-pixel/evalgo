"""Read what an agent reported over OpenTelemetry (Integration Spec S1, S2, S8).

Each run has its own collector (boundary/templates/otelcol.yaml), which writes
every export batch as one line of OTLP JSON
(https://opentelemetry.io/docs/specs/otlp/#json-protobuf-encoding). This turns
those lines into plain spans, log records and business events.

Everything here is agent-reported: it says what the agent claims happened. It can
add evidence where the harness saw nothing, never overrule what the harness saw.
"""

import json
import re

# Span events the OpenTelemetry SDKs emit on their own; never business outcomes.
SDK_EVENTS = {"exception"}
STATUS = {0: "unset", 1: "ok", 2: "error",
          "STATUS_CODE_UNSET": "unset", "STATUS_CODE_OK": "ok", "STATUS_CODE_ERROR": "error"}


def _value(v: dict):
    for kind in ("stringValue", "boolValue", "doubleValue", "bytesValue"):
        if kind in v:
            return v[kind]
    if "intValue" in v:
        return int(v["intValue"])
    if "arrayValue" in v:
        return [_value(x) for x in v["arrayValue"].get("values", [])]
    if "kvlistValue" in v:
        return attrs(v["kvlistValue"].get("values", []))
    return None


def attrs(kvs) -> dict:
    return {kv["key"]: _value(kv.get("value") or {}) for kv in kvs or [] if isinstance(kv, dict) and "key" in kv}


def parse(lines: list[str]) -> dict:
    """Spans and log records from the collector's file, plus how many lines couldn't be read."""
    spans, logs, unreadable = [], [], 0
    for line in lines:
        if not line.strip():
            continue
        try:
            batch = json.loads(line)
        except ValueError:
            unreadable += 1
            continue
        for rs in batch.get("resourceSpans", []):
            resource = attrs((rs.get("resource") or {}).get("attributes"))
            for ss in rs.get("scopeSpans", []):
                scope = (ss.get("scope") or {}).get("name")
                for s in ss.get("spans", []):
                    status = s.get("status") or {}
                    spans.append({
                        "trace_id": s.get("traceId"), "span_id": s.get("spanId"),
                        "parent_span_id": s.get("parentSpanId") or None, "name": s.get("name"),
                        "start_ns": int(s.get("startTimeUnixNano") or 0), "end_ns": int(s.get("endTimeUnixNano") or 0),
                        "status": STATUS.get(status.get("code", 0), "unset"), "status_message": status.get("message"),
                        "attributes": attrs(s.get("attributes")), "resource": resource, "scope": scope,
                        "events": [{"name": e.get("name"), "time_ns": int(e.get("timeUnixNano") or 0),
                                    "attributes": attrs(e.get("attributes"))} for e in s.get("events", [])]})
        for rl in batch.get("resourceLogs", []):
            resource = attrs((rl.get("resource") or {}).get("attributes"))
            for sl in rl.get("scopeLogs", []):
                for r in sl.get("logRecords", []):
                    a = attrs(r.get("attributes"))
                    logs.append({
                        "time_ns": int(r.get("timeUnixNano") or r.get("observedTimeUnixNano") or 0),
                        # OTel events: the LogRecord's EventName field, or the older event.name attribute.
                        "event_name": r.get("eventName") or a.get("event.name"),
                        "body": _value(r.get("body") or {}), "severity": r.get("severityText"),
                        "attributes": a, "resource": resource,
                        "trace_id": r.get("traceId") or None, "span_id": r.get("spanId") or None})
    spans.sort(key=lambda s: (s["start_ns"], s["span_id"] or ""))
    logs.sort(key=lambda r: r["time_ns"])
    return {"spans": spans, "logs": logs, "unreadable_lines": unreadable}


def business_events(parsed: dict) -> list[dict]:
    """Named outcomes the agent reported: span events and OTel log events (S2)."""
    out = []
    for s in parsed["spans"]:
        for e in s["events"]:
            if e["name"] and e["name"] not in SDK_EVENTS:
                out.append({"name": e["name"], "attributes": e["attributes"], "time_ns": e["time_ns"],
                            "via": "span_event", "span": s["name"], "trace_id": s["trace_id"], "span_id": s["span_id"],
                            "resource": s["resource"]})
    for r in parsed["logs"]:
        if r["event_name"]:
            out.append({"name": r["event_name"], "attributes": r["attributes"], "time_ns": r["time_ns"],
                        "via": "log_event", "span": None, "trace_id": r["trace_id"], "span_id": r["span_id"],
                        "resource": r["resource"]})
    return sorted(out, key=lambda e: e["time_ns"])


# --- S8: what must never appear in telemetry --------------------------------------

_PATTERNS = {
    "email address": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "API key": re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{35}|gh[pousr]_[A-Za-z0-9]{36,}|xox[baprs]-[A-Za-z0-9-]{10,})"),
    "bearer token": re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{20,}=*"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}
# Payment card numbers start with 2-6 (ISO/IEC 7812 major industry identifiers for
# cards); requiring that and the Luhn check keeps timestamps and counters out.
_CARD = re.compile(r"\b[2-6](?:[ -]?\d){12,18}\b")


def _luhn(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _strings(obj, path: str):
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _strings(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _strings(v, f"{path}[{i}]")


def leaks(parsed: dict, secrets: list[str] = ()) -> list[dict]:
    """Secrets or raw personal data in span attributes, event attributes or log
    bodies (S8). Reports where and what kind, never the value itself."""
    found = []
    for kind, items in (("span", parsed["spans"]), ("log", parsed["logs"])):
        for item in items:
            where = item.get("name") or item.get("event_name") or kind
            fields = {"attributes": item.get("attributes"), "resource": item.get("resource"),
                      "events": item.get("events"), "body": item.get("body"), "status_message": item.get("status_message")}
            for path, text in _strings(fields, ""):
                hits = [label for label, rx in _PATTERNS.items() if rx.search(text)]
                hits += ["card-like number"] if any(_luhn(re.sub(r"\D", "", m)) for m in _CARD.findall(text)) else []
                hits += ["the run's own credential"] if any(s and s in text for s in secrets) else []
                found += [{"in": f"{kind} {where}", "field": path, "kind": h} for h in hits]
    return found
