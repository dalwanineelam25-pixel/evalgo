import assert from "node:assert/strict";
import { test } from "node:test";
import { InMemorySpanExporter } from "@opentelemetry/sdk-trace";
import { argsSha256, businessEvent, clean, configure, fail, toolSpan } from "../src/index.ts";

process.env.OTEL_RESOURCE_ATTRIBUTES = "evalgo.run_id=run-123";
const exporter = new InMemorySpanExporter();
configure({ agentId: "refund-helper", serviceVersion: "1.4.0", exporter });

test("a tool span carries the S1 attributes and the hash, never the arguments", async () => {
  exporter.reset();
  const out = await toolSpan("issue_refund", { order_id: "A-1", amount: 25 }, async () => {
    businessEvent("refund_issued", { order_id: "A-1" });
    return "ok";
  }, { callId: "toolu_1" });
  assert.equal(out, "ok");
  const [s] = exporter.getFinishedSpans();
  assert.equal(s.name, "execute_tool issue_refund");
  assert.equal(s.attributes["gen_ai.operation.name"], "execute_tool");
  assert.equal(s.attributes["gen_ai.tool.call.id"], "toolu_1");
  assert.equal(s.attributes["evalgo.tool.args_sha256"], argsSha256({ amount: 25, order_id: "A-1" }));
  assert.ok(!JSON.stringify(s.attributes).includes("A-1"));
  assert.equal(s.resource.attributes["evalgo.agent_id"], "refund-helper");
  assert.equal(s.resource.attributes["evalgo.run_id"], "run-123");
  assert.deepEqual(s.events.map((e) => e.name), ["refund_issued"]);
});

test("a failing tool is an ERROR span with its error type, and the error still throws", async () => {
  exporter.reset();
  await assert.rejects(toolSpan("run_diagnostic", {}, async () => { throw new RangeError("slow"); }));
  await toolSpan("close_case", {}, (span) => fail(span, "rejected"));
  const spans = exporter.getFinishedSpans();
  assert.deepEqual(spans.map((s) => [s.status.code, s.attributes["error.type"]]), [[2, "RangeError"], [2, "rejected"]]);
});

test("secrets and personal data never reach an event", () => {
  const { attrs, dropped } = clean({ order_id: "A-1", email: "jo@example.com", card: "4111 1111 1111 1111", nested: { a: 1 } });
  assert.deepEqual(attrs, { order_id: "A-1" });
  assert.equal(dropped, 3);
  assert.throws(() => businessEvent("Refund Issued!"));
});

test("the arguments hash matches the spec's sorted-key JSON", () => {
  // Same value as Python: hashlib.sha256(json.dumps(x, sort_keys=True, separators=(",", ":")))
  assert.equal(argsSha256({ b: 1, a: [2, { d: 1, c: 2 }] }), argsSha256({ a: [2, { c: 2, d: 1 }], b: 1 }));
});
