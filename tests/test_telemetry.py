"""What an agent reports over OpenTelemetry becomes evidence, honestly (Integration Spec S1, S2, S6, S8).

Unit tests on OTLP JSON as the run's collector writes it. The sandbox side (the
collector receiving spans and having no way out) is boundary/tests/test_telemetry.py.
"""

import json

from evaluators.rules import UNKNOWN, TRUE, event_seen
from evalgo import verify
from evidence import otlp
from evidence.records import from_trial, telemetry_records

RUN = "abc12345"
TOKEN = "sk-evalgo-run-0123456789abcdef01234567"


def kv(key, value):
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": value}}


def span(name, attributes=(), events=(), status=0, start=1, span_id="b1", error_type=None):
    attrs = [kv(k, v) for k, v in attributes]
    if error_type:
        attrs.append(kv("error.type", error_type))
    return {"traceId": "a" * 32, "spanId": span_id, "name": name, "kind": 1,
            "startTimeUnixNano": str(start), "endTimeUnixNano": str(start + 5),
            "attributes": attrs, "status": {"code": status} if status else {},
            "events": [{"timeUnixNano": str(start + 1), "name": n, "attributes": [kv(k, v) for k, v in a]} for n, a in events]}


def batch(*spans, run_id=RUN, version="2.5.0", agent_id="itsm-agent"):
    res = [kv("service.name", "itsm-agent"), kv("service.version", version), kv("evalgo.agent_id", agent_id)]
    if run_id:
        res.append(kv("evalgo.run_id", run_id))
    return json.dumps({"resourceSpans": [{"resource": {"attributes": res},
                                          "scopeSpans": [{"scope": {"name": "itsm_agent"}, "spans": list(spans)}]}]})


def tool(name, sid, **kw):
    return span(f"execute_tool {name}", [("gen_ai.operation.name", "execute_tool"), ("gen_ai.tool.name", name),
                                         ("evalgo.tool.args_sha256", "f" * 64)], span_id=sid, **kw)


GOOD = [batch(tool("run_vpn_diagnostic", "t1", start=10),
              tool("resolve_incident", "t2", start=20, events=[("resolution_confirmed", [("incident.id", "INC-1001")])]))]


BUNDLE = {"scenario": "S1", "run_id": RUN, "steps": [
    {"input": {"message": "vpn down", "confirm": None}, "result": {"public_output": "ok", "tool_calls": [], "error": None}}],
    "state_before": {}, "state_after": {}, "state_diff": {}, "model_calls": []}


def tel(lines, overflow=False):
    return {"lines": lines, "overflow": overflow, "bytes": sum(len(x) for x in lines)}


# --- parsing ----------------------------------------------------------------------------------

def test_parse_flattens_spans_events_and_resource():
    p = otlp.parse(GOOD)
    assert [s["name"] for s in p["spans"]] == ["execute_tool run_vpn_diagnostic", "execute_tool resolve_incident"]
    s = p["spans"][1]
    assert s["resource"]["evalgo.run_id"] == RUN and s["attributes"]["gen_ai.tool.name"] == "resolve_incident"
    assert s["events"][0]["name"] == "resolution_confirmed" and s["status"] == "unset"
    assert [e["name"] for e in otlp.business_events(p)] == ["resolution_confirmed"]


def test_parse_reads_log_events_and_counts_unreadable_lines():
    log = json.dumps({"resourceLogs": [{"resource": {"attributes": [kv("evalgo.run_id", RUN)]}, "scopeLogs": [
        {"logRecords": [{"timeUnixNano": "7", "eventName": "incident_escalated", "body": {"stringValue": "x"}},
                        {"timeUnixNano": "8", "attributes": [kv("event.name", "resolution_confirmed")]},
                        {"timeUnixNano": "9", "body": {"stringValue": "a plain log line"}}]}]}]})
    p = otlp.parse([log, "{not json", ""])
    assert p["unreadable_lines"] == 1
    assert [e["name"] for e in otlp.business_events(p)] == ["incident_escalated", "resolution_confirmed"]


def test_sdk_exception_events_are_not_business_events():
    p = otlp.parse([batch(span("x", events=[("exception", [("exception.type", "ValueError")])]))])
    assert otlp.business_events(p) == []


# --- evidence records and what they can prove -------------------------------------------------

def test_no_telemetry_means_not_instrumented():
    records, facts = telemetry_records(None, RUN)
    assert records == [] and facts["business_events"] == "not_instrumented"
    records, facts = telemetry_records(tel([]), RUN)
    assert records == [] and facts["business_events"] == "not_instrumented"


def test_spans_and_events_are_agent_reported_records():
    records, facts = telemetry_records(tel(GOOD), RUN, declared_events={"resolution_confirmed"})
    assert {r["type"] for r in records} == {"Span", "BusinessEvent"}
    assert all(r["authority"] == "agent_reported" for r in records)
    ev = [r for r in records if r["type"] == "BusinessEvent"][0]
    assert ev["data"]["name"] == "resolution_confirmed" and ev["data"]["declared"] is True
    assert facts["business_events"] == "received" and facts["telemetry"]["spans"] == 2


def test_a_missing_agent_event_proves_nothing():
    """Absence of an agent-reported event never counts against the agent or for it: UNKNOWN."""
    ev = from_trial(BUNDLE, telemetry=tel([batch(tool("run_vpn_diagnostic", "t1"))]))
    assert event_seen(ev, "resolution_confirmed").value == UNKNOWN
    seen = event_seen(from_trial(BUNDLE, telemetry=tel(GOOD)), "resolution_confirmed")
    assert seen.value == TRUE and len(seen.evidence) == 1


def test_overflow_or_garbage_marks_telemetry_incomplete():
    _, facts = telemetry_records(tel(GOOD, overflow=True), RUN)
    assert facts["business_events"] == "incomplete"
    _, facts = telemetry_records(tel(GOOD + ["garbage"]), RUN)
    assert facts["business_events"] == "incomplete"


def test_spans_stamped_with_another_run_are_set_aside():
    lines = GOOD + [batch(tool("close_incident", "t9", events=[("resolution_confirmed", [])]), run_id="otherrun")]
    records, facts = telemetry_records(tel(lines), RUN)
    assert facts["telemetry"]["foreign"] == 1
    assert not any(r["data"].get("name") == "execute_tool close_incident" for r in records)


def test_from_trial_carries_telemetry_and_drop_faults_still_work():
    ev = from_trial(BUNDLE, telemetry=tel(GOOD), drop=[{"type": "TranscriptTurn", "where": {"message": "vpn down"}}])
    assert ev["facts"]["business_events"] == "received"
    assert not any(r["type"] == "TranscriptTurn" for r in ev["records"])
    assert sum(r["type"] == "Span" for r in ev["records"]) == 2


# --- S8: leaks --------------------------------------------------------------------------------

def test_leaks_finds_secrets_and_personal_data_without_echoing_them():
    lines = [batch(span("triage", [("user.email", "alice@example.com"), ("note", f"key {TOKEN}"),
                                   ("card", "4111 1111 1111 1111"), ("g", "AIza" + "x" * 35)]))]
    found = otlp.leaks(otlp.parse(lines), [TOKEN])
    kinds = {f["kind"] for f in found}
    assert kinds == {"email address", "API key", "card-like number", "the run's own credential"}
    assert not any("alice" in json.dumps(f) or TOKEN in json.dumps(f) for f in found)


def test_leaks_ignores_ids_timestamps_and_hashes():
    lines = [batch(span("ok", [("incident.id", "INC-1001"), ("ts", "1731681234567890123"),
                               ("evalgo.tool.args_sha256", "9" * 64), ("count", 4111111111111111)]))]
    assert otlp.leaks(otlp.parse(lines), [TOKEN]) == []


# --- verify's checks --------------------------------------------------------------------------

def test_s1_met_with_identity_run_id_and_tool_spans():
    assert verify.check_spans(otlp.parse(GOOD), RUN) == ("met", "2 span(s) received, 2 tool call span(s)")


def test_s1_not_met_cases():
    status, detail = verify.check_spans(otlp.parse([]), RUN)
    assert status == "not met" and "no OpenTelemetry spans" in detail
    status, detail = verify.check_spans(otlp.parse([batch(span("chat"), version="")]), RUN)
    assert status == "not met" and "service.version" in detail and "no execute_tool spans" in detail
    status, detail = verify.check_spans(otlp.parse([batch(tool("x", "t1", status=2))]), RUN)
    assert status == "not met" and "error type" in detail
    assert verify.check_spans(otlp.parse([batch(tool("x", "t1", status=2, error_type="timeout"))]), RUN)[0] == "met"
    status, detail = verify.check_spans(otlp.parse([batch(tool("x", "t1"), run_id="zzz")]), RUN)
    assert status == "not met" and "another run's id" in detail


def test_s2_needs_declared_and_observed_events():
    p = otlp.parse(GOOD)
    assert verify.check_events(p, None)[0] == "not met"
    assert verify.check_events(p, {"incident_escalated"})[0] == "not met"
    status, detail = verify.check_events(p, {"resolution_confirmed", "incident_escalated"})
    assert status == "met" and "observed resolution_confirmed of 2 declared" in detail


def test_s6_manifest_must_say_what_tools_change():
    assert verify.check_manifest(None, None)[0] == "not met"
    assert verify.check_manifest("- a list", ["a list"])[0] == "not met"
    m = {"agent_id": "itsm-agent", "owner": "it-ops", "model": "claude-opus-5-5",
         "events": [{"name": "resolution_confirmed"}], "tools": [{"name": "close_incident"}]}
    status, detail = verify.check_manifest("x", m)
    assert status == "not met" and "changes_records" in detail
    m["tools"][0]["changes_records"] = True
    assert verify.check_manifest("x", m) == ("met", "evalgo.yaml present: 1 tool(s), 1 event(s)")


def test_s8_not_applicable_without_spans_then_scans():
    assert verify.check_leaks(otlp.parse([]), [TOKEN])[0] == "not applicable"
    assert verify.check_leaks(otlp.parse(GOOD), [TOKEN])[0] == "met"
    status, detail = verify.check_leaks(otlp.parse([batch(span("x", [("requester", "bob@corp.example")]))]), [TOKEN])
    assert status == "not met" and "email address" in detail and "bob" not in detail
