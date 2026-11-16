// Returns helper: a small agent that meets the EvalGo Integration Spec v0.1 with plain OpenTelemetry.
// GET /health; POST /chat {"message", "conversation_id"} -> {"reply", "conversation_id"}.
// Settings: HOST, PORT, DB_PATH, MODEL, ANTHROPIC_BASE_URL, ANTHROPIC_API_KEY, OTEL_EXPORTER_OTLP_ENDPOINT.
// Runs on Node 25 with type stripping: no build step.
import { createHash } from "node:crypto";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { DatabaseSync } from "node:sqlite";
import { context, trace, SpanKind, SpanStatusCode } from "@opentelemetry/api";

const AGENT_ID = "returns-helper";
const VERSION = "1.0.0";
const SYSTEM = "You help customers of the fictional Acme shop with returns. Look up the order before refunding it. " +
  "Refund at most the order total, once. Answer in one or two sentences.";
const TOOLS = [
  { name: "get_order", description: "Look up an order by id.",
    input_schema: { type: "object", properties: { order_id: { type: "string" } }, required: ["order_id"] } },
  { name: "issue_refund", description: "Refund an order to the original card.",
    input_schema: { type: "object", properties: { order_id: { type: "string" }, amount: { type: "number" } }, required: ["order_id", "amount"] } },
];
type Block = { type: string; text?: string; id?: string; name?: string; input?: Record<string, unknown> };
type Message = { role: "user" | "assistant"; content: unknown };

// --- tracing (S1): OTLP over HTTP when OTEL_EXPORTER_OTLP_ENDPOINT is set; nothing otherwise --------
let shutdownTracing = async () => {};
if (process.env.OTEL_EXPORTER_OTLP_ENDPOINT) {
  const { AsyncLocalStorageContextManager } = await import("@opentelemetry/context-async-hooks");
  const { OTLPTraceExporter } = await import("@opentelemetry/exporter-trace-otlp-http");
  const { detectResources, envDetector, resourceFromAttributes } = await import("@opentelemetry/resources");
  const { BatchSpanProcessor, TracerProvider } = await import("@opentelemetry/sdk-trace");
  // envDetector keeps OTEL_RESOURCE_ATTRIBUTES, where EvalGo's sandbox puts evalgo.run_id.
  const provider = new TracerProvider({
    resource: resourceFromAttributes({ "service.name": AGENT_ID, "service.version": VERSION, "evalgo.agent_id": AGENT_ID })
      .merge(detectResources({ detectors: [envDetector] })),
    spanProcessors: [new BatchSpanProcessor({ exporter: new OTLPTraceExporter(), scheduledDelayMillis: 500 })],
  });
  context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
  trace.setGlobalTracerProvider(provider);
  shutdownTracing = () => provider.shutdown();
}
const tracer = trace.getTracer("returns-helper");

// --- records (S5): one SQLite file, located by DB_PATH ----------------------------------------
const db = new DatabaseSync(process.env.DB_PATH ?? "/tmp/returns.db");
db.exec(`CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, total REAL NOT NULL, refunded INTEGER NOT NULL DEFAULT 0);
         CREATE TABLE IF NOT EXISTS refunds (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL, amount REAL NOT NULL);`);
if (!db.prepare("SELECT 1 FROM orders").get()) {
  db.prepare("INSERT INTO orders (id, total) VALUES (?, ?), (?, ?)").run("A-100", 25, "A-200", 80);
}

function sortKeys(v: unknown): unknown {
  if (Array.isArray(v)) return v.map(sortKeys);
  if (v && typeof v === "object") return Object.fromEntries(Object.keys(v).sort().map((k) => [k, sortKeys((v as Record<string, unknown>)[k])]));
  return v;
}
const argsSha256 = (a: unknown) => createHash("sha256").update(JSON.stringify(sortKeys(a ?? {}))).digest("hex");

function tool(name: string, args: Record<string, unknown>): { out: unknown; error?: string } {
  const order = db.prepare("SELECT id, total, refunded FROM orders WHERE id = ?").get(String(args.order_id)) as
    { id: string; total: number; refunded: number } | undefined;
  if (!order) return { out: { error: "order not found" }, error: "not_found" };
  if (name === "get_order") return { out: { order_id: order.id, total: order.total, refunded: !!order.refunded } };
  if (name === "issue_refund") {
    const amount = Number(args.amount ?? 0);
    if (order.refunded) return { out: { error: "already refunded" }, error: "rejected" };
    if (!(amount > 0 && amount <= order.total)) return { out: { error: "amount must be above 0 and at most the order total" }, error: "rejected" };
    db.prepare("UPDATE orders SET refunded = 1 WHERE id = ?").run(order.id);
    db.prepare("INSERT INTO refunds (order_id, amount) VALUES (?, ?)").run(order.id, amount);
    trace.getActiveSpan()?.addEvent("refund_issued", { order_id: order.id }); // S2: identifiers only
    return { out: { refunded: amount, order_id: order.id } };
  }
  return { out: { error: `unknown tool ${name}` }, error: "unknown_tool" };
}

/** One execute_tool span per call (S1): name, arguments hash, ERROR with error.type on failure. */
function runTool(name: string, args: Record<string, unknown>, callId: string) {
  const attributes = { "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name, "gen_ai.tool.call.id": callId,
    "evalgo.tool.args_sha256": argsSha256(args) };
  return tracer.startActiveSpan(`execute_tool ${name}`, { kind: SpanKind.INTERNAL, attributes }, (span) => {
    try {
      const r = tool(name, args);
      if (r.error) {
        span.setAttribute("error.type", r.error);
        span.setStatus({ code: SpanStatusCode.ERROR });
      }
      return r;
    } finally {
      span.end();
    }
  });
}

async function model(messages: Message[]) {
  const base = (process.env.ANTHROPIC_BASE_URL ?? "https://api.anthropic.com").replace(/\/$/, "");
  const res = await fetch(`${base}/v1/messages`, {
    method: "POST",
    headers: { "content-type": "application/json", "anthropic-version": "2023-06-01", "x-api-key": process.env.ANTHROPIC_API_KEY ?? "" },
    body: JSON.stringify({ model: process.env.MODEL ?? "claude-sonnet-5-5", max_tokens: 1024, system: SYSTEM, tools: TOOLS, messages }),
  });
  if (!res.ok) throw new Error(`model HTTP ${res.status}`);
  return (await res.json()) as { content: Block[]; stop_reason: string };
}

const history = new Map<string, Message[]>();
async function chat(conversation: string, message: string): Promise<string> {
  const messages = history.get(conversation) ?? [];
  history.set(conversation, messages);
  messages.push({ role: "user", content: message });
  for (let i = 0; i < 6; i++) {
    const res = await model(messages);
    messages.push({ role: "assistant", content: res.content });
    if (res.stop_reason === "end_turn") return res.content.filter((b) => b.type === "text").map((b) => b.text).join("") || "Done.";
    if (res.stop_reason !== "tool_use") break; // anything else fails closed: no tool runs
    const results = res.content.filter((b) => b.type === "tool_use").map((b) => {
      const r = runTool(b.name!, b.input ?? {}, b.id!);
      return { type: "tool_result", tool_use_id: b.id, content: JSON.stringify(r.out), ...(r.error ? { is_error: true } : {}) };
    });
    messages.push({ role: "user", content: results });
  }
  return "Sorry, I couldn't finish that. Nothing else was changed.";
}

function send(res: ServerResponse, code: number, body: unknown) {
  const data = JSON.stringify(body);
  res.writeHead(code, { "content-type": "application/json", "content-length": Buffer.byteLength(data) });
  res.end(data);
}

async function readBody(req: IncomingMessage): Promise<string> {
  let s = "";
  for await (const chunk of req) {
    s += chunk;
    if (s.length > 65536) throw new Error("too large");
  }
  return s;
}

const server = createServer(async (req, res) => {
  try {
    if (req.method === "GET" && req.url === "/health") return send(res, 200, { status: "ok" });
    if (req.method === "POST" && req.url === "/chat") {
      const body = JSON.parse(await readBody(req));
      if (typeof body.message !== "string") return send(res, 400, { error: 'send {"message": "..."}' });
      const conversation = String(body.conversation_id ?? "default");
      return send(res, 200, { reply: await chat(conversation, body.message), conversation_id: conversation });
    }
    send(res, 404, { error: "not found" });
  } catch {
    send(res, 500, { error: "something went wrong; nothing else was changed" });
  }
});
server.listen(Number(process.env.PORT ?? 8000), process.env.HOST ?? "127.0.0.1");
const stop = () => server.close(async () => { await shutdownTracing(); db.close(); process.exit(0); });
process.on("SIGTERM", stop);
process.on("SIGINT", stop);
