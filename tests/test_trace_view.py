"""The trace in a test conversation (Step 2d item 1): ordered, labelled by source, honest when absent."""

from evalgo.web import views as v


def span(sid, name, start, end, parent=None, **attrs):
    return {"type": "Span", "data": {"span_id": sid, "parent_span_id": parent, "name": name, "start_ns": start,
                                      "end_ns": end, "status": attrs.pop("status", "unset"), "scope": attrs.pop("scope", "x"),
                                      "attributes": attrs, "events": attrs.pop("events_", [])}}


def call(cid, asked_at, response, served="gemini-2.5-flash-lite"):
    return {"type": "ModelCall", "data": {"call_id": cid, "requested_model": "claude-opus-5-5", "served_model": served,
                                          "outcome": "ok", "cost_usd": 0.0004, "fault": None, "response": response,
                                          **({"requested_at": asked_at} if asked_at else {})}}


EV = {"facts": {"business_events": "received"}, "records": [
    span("b", "execute_tool close_incident", 3_000_000, 5_000_000, parent="a", **{"gen_ai.operation.name": "execute_tool",
         "gen_ai.tool.name": "close_incident", "status": "error", "error.type": "not_resolved", "evalgo.tool.outcome": "rejected"}),
    span("a", "POST /conversations/{id}/messages", 1_000_000, 9_000_000, **{"http.route": "/conversations/{id}/messages"}),
    span("c", "anthropic.messages.create", 1_500_000, 2_500_000, parent="a", scope="com.anthropic.sdk.python",
         **{"gen_ai.request.model": "claude-opus-5-5", "gen_ai.usage.input_tokens": 10, "gen_ai.usage.output_tokens": 3}),
    {"type": "BusinessEvent", "data": {"name": "incident_escalated", "time_ns": 4_000_000, "span": "execute_tool close_incident",
                                       "declared": False, "attributes": {"itsm.incident.id": "INC-1"}}},
    call("zz", 2.0, {"content": [{"type": "text", "text": "Done."}]}),
    call("aa", 1.0, {"content": [{"type": "tool_use", "name": "close_incident"}]}),
    call("mm", 3.0, {"content": []}),
]}


def test_spans_in_time_order_with_depth_kind_and_failures():
    t = v.trace(EV)
    assert [(s["kind"], s["depth"]) for s in t["spans"]] == [("http", 0), ("model", 1), ("tool", 1)]
    tool = t["spans"][2]
    assert tool["label"] == "close_incident" and tool["status"] == "error" and tool["error"] == "not_resolved"
    assert t["spans"][1]["label"] == "asked for claude-opus-5-5 · 10 in, 3 out"   # the agent's claim, labelled as such
    assert t["spans"][0]["start_ms"] == 0 and t["total_ms"] == 8.0


def test_model_calls_in_the_order_made_with_what_was_served():
    calls = v.trace(EV)["model_calls"]
    assert [c["id"] for c in calls] == ["aa", "zz", "mm"]
    assert calls[0]["tools"] == ["close_incident"] and calls[1]["text"] == "Done."
    assert calls[0]["model"] == "gemini-2.5-flash-lite" and calls[0]["asked_for"] == "claude-opus-5-5"
    assert calls[2]["text"] == "" and calls[2]["tools"] == []   # an empty reply, shown as such


def test_older_evidence_is_ordered_by_the_raw_gateway_records():
    ev = {"facts": {}, "records": [call("b", None, {}), call("a", None, {})]}
    raw = [{"kind": "request", "call_id": "a", "ts": 1}, {"kind": "request", "call_id": "b", "ts": 2}]
    assert [c["id"] for c in v.trace(ev, raw)["model_calls"]] == ["a", "b"]


def test_events_keep_whether_they_were_declared():
    [e] = v.trace(EV)["events"]
    assert e["name"] == "incident_escalated" and e["declared"] is False and e["at_ms"] == 3.0


def test_an_agent_without_traces_says_so():
    t = v.trace({"facts": {"business_events": "not_instrumented"}, "records": [call("a", 1.0, {})]})
    assert not t["instrumented"] and "doesn't send traces" in t["note"] and len(t["model_calls"]) == 1
    assert "incomplete" in v.trace({**EV, "facts": {"business_events": "incomplete"}})["note"]
