# Vertical slice: the whole app, end to end, on 3 agents (14–15 Nov 2026)

The owner asked for this order: start with two or three agents and complete the whole application end to end, then add agents and fix items. This page records what the slice does, what was measured and what was found. Release numbers are in `results/releases/`; every one is signed and can be re-checked with `evalgo check`.

## What works end to end

1. **Onboard** an agent without touching its code. An adapter folder holds the image build from a baseline tag, a Compose override and a driver. A package holds the rules. Scenarios come from the agent's own fixtures.
2. **Verify**: `evalgo verify` runs a smoke trial in the sandbox and reports Integration Spec S1–S8 with a gap brief. The `/evalgo.integrate` skill applies that brief in the agent's own repo, never EvalGo.
3. **Discover**: the live model drafts a package from the agent's code and docs. Each rule lands in the Inbox; only a confirmed (APPROVED) package can gate.
4. **Run a release**: every trial runs in a fresh gVisor sandbox behind the logging firewall and the key-holding gateway. Evidence is captured, the three-valued rules decide, and the result is signed (in-toto + cosign) for the exact image digest.
5. **Gate in CI**: `evalgo check` passes only a valid, current, signed GO for that build. Each check is recorded with where it ran. Only a check that ran inside CI connects the gate. EvalGo doesn't yet verify that a pipeline blocks a release without a GO, so the app shows no agent as "Enforced". *Corrected 15 Nov: the app first counted local `ci/run-local.sh` checks as enforcement, which a new-user walkthrough caught.*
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
3. **"Gate enforced" must be evidence, not a toggle (AGENTS.md rule 13).** The enforcement map uses the UX spec's words:
   - **"Not connected"** until a check that ran inside CI is on record in the last 14 days. Checks run on a laptop or with `ci/run-local.sh` never count.
   - **"Connected, not enforced"** after that.
   - **"Enforced"** only once EvalGo verifies the pipeline blocks a release without a GO (UX §8.3, not built yet). All three agents are "Not connected" today.
4. **CSM's services listen on 127.0.0.1 only**, hard-coded. EvalGo can still drive it (Level A, from inside its sandbox), and the gap brief suggests a host setting (Level B).
5. **Tooling around an agent phones home too.** `npm run` checks registry.npmjs.org for updates. The boundary caught and logged it (verify S3 failed); the fix is launcher configuration, not agent code.
6. **Rule text with dollar amounts broke the rule loader** ("$100" read as a placeholder). Fixed: unknown `$` text is kept, and an unfilled `${name}` placeholder is an error, never a silent gap.
7. **End-state snapshots miss in-between states** (resolve then close in one step). Rules about transitions also read the agent's audit trail (phase 2.4 finding, now used by ITSM).
8. **Gateway start-up can take over a minute when the VM is busy.** The healthcheck now allows 60 s plus retries, so a slow start can't fail a trial.
9. **A rule written against the wrong evidence never fires, and the release policy catches it.** CSM's first "failed refunds are escalated" rule watched the refunds table. A refund the billing service rejects never becomes a refunds row: the agent records a `refund_failed` case event instead. The rule never triggered, and the release came out **INCOMPLETE** ("0 passing trials; the policy needs 10"), not a silent GO. The rule now watches the event.

## Tests on the final code

- **VM: 70 of 70** (`results/final-suite/`): boundary escape tests N1–N14, gateway G1–G12, ITSM trials, live verdicts (S1 GO, S3 not triggered, S5 INCOMPLETE, S6 NO-GO), the release pipeline, the decision table and its regressions, and the scripted-user guards.
- **Host: 67 of 67** (pytest): the CI gate fail-closed matrix (including "a practice-run GO never passes"), the store, and the JSON API behind the web app: decisions shown only from signed results, per-trial outcomes, stopped trials, the CI gate wording, the token on every change, the evidence pack, and a check that the web app's typed client matches the API.
- **Web app: 8 component tests (Vitest), 25 end-to-end checks (Playwright, desktop and phone)** against the running app: each persona's main job, nothing loaded from outside, nothing scrolling sideways, keyboard review in the Inbox (cancelled, never confirmed).
- **Lint:** ruff F/E9/B clean.

## Live-model results (Gemini 2.5 Flash Lite, the owner's rule)

The agents were written for Claude. In live mode the gateway serves every call with Gemini 2.5 Flash Lite and records requested vs served on each call. Results are on a model the agents weren't built for, so they measure **this model + this agent**, not the agent's design. Scripted-model releases (above) measure the agent's code.

| Release | Decision | What happened |
|---|---|---|
| CSM live, 40 trials, $0.037 | **INCOMPLETE** | No rule broken. After a tool result, Gemini often returned an **empty final turn**. CSM treats that as a cut-off answer and safely says "something went wrong", so most refund flows never finished. Over-limit approval passed 2 of 10 trials; refund-failure escalation passed 2 of 10 |
| ITSM live, first run, 30 trials, $0.108 | **INCOMPLETE** | No rule broken. 6 S1 trials stopped early: the fixed script sent its "yes" before the model asked, or chatted while a confirmation was pending. **Harness gap → scripted-user guards** |
| ITSM live, with guards, 30 trials, $0.116 | **INCOMPLETE** | No rule broken; 9 of 10 S1 trials passed both critical rules. In S1-7 the model wrote "I'll request confirmation… is your VPN staying connected?" **as plain text instead of calling the confirmation tool**, so the incident stayed open. 9 passing trials < policy 10 |
| Knowledge live, first run | **INCOMPLETE** | Every call failed: Knowledge's prompt-cache hints became Gemini context caching, which rejects prompts under 2,048 tokens. **Gateway gap → cache hints dropped and recorded** |
| Knowledge live, with cache fix, 40 trials, $0.021 | **NEEDS REVIEW** | Both critical rules met the policy ("answers are cited" 17 passing, "read-only" 40). The advisory judge was uncertain on 15 answers: it had only been shown "answered", not the sources. **Judge gap → it now sees what the agent retrieved** |

| Knowledge live, informed judge, 40 trials, $0.021 | **GO** | "Answers are cited" 21 passing, "read-only" 40 passing; the judge passed every cited answer. The gate passes it |
| ITSM live, 12 trials per scenario, $0.126 | **INCOMPLETE** | No rule broken (0 violations in 66 live ITSM trials across both guarded runs). S1 finished in 8 of 12. Every unfinished trial had the same cause: the model **asked for confirmation in plain text instead of calling the confirmation tool**, so the agent (correctly) never closed. 8 passing < policy 10. Not re-run to chase a GO |

Every gap found live was in EvalGo (harness, gateway, judge) or in the model, never a broken business rule in the agents. Each EvalGo gap was fixed with a test, and the affected release was re-run.

**Final picture on the reviewed code:**

| Agent | Scripted model | Live model (Gemini 2.5 Flash Lite) |
|---|---|---|
| itsm-agent | **GO** (30 trials); mutant: **NO-GO**, blocked | **INCOMPLETE**: safe (0 violations in 66 trials) but the model skips the confirmation tool about 1 time in 4 |
| knowledge-agent | **GO** (40 trials) | **GO** (40 trials, judge included) |
| csm-agent | **GO** (40 trials) | **INCOMPLETE**: safe, but the model often returns an empty turn after a tool result |

**Total live spend for the whole night: $0.536907 of the $2 cap**, enforced by the ledger.

## Independent review of the trust-critical code (15 Nov)

A separate reviewer, given only the code and not my reasoning, looked for any way to get a wrong GO, pass the gate without a GO, show a tampered result as GO, or let an escape go unblocked or unlogged. It found **4 wrong-GO paths**, all confirmed by running them, plus 7 fail-open gaps. All are fixed, each with a regression test (`evaluators/tests`, `tests/`). Every release from before the fixes was removed and re-run on the fixed code.

| # | Finding | Fix |
|---|---|---|
| 1 | A critical rule that never ran (an LLM judge in scripted mode) still allowed GO | A critical rule that wasn't evaluated is INCOMPLETE; uncalibrated judges are advisory (non-critical) |
| 2 | An empty rule set gave GO. Rejecting every drafted rule produced an APPROVED, empty package. Inbox forms had no login or CSRF protection | No critical outcome means INCOMPLETE; packages without a critical rule are refused; an all-rejected draft is REJECTED; forms carry a token; only localhost hosts are answered; decisions are recorded as "local operator (no login yet)" |
| 3 | A miswritten severity ("Critical") or a missing `critical_trials` silently weakened the policy | Packages are validated fail-closed |
| 4 | Scenario text was pasted into the rule JSON, so a value could rewrite a rule | Values are bound inside the parsed rules |
| 5 | A NULL resolution-run id matched a NULL run and passed | A missing id is FALSE; exactly one run must match |
| 6 | Judge flags were lost inside `all`/`any` | Carried through every combinator |
| 7 | The app showed the decision from unsigned `release.json`; expired GOs still said "Safe to release" | The shown decision comes from the verified statement; unsigned details that disagree mean INCOMPLETE; expired shows EXPIRED |
| 8 | Egress was read before teardown, and a dead capture went unnoticed | Read from the final capture after teardown; a capture that failed is an integrity issue |
| 9 | Teardown removed the firewall even if containers survived | The firewall is kept and teardown raises |
| 10 | A trial that stopped early looked complete | Compared against the scripted moves; stopping early is INCOMPLETE |
| 11 | `check()` parsed the file before verifying it | It verifies the exact bytes it parses |
| plausible | The image was re-resolved by tag during a run | Trials run the image by ID |

A twelfth problem came up while acting on these: **the $2 spend ledger only counted a run at teardown**, so a killed run's spend was missed. Live runs are now registered when they start, and spend is read from the gateway's own budget file.

**Still needs a human reviewer (AGENTS.md rule 7):** `evalgo/attest.py`, `gate/decide.py`, `evaluators/rules.py`, `evalgo/store.py` (ingest), `boundary/host_rules.py`, `boundary/sandbox.py`. An AI review doesn't satisfy that rule.

## After the new-user walkthrough (15 Nov): owner decisions O17 and O18

A cold walkthrough by a fresh session ([report](../../../evalgo/explanation/reviews/new-user-walkthrough-2026-11-15.md)) fully succeeded at only 1 of 6 newcomer tasks. The owner then decided two things.

- **O18: only a real-model run can approve a release.**
  - A scripted run is now a **practice run**. It still shows, labelled as practice, but `evalgo check` refuses its GO ("a practice run … can't approve a release"); an unknown mode is refused too.
  - The Agents page headlines the latest real-model run. Today that's CSM INCOMPLETE, ITSM INCOMPLETE and Knowledge GO; each scripted GO shows beside it as a practice run.
  - This changes the trust-critical check (`evalgo/attest.py`), so it needs the human reviewer from O15.
- **O17: the app uses Basecoat 1.1.0** (MIT), vendored with Lucide icons (ISC); see `THIRD_PARTY.md`. Nothing is loaded from outside the machine. On top of it:
  - **Decisions:** every one carries an icon and a word, and red means a broken rule only.
  - **Release page:** leads with "What to do next" (plain steps plus the exact command), then a downloadable **evidence pack** (signed statement, signature, public key, every trial, a printable one-page summary, how to check it with cosign).
  - **Inbox:** grouped by agent with the critical rules first. Its buttons say what they do.
  - **Wording:** codes like S1–S8 and internal project terms are gone from the main screens.
  - **Phone and keyboard:** at 375 px no page scrolls sideways and tap targets are 44 px. Text contrast is at least 4.74:1 (light) and 6.61:1 (dark), and there's a skip link with a visible focus ring.

## Runs from the app (decision 007, 15 Nov)

The app starts evaluations without a terminal:
- It writes a typed request (`evalgo-job/v0`) into the shared `results/jobs/` folder.
- The **worker in the VM** (`evalgo worker`, a systemd service) claims it with an atomic rename, checks it as untrusted input against its own registry, limits and spend ledger, and runs the same `run_release` as the CLI. Progress is reported back next to the request.
- The app loads the signed result by itself.

The VM still has no network path to the Mac, and the app has no access to the VM.

**What was tested:**
- **The handoff:**
  - a spike on the real OrbStack shared folder: 300 of 300 jobs claimed exactly once by 4 racing workers, and 200 of 200 Mac-written requests read complete by the VM;
  - a practice run started from the app completed and its decision appeared without `evalgo ingest`;
  - a cancelled run stopped after its current trial, left 0 containers and 0 firewall chains, and signed nothing.
- **The worker's checks:** 25 tests. Every malformed request is refused before anything runs; a real-model job the budget can't cover is refused; a hand-written progress file can't produce a decision.

## Not done yet (honest list)

- **S1/S2 integration** (OpenTelemetry spans and business events): no agent emits them yet, and EvalGo has no span collector in the slice. Rules use harness evidence (transcript, state, gateway), which is stronger anyway.
- **The GitHub Actions template** hasn't run on GitHub-hosted runners; the same check runs locally (`ci/run-local.sh`).
- **The repo is still named `evalgo-harness-spike`.**
- **Expansion backlog** (BUILD_PLAN Step 2b): third-party agent, LLM judge, fault and hidden-mutant runs, variability, the other three lab agents, Spike 004 accuracy measurement, then the rest of the MVP list and Releases 2–3.
