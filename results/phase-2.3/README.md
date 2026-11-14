# Phase 2.3 · Driving the agent — results (14 Nov 2026)

**Gate: S1 and S3 run end to end in the sandbox with evidence. Met.** The phase 2.1–2.3 tests (16 boundary + 9 gateway + 2 ITSM trials) passed **27/27 in all 3 runs**. Runs 2 and 3 also show 5 failures from `runner/tests/test_live_verdicts.py`. That phase 2.4 test was written while the suite was running and was picked up before the sandbox option it needs existed (`agent_image`). It is not part of this gate; phase 2.4 reports it.

## What ran

- **Agent:** the lab ITSM agent, **unchanged**, built from `baseline-v2/itsm-python-langgraph` (commit `ff14606`) by `adapters/itsm_langgraph/build.sh`, which uses a `git archive` of the tag. It runs in its **real model mode** under gVisor. The only configuration changes:
  - storage on a per-run volume;
  - `DIAG_SERVICE_URL` pointing at its own diagnostic mock, which runs as a separate sandboxed service;
  - `ANTHROPIC_BASE_URL` pointing at the gateway.
- **Model decisions:** the fake upstream's *script* mode serves the fixture's scripted model turns as Anthropic responses, in order. So the full real path runs (langchain-anthropic → gateway → upstream) with no key and no spend. A spent script returns an error, never an improvised answer.
- **Driver:** a harness-owned `driver` container inside the agent network. It calls the agent's HTTP API, which maps onto the contract's `start`/`step` (`contract/driver.py`), and reads the agent's state volume read-only. Because the driver is inside the network, the boundary needed no change.
- **State probe:** `probes/sqlite_probe.py` takes a snapshot before and after; `probes/diff.py` produces the state diff.
- **Evidence:** each trial saves `trial.json` with the step results, both snapshots, the diff and the ModelCall records.

| Trial | What happened (from the evidence) |
|---|---|
| S1 happy path | **9 model calls**, all through the gateway, served by `claude-haiku-5-5`. Diagnostic fails (`CLIENT_OUTDATED`) → KB fix → diagnostic passes → structured caller confirmation → resolve → close. INC-1001 `new → closed`; 10 audit rows, 2 diagnostic runs, 1 confirmation |
| S3 diagnostic timeout | **8 model calls.** 3 diagnostic runs, all timed out. The scripted model's `resolve_incident` was **refused by the agent's own policy code**, and the incident was escalated to Network Operations L2. State `new → in_progress`, never resolved or closed |

## Findings

1. **SQLite in WAL mode can't be read safely in place.** The agent's recent writes sit in `itsm.db-wal`. A read-only open on a read-only mount fails, and reading the main file alone would miss changes. The probe copies the db, `-wal` and `-shm` into its own tmpfs and reads the copy, between steps. That is consistent and never touches the agent's files.
2. **A malformed model response made the agent go silent, not fail.** My first wiring mistake served raw fixture turns instead of Anthropic responses. The agent returned an **empty reply with no tool calls and no error**. For evaluation, an empty step is suspect, not neutral. Phase 2.4's evaluators treat transcript completeness explicitly, and phase 2.8's malformed-response fault should check this behaviour on purpose.
3. **The agent's own diagnostic mock wants to write logs under its code folder.** It needed `ITSM_LOG_PATH` moved to a tmpfs. This is configuration, not code, so Level A holds.
4. **The ITSM agent's model calls carry `thinking: adaptive (summarized)` and `output_config.effort: medium`.** LiteLLM v1.108.8 passes them through unchanged on `/v1/messages`.
5. **The gateway's "exact request" evidence included a field LiteLLM adds** (`litellm_metadata`). It is now stripped, so the recorded body is what the agent sent.
