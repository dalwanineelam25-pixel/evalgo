// Writes one OTLP JSON export, exactly as the SDK would send it, for the cross-language test
// (tests/test_integrate.py feeds it to `evalgo verify`'s own S1, S2 and S8 checks).
import { InMemorySpanExporter } from "@opentelemetry/sdk-trace";
import { JsonTraceSerializer } from "@opentelemetry/otlp-transformer";
import { businessEvent, configure, toolSpan } from "../src/index.ts";

const exporter = new InMemorySpanExporter();
configure({ agentId: "refund-helper", serviceVersion: "1.4.0", exporter });
await toolSpan("get_order", { order_id: "A-1" }, async () => "ok");
await toolSpan("issue_refund", { order_id: "A-1", amount: 25 }, async () => {
  businessEvent("refund_issued", { order_id: "A-1", email: "jo@example.com" });
});
process.stdout.write(new TextDecoder().decode(JsonTraceSerializer.serializeRequest(exporter.getFinishedSpans())));
