---
name: evalgo-integrate
description: Connect an AI agent repo to EvalGo by applying the EvalGo Integration Spec from a gap brief, without changing business logic. Use when the user says "integrate with EvalGo", "apply the EvalGo gap brief", "fix evalgo verify", or pastes an evalgo-gap-brief/v0 JSON.
---

# Apply an EvalGo gap brief

EvalGo never writes into your repo. It runs `evalgo verify`, which checks the agent against the Integration Spec (S1–S8) and writes a **gap brief** (`evalgo-gap-brief/v0`). You, in the developer's own repo and with their review, make the changes the brief asks for. Then `evalgo verify` checks the result.

## Rules (non-negotiable)

1. **Never change business logic or tool behaviour.** Only add what the brief asks for: configuration, instrumentation, events, a manifest, a CI step.
2. **One gap at a time, smallest change.** Prefer configuration over code, and existing libraries over new ones (OpenTelemetry for traces).
3. **No test-mode branches.** The agent must behave the same in EvalGo's sandbox and in production; only bindings change (S3).
4. **No secrets or personal data** in spans, events or the manifest (S8).
5. Run the repo's own tests after each change, and report the real result.
6. Open the change as a pull request from the developer's account. Never merge it yourself.

## Steps

1. Read the gap brief (the user pastes it, or it's at `results/verify/<agent>-gap-brief.json`). List the gaps back to the user in plain words.
2. For each gap, find where the change belongs (search the repo; read the README and config loading first).
3. Apply the fix for that requirement:
   - **S1 traces:** add OpenTelemetry auto-instrumentation for the framework and the HTTP client, plus one span per tool call with `evalgo.agent_id`, `evalgo.run_id`, `tool.name`, `tool.args_sha256`, `tool.status`. Export with OTLP to `OTEL_EXPORTER_OTLP_ENDPOINT`. Leave it off when the variable is unset.
   - **S2 business events:** emit a span event (or log record) named after the outcome (e.g. `resolution_confirmed`) where that outcome is decided, and declare it in `evalgo.yaml`.
   - **S3 bindings:** move hard-coded URLs, DB paths and endpoints into configuration with the current value as the default.
   - **S5 state access:** for each record-changing tool, document the store it changes in `evalgo.yaml` (kind, location).
   - **S6 manifest:** write `evalgo.yaml` (agent id, owner, tools with `changes_records`, events, model, prompt files, knowledge sources).
   - **S7 CI:** add the job from EvalGo's `ci/evalgo-gate.yml` template, which fails on anything but a signed GO for this build.
4. Run the repo's tests. Show the diff, separated by gap.
5. Tell the user to run `evalgo verify <agent>` and to open the PR.
