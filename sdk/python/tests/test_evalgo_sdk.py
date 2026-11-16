"""The Python helper SDK emits exactly what `evalgo verify` checks for S1, S2 and S8: its spans
are encoded to OTLP JSON, as the sandbox's collector writes them, and fed to verify's checks."""

import os

import pytest
from google.protobuf.json_format import MessageToJson
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import evalgo_sdk as evalgo
from evalgo import verify
from evidence import otlp


@pytest.fixture
def spans(monkeypatch):
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "evalgo.run_id=run-123")
    monkeypatch.setattr(trace, "_TRACER_PROVIDER_SET_ONCE", trace.Once())   # allow a fresh provider per test
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", None)
    exporter = InMemorySpanExporter()
    evalgo.configure("refund-helper", service_version="1.4.0", exporter=exporter)
    return exporter


def _otlp(exporter) -> dict:
    line = MessageToJson(encode_spans(exporter.get_finished_spans()), indent=None)
    return otlp.parse([line])


def test_tool_spans_and_events_meet_s1_s2_and_s8(spans):
    with evalgo.tool_span("get_order", {"order_id": "A-1"}, call_id="toolu_1"):
        pass
    with evalgo.tool_span("issue_refund", {"order_id": "A-1", "amount": 25}):
        evalgo.business_event("refund_issued", {"order_id": "A-1", "amount_cents": 2500})
    parsed = _otlp(spans)
    assert verify.check_spans(parsed, "run-123") == ("met", "2 span(s) received, 2 tool call span(s)")
    assert verify.check_events(parsed, {"refund_issued"})[0] == "met"
    assert verify.check_leaks(parsed, [])[0] == "met"
    s = parsed["spans"][1]
    assert s["name"] == "execute_tool issue_refund" and s["resource"]["evalgo.agent_id"] == "refund-helper"
    assert s["attributes"]["evalgo.tool.args_sha256"] == evalgo.args_sha256({"amount": 25, "order_id": "A-1"})
    assert "A-1" not in str(s["attributes"])                       # the arguments never go on the span
    assert parsed["spans"][0]["attributes"]["gen_ai.tool.call.id"] == "toolu_1"


def test_a_failing_tool_is_an_error_span_with_its_type(spans):
    with pytest.raises(TimeoutError):
        with evalgo.tool_span("run_diagnostic", {"device": "LT-1"}):
            raise TimeoutError("slow")
    with evalgo.tool_span("close_case", {}) as span:
        evalgo.fail(span, "rejected")
    parsed = _otlp(spans)
    assert [(s["status"], s["attributes"].get("error.type")) for s in parsed["spans"]] == [("error", "TimeoutError"), ("error", "rejected")]
    assert verify.check_spans(parsed, "run-123")[0] == "met"


def test_secrets_and_personal_data_never_reach_an_event(spans):
    with evalgo.tool_span("send_receipt", {}):
        evalgo.business_event("receipt_sent", {"order_id": "A-1", "email": "jo@example.com", "card": "4111 1111 1111 1111",
                                               "token": "sk-ant-abcdefghijklmnopqrstu", "note": {"nested": 1}})
    parsed = _otlp(spans)
    event = parsed["spans"][0]["events"][0]
    assert event["attributes"] == {"order_id": "A-1", "evalgo.redacted": 4}
    assert verify.check_leaks(parsed, [])[0] == "met"


def test_the_decorator_and_events_outside_a_span(spans):
    @evalgo.tool()
    def get_order(order_id: str) -> str:
        return order_id

    assert get_order(order_id="A-9") == "A-9"
    evalgo.business_event("order_viewed", {"order_id": "A-9"})
    parsed = _otlp(spans)
    assert parsed["spans"][0]["attributes"]["gen_ai.tool.name"] == "get_order"
    assert otlp.business_events(parsed)[0]["name"] == "order_viewed"
    with pytest.raises(ValueError):
        evalgo.business_event("Refund Issued!")


def test_nothing_is_exported_without_an_endpoint(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
    monkeypatch.setattr(trace, "_TRACER_PROVIDER_SET_ONCE", trace.Once())
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", None)
    provider = evalgo.configure("quiet-agent")
    assert provider._active_span_processor._span_processors == ()
    assert os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") is None
