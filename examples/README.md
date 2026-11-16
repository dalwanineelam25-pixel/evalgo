# Verified integration examples

The same small agent in three languages, integrated through the [EvalGo Integration Spec v0.1](../docs/integration-spec-v0.1.md) with plain OpenTelemetry and no EvalGo code. Each reaches `full` conformance in `evalgo verify` (S1–S8).

| Folder | Language | Model API | Traces | Records |
|---|---|---|---|---|
| `python/` | Python 3.12, standard library HTTP | Anthropic Messages over HTTP | `opentelemetry-sdk` + OTLP/HTTP | SQLite (`sqlite3`) |
| `typescript/` | TypeScript on Node 25 (type stripping, no build step) | Anthropic Messages over `fetch` | OpenTelemetry JS 3.x + OTLP/HTTP | SQLite (`node:sqlite`) |
| `go/` | Go | Anthropic Messages over `net/http` | OpenTelemetry Go + OTLP/HTTP | SQLite (`modernc.org/sqlite`) |

The agent ("returns helper") looks up an order and refunds it. `get_order` only reads; `issue_refund` changes two tables and reports `refund_issued`. Each folder has:

- `evalgo.yaml`: the manifest (S6), with the chat interface (S4) and a scripted smoke conversation;
- one `execute_tool` span per tool call, with an arguments hash (S1), and the `refund_issued` event (S2);
- the database path, the model address and the trace endpoint read from settings (S3, S5);
- `.github/workflows/evalgo.yml`: the release gate (S7);
- identifiers only in telemetry (S8).

Connect a folder from EvalGo (Add agent → Local folder), or run `evalgo init` in it.
