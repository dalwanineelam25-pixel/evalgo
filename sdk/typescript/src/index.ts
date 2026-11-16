// EvalGo helper SDK for TypeScript and JavaScript (Node 22.18+): optional conveniences for the
// Integration Spec v0.1 (S1, S2, S8). What counts is what's on the wire, so plain OpenTelemetry
// works just as well (docs/integration-spec-v0.1.md).
//
//   import { configure, toolSpan, businessEvent } from "@evalgo/sdk";
//   configure({ agentId: "refund-helper", serviceVersion: "1.4.0" });
//   const out = await toolSpan("issue_refund", args, async () => refund(args), { callId: block.id });
//   businessEvent("refund_issued", { order_id: args.order_id });
//
// Built on OpenTelemetry JS 3.x (@opentelemetry/sdk-trace; TracerProvider has no register(), so
// the globals are set here: https://github.com/open-telemetry/opentelemetry-js/blob/main/doc/3.x/migration-guide.md).
import { createHash } from "node:crypto";
import { context, trace, SpanKind, SpanStatusCode, type Span } from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import { detectResources, envDetector, resourceFromAttributes } from "@opentelemetry/resources";
import { BatchSpanProcessor, SimpleSpanProcessor, TracerProvider, type SpanExporter } from "@opentelemetry/sdk-trace";

export const VERSION = "0.1.0";
const TRACER = "evalgo-sdk";
type Primitive = string | number | boolean;

const SECRET = [
  /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/,
  /\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{35}|gh[pousr]_[A-Za-z0-9]{36,}|xox[baprs]-[A-Za-z0-9-]{10,})/,
  /\bbearer\s+[A-Za-z0-9._~+/-]{20,}/i,
  /-----BEGIN [A-Z ]*PRIVATE KEY-----/,
];
const CARD = /\b[2-6](?:[ -]?\d){12,18}\b/g;

function luhn(digits: string): boolean {
  let total = 0;
  const parity = digits.length % 2;
  for (let i = 0; i < digits.length; i++) {
    let d = Number(digits[i]);
    if (i % 2 === parity) d = d * 2 > 9 ? d * 2 - 9 : d * 2;
    total += d;
  }
  return total % 10 === 0;
}

function sensitive(v: string): boolean {
  return SECRET.some((rx) => rx.test(v)) || [...v.matchAll(CARD)].some((m) => luhn(m[0].replace(/\D/g, "")));
}

function sortKeys(v: unknown): unknown {
  if (Array.isArray(v)) return v.map(sortKeys);
  if (v && typeof v === "object") {
    return Object.fromEntries(Object.keys(v as object).sort().map((k) => [k, sortKeys((v as Record<string, unknown>)[k])]));
  }
  return v;
}

/** SHA-256 (hex) of the arguments as JSON with sorted keys and no spaces (spec S1). */
export function argsSha256(args: unknown): string {
  return createHash("sha256").update(JSON.stringify(sortKeys(args ?? {}))).digest("hex");
}

/** Attributes safe for telemetry: primitives only, nothing that looks secret or personal. */
export function clean(attributes: Record<string, unknown> = {}): { attrs: Record<string, Primitive>; dropped: number } {
  const attrs: Record<string, Primitive> = {};
  let dropped = 0;
  for (const [k, v] of Object.entries(attributes)) {
    if (typeof v === "number" || typeof v === "boolean" || (typeof v === "string" && !sensitive(v))) attrs[k] = v;
    else dropped++;
  }
  return { attrs, dropped };
}

export interface ConfigureOptions {
  agentId: string;
  serviceName?: string;
  serviceVersion?: string;
  exporter?: SpanExporter; // for tests; otherwise OTLP/HTTP when OTEL_EXPORTER_OTLP_ENDPOINT is set
}

/** Set up tracing for the Integration Spec. Exports nothing unless an endpoint is configured.
 *  The resource keeps OTEL_RESOURCE_ATTRIBUTES, where EvalGo's sandbox puts evalgo.run_id. */
export function configure(opts: ConfigureOptions): TracerProvider {
  const resource = resourceFromAttributes({
    "service.name": opts.serviceName ?? opts.agentId,
    "service.version": opts.serviceVersion ?? "0.0.0",
    "evalgo.agent_id": opts.agentId,
  }).merge(detectResources({ detectors: [envDetector] }));
  const endpoint = process.env.OTEL_EXPORTER_OTLP_ENDPOINT || process.env.OTEL_EXPORTER_OTLP_TRACES_ENDPOINT;
  const spanProcessors = opts.exporter
    ? [new SimpleSpanProcessor({ exporter: opts.exporter })]
    : endpoint
      ? [new BatchSpanProcessor({ exporter: new OTLPTraceExporter() })]
      : [];
  const provider = new TracerProvider({ resource, spanProcessors });
  context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
  trace.setGlobalTracerProvider(provider);
  return provider;
}

/** Mark a tool call failed without throwing (the tool returned an error to the model). */
export function fail(span: Span, kind: string): void {
  span.setAttribute("error.type", kind.replace(/[^\w.-]/g, "_").slice(0, 64) || "error");
  span.setStatus({ code: SpanStatusCode.ERROR });
}

/** One `execute_tool <name>` span around fn. A thrown error marks it ERROR with error.type
 *  (the error's name) and is re-thrown. The arguments are hashed, never recorded. */
export async function toolSpan<T>(name: string, args: unknown, fn: (span: Span) => T | Promise<T>,
                                  opts: { callId?: string; description?: string } = {}): Promise<T> {
  const attributes: Record<string, Primitive> = {
    "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name, "gen_ai.tool.type": "function",
    "evalgo.tool.args_sha256": argsSha256(args),
  };
  if (opts.callId) attributes["gen_ai.tool.call.id"] = opts.callId;
  if (opts.description) attributes["gen_ai.tool.description"] = opts.description.slice(0, 200);
  return trace.getTracer(TRACER, VERSION).startActiveSpan(`execute_tool ${name}`, { kind: SpanKind.INTERNAL, attributes }, async (span) => {
    try {
      return await fn(span);
    } catch (e) {
      fail(span, e instanceof Error ? e.name : "error");
      throw e;
    } finally {
      span.end();
    }
  });
}

/** A business outcome (S2) on the active span, with identifiers only. */
export function businessEvent(name: string, attributes: Record<string, unknown> = {}): void {
  if (!/^[a-z][a-z0-9_.]{1,80}$/.test(name)) throw new Error("event names are lowercase with _ or . (like refund_issued)");
  const { attrs, dropped } = clean(attributes);
  if (dropped) attrs["evalgo.redacted"] = dropped;
  const span = trace.getActiveSpan();
  if (span) {
    span.addEvent(name, attrs);
    return;
  }
  trace.getTracer(TRACER, VERSION).startActiveSpan(`event ${name}`, (own) => {
    own.addEvent(name, attrs);
    own.end();
  });
}
