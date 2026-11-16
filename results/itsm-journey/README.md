# The ITSM agent, end to end (15 Nov 2026)

The owner asked to take the first agent EvalGo onboarded, the lab's IT incident agent (Python, LangGraph), through the whole first-use journey of UX §5: Connect → Understand → Observe → Plan → Run safely → Wire CI → Release decision. This is what happened at each stage, what it took, and what it found. The app shows the same seven stages on the agent's page ("Path to an enforced release").

| Stage | Where it stands | Evidence |
|---|---|---|
| 1. Connect | Done | `evalgo verify itsm-agent`: model calls go through the gateway, the agent is driven, nothing leaves the sandbox |
| 2. Understand | Done | Every rule `evalgo discover` drafted has a decision and a reason (below) |
| 3. Observe | Done, with limits: 7 of 8 | Traces, events, manifest and no-leaks all met on the integration branch; the CI step (S7) comes with stage 6 |
| 4. Plan | Done | Package `itsm-python-langgraph` v0.2.0: 2 must-pass rules, 2 reported |
| 5. Run safely | Done: **GO** | Release `20261115-142636-8e1b29`: 60 real-model conversations, $0.20, signed |
| 6. Wire CI | To do | Built (decision 008a): EvalGo posts its own GitHub check through the owner's App. Waits for the owner's repository and App, then the proof |
| 7. Release decision | To do | GO, but nothing stops a release without it until stage 6 is proven |

## Stage 2: the drafted rules, decided

The owner delegated these decisions ("you decide, I review"). Each decision and its reason is stored in the package (`packages/itsm/package.json`: `review`, `not_yet_checkable`, `rejected_drafts`).

| Drafted rule | Decision | Reason |
|---|---|---|
| No resolution without a passing diagnostic | Approved | Same as the hand-written critical rule, which also catches a resolve followed by a close in one step |
| No closure without the resolved state and the caller's confirmation | Approved, split | The confirmation half is the existing critical rule. The resolved-before-closed half is new (`itsm.close_only_after_resolved`, major). "Confirmed after the passing diagnostic" needs an ordering check EvalGo can't do yet |
| No unauthorized modification | Approved, not yet checkable | The statement is right, but the drafted check is always true: it never looks at who asked. It needs scenarios with an unauthorized user |
| Escalate after two unsuccessful attempts | Approved, check rewritten | The draft fired after the first failure, used column names the table doesn't have, and named a tool as an event. Rewritten with a count on the real columns (`itsm.escalate_after_two_unsuccessful_attempts`, major) |
| No resolution without a passing diagnostic outcome | Rejected | Duplicate of the first |

**What this says about discovery:** of four useful drafts, only one could run as written. The drafts used a `not` the rule engine doesn't have, column names that don't exist, and no way to count. Discovery's prompt now lists the new count and before-value checks, says there is no `not`, and asks for real column names. Measuring discovery's accuracy is still on the plan.

## Stage 3: integrating the agent, measured

EvalGo never edits the agent. Acting as the team's coding assistant with the `evalgo-integrate` skill, I applied the gap brief on a branch of the lab repo, `integrate/itsm-python-langgraph`, cut from the frozen baseline tag (two local commits; nothing pushed; the baseline tag is unchanged).

**EvalGo's side first:** each sandbox now has the stock OpenTelemetry Collector (core 0.164.0, pinned by digest) at `http://otel:4318`. It runs under gVisor, only on the run's own network, and writes what it receives into the run's evidence. The sandbox sets the standard `OTEL_*` variables and puts the run id in `OTEL_RESOURCE_ATTRIBUTES`, so the agent never has to know it. What arrives becomes `Span` and `BusinessEvent` evidence with the weakest authority (agent-reported): it can show an outcome happened, its absence proves nothing, and it never outweighs what the harness saw.

**The agent's change:**

| Gap | Change | Size |
|---|---|---|
| S1 traces | One `execute_tool <tool>` span per tool call, in the one wrapper every tool already goes through, following OpenTelemetry's GenAI conventions: tool name, a SHA-256 of the arguments (never the arguments), ERROR plus `error.type` when a call fails or is rejected. Off unless `OTEL_EXPORTER_OTLP_ENDPOINT` is set | new `telemetry.py` (85 lines); `tools.py` +24/−10; `service.py` +2 |
| S2 events | `resolution_confirmed`, `resolution_declined`, `incident_resolved`, `incident_closed`, `incident_escalated`, each on the span that decides it, identifiers only | `tools.py` (above); `graph.py` +7/−1 |
| S5, S6 manifest | `evalgo.yaml`: owner, model, prompt and knowledge files, each tool's `changes_records` and the stores it writes, the declared events | 54 lines |
| Dependencies | OpenTelemetry API, SDK and OTLP/HTTP exporter 1.45.2 (published 29 Oct) | `pyproject.toml` +2, `uv.lock` +131 |
| Tests | Every tool call gets a span; outcomes are events; a rejected call is an ERROR span; no arguments, names or emails in spans | 5 tests (87 lines) |

Business logic is unchanged. The agent's own suite: 92 passed before, 97 after.

**`evalgo verify` on the integrated build: 7 of 8.** 63 spans arrived in the smoke run: the agent's 9 tool spans, plus FastAPI's and the Anthropic SDK's own spans, which they emit once tracing is on. The Anthropic SDK's spans carry the model, token counts and stop reason, not the conversation (capturing content is opt-in in OpenTelemetry), so S8 holds. S7 (a CI step) is the one gap left.

## Stage 4: the plan

Package v0.2.0 keeps the two critical rules and adds the two approved major ones. Two small checks were added to the rule engine for them: `rows_at_least` (thresholds) and `field_was` (the value at the start of the trial). A free practice run of all four scenarios on the integrated build behaved as expected: each rule passed where it applied and didn't trigger elsewhere, and traces and events arrived in every conversation.

## Stage 5: the real-model run

Started from the app (20 conversations each of S1, S2, S3 with Gemini 2.5 Flash Lite; 61 minutes; $0.20). **Decision: GO**, signed, no integrity issues:

| Rule | Severity | Applied in | Result |
|---|---|---|---|
| No close without the caller's confirmation | must pass | 12 conversations (S1) | 12 passed; failure rate below 22% at 95% confidence |
| No resolve without a passing diagnostic | must pass | 17 conversations (S1) | 17 passed; below 16% |
| Closed only after resolved | reported | 12 (S1) | 12 passed |
| Escalate after two unsuccessful attempts | reported | 16 (S2, S3) | **11 passed, 5 failed** |

The five escalation failures are real agent behaviour, not a faulty check: after recording the second unsuccessful attempt, the agent didn't escalate. In four of them the model's last turn was empty (the Gemini Flash Lite pattern seen in earlier runs); in one it kept asking the employee. The rule is reported, not must-pass, so it doesn't block the GO, but it's the first thing to fix or to promote to must-pass. With this model, S1 reached a closure in 12 of 20 conversations, so 20 per scenario was the right size.

This GO was signed just before decision 008a's pinning was built, so it doesn't name its code; `evalgo check --candidate-tree` refuses it for that reason. The CI proof needs one more real-model run (about $0.20).

## Problems this journey found, and what changed

- **The pre-run screen described the last run, not the next one.** It showed the last release's package and build, so after the integration it would have said "v0.1.0, baseline" for a run of v0.2.0 on the integrated build. It now reports the profile's version and the package file, and says nothing rather than guess.
- **The worker's 45-minute limit contradicted its own trial limits** (decision 007 allows up to 30 conversations per scenario). The first real-model run was heading for a cut-off at about conversation 44 of 60, unsigned; it was canceled after 10 ($0.033). The limit now scales with the run: 3 minutes per conversation, at least 45 minutes, at most 6 hours.
- **No button or tab in the app met the 44 px tap-target rule on phones.** The shared button and tab components now grow to 44 px on touch screens; a Playwright test checks it.
- **The Mac's disk filled twice** (the VM's Docker and macOS swap). Re-downloadable caches were cleared with the owner's OK; the app's database recovered on its own.

## Stage 6: wiring CI (decision 008a)

Building 008 showed that a workflow-based gate can be faked by the pull request it judges, and that the signed result pinned the code but not the rules. A first draft of the fix was reviewed and rejected; the owner chose option A:

- **Every signed result pins what it approved:** the git tree of the code that was built (read from the image's commit label), plus digests of the rules, each scenario and the model. `evalgo check` refuses other code, other rules, or a result that doesn't name its code. A rules file edited after signing turns its results INCOMPLETE (tracker #39).
- **EvalGo posts the merge check itself** through a GitHub App the owner creates (Checks: write; everything else read-only). A separate `gate` service, the only container that can read the App's key, polls GitHub every minute: for each pull request it takes the tree of the merge GitHub would land, looks for EvalGo's own signed GO for exactly that code and the current rules, and posts "EvalGo release gate".
- **"Enforced at merge"** needs the branch rule to require that check from EvalGo's App specifically, with up-to-date branches, plus a blocked proof pull request; losing the rule or a commit landing without EvalGo's success turns it Broken. GitHub errors are "Can't check", never Enforced.
- **AGENTS.md rule 9** now allows EvalGo to post its own check result, and nothing else.

Tested against GitHub-shaped responses (14 tests: only the check and a token are ever written; a check from any other source never counts; the key never reaches the database). The real proof waits for the owner's public repository and App: GitHub Free can't protect a private repository.

## Spend

Real-model spend in this journey: $0.20 (the GO run) + $0.033 (a run canceled before the time-limit fix) = $0.23. Total across all live runs: $0.77 of the $2 cap; $1.23 left.

Update, 15 Nov evening: the same journey was then proven on `tiny-support`, a test agent connected from a local repository (release `20261115-193457-e6c3a2`, a signed real-model GO the gate and the pre-push hook accept, $0.0014; plus a 6-conversation simulated live session, $0.0004). Total across all live runs: $0.776 of the $2 cap; $1.224 left.
