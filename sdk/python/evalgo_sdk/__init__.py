"""EvalGo helper SDK for Python: optional conveniences for the Integration Spec v0.1 (S1, S2, S8).

    import evalgo_sdk as evalgo

    evalgo.configure(agent_id="refund-helper", service_version="1.4.0")

    with evalgo.tool_span("issue_refund", args, call_id=block.id):
        ...                                   # an exception marks the span ERROR, with error.type
    evalgo.business_event("refund_issued", {"order_id": order_id})

What counts is what's on the wire, so plain OpenTelemetry works just as well
(docs/integration-spec-v0.1.md). This only saves typing and keeps the attribute names right:
  - configure() exports OTLP over HTTP when OTEL_EXPORTER_OTLP_ENDPOINT is set and nothing
    when it isn't, and keeps OTEL_RESOURCE_ATTRIBUTES (where EvalGo's sandbox puts the run id);
  - tool_span() names the span `execute_tool <tool>` with the GenAI attributes and an arguments
    hash, never the arguments (https://github.com/open-telemetry/semantic-conventions-genai,
    docs/gen-ai/execute-tool.md);
  - business_event() keeps identifiers only: a value that looks like an email, a key, a token
    or a card number is dropped and counted in evalgo.redacted (S8).
"""

import functools
import hashlib
import json
import os
import re
from contextlib import contextmanager

from opentelemetry import trace

__all__ = ["configure", "tool_span", "tool", "business_event", "args_sha256", "clean"]
__version__ = "0.1.0"
TRACER = "evalgo-sdk"

_SECRET = [re.compile(p) for p in (
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",                           # email address
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{35}|gh[pousr]_[A-Za-z0-9]{36,}|xox[baprs]-[A-Za-z0-9-]{10,})",
    r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{20,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
)]
_CARD = re.compile(r"\b[2-6](?:[ -]?\d){12,18}\b")


def args_sha256(args) -> str:
    """SHA-256 (hex) of the arguments as JSON with sorted keys and no spaces (spec S1)."""
    return hashlib.sha256(json.dumps(args, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _luhn(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _sensitive(value) -> bool:
    if not isinstance(value, str):
        return False
    return any(rx.search(value) for rx in _SECRET) or any(_luhn(re.sub(r"\D", "", m)) for m in _CARD.findall(value))


def clean(attributes: dict | None) -> tuple[dict, int]:
    """Attributes safe for telemetry: primitives only, nothing that looks secret or personal."""
    out, dropped = {}, 0
    for k, v in (attributes or {}).items():
        if isinstance(v, bool | int | float) or (isinstance(v, str) and not _sensitive(v)):
            out[str(k)] = v
        else:
            dropped += 1
    return out, dropped


def configure(agent_id: str, service_name: str | None = None, service_version: str = "0.0.0", exporter=None):
    """Set up tracing for the Integration Spec. Exports OTLP/HTTP only when
    OTEL_EXPORTER_OTLP_ENDPOINT is set (or an exporter is given, e.g. in tests)."""
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

    # Resource.create merges OTEL_RESOURCE_ATTRIBUTES and OTEL_SERVICE_NAME; ours come first,
    # so the sandbox's evalgo.run_id (from the environment) is kept.
    resource = Resource.create({"service.name": service_name or agent_id, "service.version": service_version,
                                "evalgo.agent_id": agent_id})
    provider = TracerProvider(resource=resource)
    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    elif os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    return provider


@contextmanager
def tool_span(name: str, args=None, call_id: str | None = None, description: str | None = None):
    """One `execute_tool <name>` span. An exception sets status ERROR and error.type to the
    exception's class, then propagates; a tool that reports failure can call fail(span, kind)."""
    tracer = trace.get_tracer(TRACER, __version__)
    attrs = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name, "gen_ai.tool.type": "function",
             "evalgo.tool.args_sha256": args_sha256(args if args is not None else {})}
    if call_id:
        attrs["gen_ai.tool.call.id"] = call_id
    if description:
        attrs["gen_ai.tool.description"] = description[:200]
    with tracer.start_as_current_span(f"execute_tool {name}", kind=trace.SpanKind.INTERNAL, attributes=attrs,
                                      record_exception=False, set_status_on_exception=False) as span:
        try:
            yield span
        except Exception as e:
            fail(span, type(e).__name__)
            raise


def fail(span, kind: str) -> None:
    """Mark a tool call failed without raising (the tool returned an error to the model)."""
    span.set_attribute("error.type", re.sub(r"[^\w.-]", "_", kind)[:64] or "error")
    span.set_status(trace.Status(trace.StatusCode.ERROR))


def tool(name: str | None = None):
    """Decorator: every call of the function is one tool span; keyword arguments are hashed."""
    def wrap(fn):
        @functools.wraps(fn)
        def inner(*a, **kw):
            with tool_span(name or fn.__name__, kw or list(a)):
                return fn(*a, **kw)
        return inner
    return wrap


def business_event(name: str, attributes: dict | None = None) -> None:
    """A business outcome (S2) on the current span, with identifiers only."""
    if not re.fullmatch(r"[a-z][a-z0-9_.]{1,80}", name):
        raise ValueError("event names are lowercase with _ or . (like refund_issued)")
    attrs, dropped = clean(attributes)
    if dropped:
        attrs["evalgo.redacted"] = dropped
    span = trace.get_current_span()
    if not span.get_span_context().is_valid:      # outside any span: give the event its own
        with trace.get_tracer(TRACER, __version__).start_as_current_span(f"event {name}") as own:
            own.add_event(name, attrs)
        return
    span.add_event(name, attrs)
