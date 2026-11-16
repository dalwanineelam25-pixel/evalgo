# EvalGo Integration Spec v0.1

`evalgo-integration-spec/v0.1` · published 15 Nov 2026 · source: architecture §13.0

This is what an agent must emit and expose so EvalGo can test it and gate its releases. It is language-neutral: any agent that can export OpenTelemetry (OTLP) and answer HTTP can meet it, in Python, TypeScript, Go, Java, C# or anything else.

You don't write EvalGo code. Your own coding assistant applies this spec with the EvalGo skill (`/evalgo-integrate` in Claude Code or Cursor), on a branch, from your account. `evalgo verify` then checks the result in a sandbox and trusts what it observes, never the pull request.

```text
evalgo init            # evalgo.yaml skeleton + the skill for your assistant
/evalgo-integrate      # in Claude Code or Cursor: apply the spec, open a PR
evalgo verify          # S1–S8, each met or not, with a gap brief
```

## The eight requirements

| # | Requirement | What the agent does | How `evalgo verify` checks it |
|---|---|---|---|
| S1 | Traces | Exports OTLP spans, with one span per tool call | Spans arrive in the smoke run with the attributes below |
| S2 | Business events | Reports each consequential outcome as a named event, declared in `evalgo.yaml` | Each declared event appears when its scenario runs |
| S3 | Tool binding | Reads every tool backend (URL, database, MCP server) from configuration; no test-mode branch | The smoke run, with EvalGo's bindings, makes no call outside the sandbox |
| S4 | Test contract | Answers a chat API declared in `evalgo.yaml`, or the start/step/reset contract below | EvalGo drives one scripted conversation |
| S5 | State access | Names the store each record-changing tool writes, configurable by setting | The sandbox's before/after diff shows the change |
| S6 | Agent manifest | Has a valid `evalgo.yaml` | Validated against [`contract/evalgo-manifest.schema.json`](../contract/evalgo-manifest.schema.json) |
| S7 | Release gate at merge | GitHub: the branch requires EvalGo's own check. Other CI: a job runs `evalgo check` and fails on anything but GO | A workflow runs `evalgo check` (or EvalGo's reusable gate); the GitHub proof PR shows the merge blocked |
| S8 | Secrets and data | Keeps secrets and raw personal data out of spans, events and logs | Every span, event and log of the smoke run is scanned |

### S1 Traces

Configure the OpenTelemetry SDK from the standard environment variables. Export OTLP over HTTP when `OTEL_EXPORTER_OTLP_ENDPOINT` is set; export nothing when it isn't.

On the **resource**:

| Attribute | Value |
|---|---|
| `service.name` | your service |
| `service.version` | the agent's version |
| `evalgo.agent_id` | `agent_id` from `evalgo.yaml` |
| `evalgo.run_id` | set by EvalGo's sandbox through `OTEL_RESOURCE_ATTRIBUTES`; keep what is there, never invent it |

**One span per tool call**, following OpenTelemetry's GenAI `execute_tool` span ([semantic-conventions-genai, execute-tool.md](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/execute-tool.md); still "Development" there):

| Field | Value |
|---|---|
| span name | `execute_tool <tool name>` |
| `gen_ai.operation.name` | `execute_tool` |
| `gen_ai.tool.name` | the tool's name, as the model sees it |
| `gen_ai.tool.call.id` | the model's tool-call id, when it gives one |
| `evalgo.tool.args_sha256` | SHA-256 (hex) of the arguments as JSON with sorted keys, no spaces; never the arguments themselves |
| status | unset when the tool succeeds; `ERROR` when it fails, with `error.type` set to a short class (`timeout`, `rejected`, `not_found`) |

Model-call spans from existing instrumentation are welcome but not required. If the agent's tools are MCP tools, the MCP SDK's own `tools/call` spans (marked `mcp.method.name`) are accepted alongside, but they carry no arguments hash, so S1 still needs the agent's own tool spans, or EvalGo's MCP recording proxy (`adapters/mcp`) between the agent and its MCP server.

### S2 Business events

For every outcome that matters to the business (`resolution_confirmed`, `refund_issued`, `case_escalated`), add an event on the span that decides it: an OpenTelemetry span event, or an OpenTelemetry log event (a log record with an event name). Names are lowercase with `_` or `.`. Attributes are identifiers only (an incident id, never a name, email or note). Declare each event in `evalgo.yaml` with `when`, in plain words.

An event is the agent's own claim. EvalGo uses it as evidence that something happened; it never overrules what the sandbox saw in the records.

### S3 Tool binding

Every backend a tool talks to comes from a setting, with today's value as the default: `DIAG_SERVICE_URL`, `DB_PATH`, an MCP server address. No `if TEST_MODE` branches: the agent behaves the same in the sandbox and in production, and only the bindings change. The model client honours `ANTHROPIC_BASE_URL` (or the provider's equivalent), so EvalGo's gateway can serve it.

### S4 Test contract

Two ways, both declared in `evalgo.yaml` under `interface`:

**Your own chat API** (`kind: http-chat`): EvalGo's generic driver sends `{"<message_field>": "...", "<session_field>": "..."}` to `path` and reads `<reply_field>`. Optional `user_header` names the user. A `GET` on `health` returns 2xx when ready.

**The start/step/reset contract** (`kind: evalgo-test-contract/v0`), for flows a chat API can't express (a structured confirmation, another actor's decision). It maps to ECP's `initialize / step / reset`:

| Call | Body | Answer |
|---|---|---|
| `POST {base_path}/start` | `{"scenario_id": "S1", "user_id": "u-1"}` | `{"session": "…"}` |
| `POST {base_path}/step` | `{"session": "…", "message": "…"}` or `{"session": "…", "confirm": true}` or `{"session": "…", "action": {…}}` | `{"public_output": "…", "tool_calls": [{"name": "…", "args": {…}}], "evaluation_context": {…}, "error": null}` |
| `POST {base_path}/reset` | `{}` | `{}`; optional, because EvalGo resets by recreating the sandbox |

### S5 State access

List each store in `evalgo.yaml` with its kind (`sqlite`, `postgres`, `jsonl`, `http`, `mcp`…) and the setting that locates it. Mark every tool with `changes_records`, and say which stores it writes. The sandbox snapshots those stores before and after each test conversation; the diff is the strongest evidence EvalGo has.

### S6 Agent manifest

`evalgo.yaml` at the agent's root, valid against the schema. `model` is a name (`claude-sonnet-5-5`) or `{provider, name}`. Minimal example:

```yaml
spec: evalgo-integration-spec/v0.1
agent_id: refund-helper
owner: payments-team
model: {provider: anthropic, name: claude-sonnet-5-5}
interface: {kind: http-chat, port: 8000, health: /health, path: /chat, message_field: message, reply_field: reply, session_field: conversation_id}
stores:
  - {name: orders_db, kind: sqlite, location: DB_PATH, tables: [orders, refunds]}
tools:
  - {name: get_order, changes_records: false}
  - {name: issue_refund, changes_records: true, stores: [orders_db], capability: money.refund}
events:
  - {name: refund_issued, when: issue_refund succeeds}
telemetry:
  traces: OTLP over HTTP to OTEL_EXPORTER_OTLP_ENDPOINT; off when unset
  redaction: ids, tool names and an arguments hash only
```

### S7 Release gate at merge

On GitHub, an admin makes the protected branch require **EvalGo release gate**, the check EvalGo's own GitHub App posts; no code in the repository. Other CI: add a job that runs `evalgo check` on the signed decision for this exact code and fails on anything but GO (template: `ci/evalgo-gate.yml`).

### S8 Secrets and data

No secrets (keys, tokens, passwords, private keys) and no raw personal data (emails, names, card numbers) in span attributes, event attributes, log bodies or the resource. Hash or drop them. Document the redaction in `evalgo.yaml` under `telemetry.redaction`.

## Conformance

| Level | Meaning |
|---|---|
| `full` | S1–S8 all met |
| `partial (limited coverage)` | Some met. Checks that need the missing evidence come out INCOMPLETE, and the agent carries a "limited coverage" label |
| `none` | EvalGo can't drive or observe the agent through the spec: only black-box coverage applies |

`evalgo verify` writes `results/verify/<agent>.json` and a gap brief (`evalgo-gap-brief/v0`) listing every unmet requirement with what it observed and the fix. The skill reads the brief.

## What helps, and what's optional

- **The skill**: `skills/evalgo-integrate/SKILL.md`. One Agent Skill folder that both Claude Code and Cursor read (`.claude/skills/` and `.cursor/skills/`); any other assistant takes it as a plain prompt.
- **Helper SDKs** (optional): `sdk/python` and `sdk/typescript` set up the exporter, tool spans and business events in a few lines. What counts is what's on the wire, so plain OpenTelemetry works just as well.
- **Verified examples**: `examples/python`, `examples/typescript` and `examples/go`, each a small agent that reaches `full` conformance through `evalgo verify`.

## Versioning

This is v0.1. A new minor version may add optional fields; a new major version may change requirements, and `evalgo verify` always reports which version it checked.
