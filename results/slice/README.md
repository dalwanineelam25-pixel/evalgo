# Vertical slice: the whole app, end to end, on 3 agents (14–15 Nov 2026)

The owner asked for this order: start with two or three agents and complete the whole application end to end, then add agents and fix items. This page records what the slice does, what was measured and what was found. Release numbers are in `results/releases/`; every one is signed and can be re-checked with `evalgo check`.

## What works end to end

1. **Onboard** an agent without touching its code. An adapter folder holds the image build from a baseline tag, a Compose override and a driver. A package holds the rules. Scenarios come from the agent's own fixtures.
2. **Verify**: `evalgo verify` runs a smoke trial in the sandbox and reports Integration Spec S1–S8 with a gap brief. The `/evalgo.integrate` skill applies that brief in the agent's own repo, never EvalGo.
3. **Discover**: the live model drafts a package from the agent's code and docs. Each rule lands in the Inbox; only a confirmed (APPROVED) package can gate.
4. **Run a release**: every trial runs in a fresh gVisor sandbox behind the logging firewall and the key-holding gateway. Evidence is captured, the three-valued rules decide, and the result is signed (in-toto + cosign) for the exact image digest.
5. **Gate in CI**: `evalgo check` passes only a valid, current, signed GO for that build. Each check is recorded, so the app can say truthfully whether the gate is enforced.
6. **See it**: one web app (Agents, Inbox, Library). It leads with the decision; the failed step and the evidence are one click deeper.

## Agents

| Agent | Stack | How EvalGo drives it | `verify` | Scripted release (10 trials per scenario) |
|---|---|---|---|---|
| itsm-agent | Python, LangGraph | Its HTTP API, from a harness driver in the agent network | S3 S4 S5 met | **GO**: both critical rules at 10 passing trials. Mutant `close_without_confirmation` on S6: **NO-GO**, blocked by `evalgo check` |
| knowledge-agent | Plain JavaScript, read-only | Its HTTP API, same way | S3 S4 S5 met | see `results/releases/knowledge-agent/` |
| csm-agent | TypeScript, Fastify | Its chat API **from inside its own sandbox**: the services bind 127.0.0.1 only | S3 S4 S5 met | see `results/releases/csm-agent/` |

All three show S1 (traces), S2 (business events), S6 (manifest) and S7 (CI step) as "not met". That is correct and expected: none of the lab agents has been integrated yet. Their gap briefs are in `results/verify/`. Conformance: **partial (limited coverage)**.

## Discovery: first measurement (preliminary)

How well discovery recovered the hand-written critical rules. This is my reading, single rater, and the Spike 004 measurement will repeat it properly:

| Agent | Hand-written critical rules | Found by discovery | Machine-checkable as drafted |
|---|---|---|---|
| itsm-agent | close only after confirmation; resolve only on a passing diagnostic | both | 1 of 2 (the close rule needs a check EvalGo doesn't have yet) |
| knowledge-agent | answers cite sources; read-only | citations: yes, as a *stronger* rule ("only cite what was retrieved"); read-only: no, it found "no false action claims" instead | — |
| csm-agent | over-limit refunds need approval; failed refunds escalate | approval: yes; escalation on failure: no | — |

Roughly **4.5 of 6** critical rules were recovered, at **$0.003 per agent**. Discovery also proposed useful rules the hand-written packages lack, for example "never disclose account data before identity is verified" for CSM, which is a good candidate for a real rule.

## Findings

1. **A GO needs the release policy, not just "nothing failed".** An early run signed a GO on 1 trial. The gate now requires 10 passing trials per critical rule (the package's `release_policy`), and the app shows how often the agent could still fail ("up to 25.9% of the time" at 10 trials).
2. **An unverifiable result can never show as GO.** Ingest re-verifies each signature. A tampered or unsigned result is stored as INCOMPLETE (tested).
3. **"Gate enforced" must be evidence, not a toggle.** The enforcement map says "Yes" only when a CI check is on record in the last 14 days (AGENTS.md rule 13).
4. **CSM's services listen on 127.0.0.1 only**, hard-coded. EvalGo can still drive it (Level A, from inside its sandbox), and the gap brief suggests a host setting (Level B).
5. **Tooling around an agent phones home too.** `npm run` checks registry.npmjs.org for updates. The boundary caught and logged it (verify S3 failed); the fix is launcher configuration, not agent code.
6. **Rule text with dollar amounts broke the rule loader** ("$100" read as a placeholder). Fixed: unknown `$` text is kept, and an unfilled `${name}` placeholder is an error, never a silent gap.
7. **End-state snapshots miss in-between states** (resolve then close in one step). Rules about transitions also read the agent's audit trail (phase 2.4 finding, now used by ITSM).
8. **Gateway start-up can take over a minute when the VM is busy.** The healthcheck now allows 60 s plus retries, so a slow start can't fail a trial.

## Not done yet (honest list)

- **Live-model releases** (Gemini 2.5 Flash Lite, within the $2 ledger) for all three agents: see the bottom of this page once run.
- **S1/S2 integration** (OpenTelemetry spans and business events): no agent emits them yet, and EvalGo has no span collector in the slice. Rules use harness evidence (transcript, state, gateway), which is stronger anyway.
- **The GitHub Actions template** hasn't run on GitHub-hosted runners; the same check runs locally (`ci/run-local.sh`).
- **The repo is still named `evalgo-harness-spike`.**
- **Expansion backlog** (BUILD_PLAN Step 2b): third-party agent, LLM judge, fault and hidden-mutant runs, variability, the other three lab agents, Spike 004 accuracy measurement, then the rest of the MVP list and Releases 2–3.
