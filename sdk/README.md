# EvalGo helper SDKs (optional)

Conveniences for the [EvalGo Integration Spec v0.1](../docs/integration-spec-v0.1.md): tool spans with the right attribute names and an arguments hash (S1), business events with identifiers only (S2, S8), and an exporter that's off unless `OTEL_EXPORTER_OTLP_ENDPOINT` is set. What counts is what's on the wire: plain OpenTelemetry works just as well (see `examples/`).

| | Python (`sdk/python`) | TypeScript (`sdk/typescript`) |
|---|---|---|
| Set up | `evalgo_sdk.configure(agent_id=…)` | `configure({ agentId })` |
| A tool call | `with evalgo_sdk.tool_span(name, args, call_id=…):` | `await toolSpan(name, args, fn, { callId })` |
| A failed call without an exception | `evalgo_sdk.fail(span, "rejected")` | `fail(span, "rejected")` |
| A business outcome | `evalgo_sdk.business_event("refund_issued", {"order_id": …})` | `businessEvent("refund_issued", { order_id })` |
| Built on | `opentelemetry-sdk`, OTLP/HTTP exporter | OpenTelemetry JS 3.x (`@opentelemetry/sdk-trace`) |
| Tests | `uv run pytest sdk/python/tests` | `cd sdk/typescript && npm ci && npm test` |

Both produce the same arguments hash (SHA-256 of sorted-key JSON with no spaces), and both outputs are checked against `evalgo verify`'s own S1, S2 and S8 checks (`tests/test_integrate.py`, `sdk/python/tests`). Not published to a registry yet: copy the module, or install from this folder.
