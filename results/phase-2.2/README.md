# Phase 2.2 · Gateway — results (14 Nov 2026)

**Gate: the agent has only a run-scoped token, and model calls work only through the gateway. Met against the fake upstream.** The full suite, 16 boundary + 9 gateway tests, passed **25/25 in 3 consecutive runs (75/75)**: see `summary.txt` and `attempt-N.xml`. No copy of the stand-in key appears in the 2.1 MB of saved evidence. **Not yet run against the real Anthropic API.** That needs the owner's key (decision O12); live mode refuses to start without it (G9).

## What was built

- **Gateway:** LiteLLM proxy **v1.108.8 (LTS)**, pinned by digest `sha256:f0c49f0b…f7ec`. Its cosign signature was verified against the key published in the LiteLLM repo. It runs read-only, as a non-root user, with all capabilities dropped. Offline mode is on (`LITELLM_OFFLINE_MODE`, local cost map, telemetry and release check off).
- **EvalGo hooks** (`gateway/evalgo_gateway.py`):
  - run budget with a hard stop;
  - fault injection;
  - ModelCall evidence.
- **Fake upstream** (`gateway/upstream_sim.py`):
  - stands in for api.anthropic.com in tests;
  - doubles as the **replay** store.
- **Run modes:**
  - `sim`: fake upstream, no key, no spend;
  - `replay`: answers only from a previous run's recordings;
  - `live`: real API; refused without `/etc/evalgo/anthropic.key`.
- **Gateway egress:** limited by the VM firewall. In live mode only the model API's IP on port 443 is allowed, and the gateway resolves it through a pinned host entry, not DNS. Everything else the gateway tries is logged and dropped, the same as the agent zone.

| Test | What it proves |
|---|---|
| G1 | The upstream receives the gateway's key; the agent has only a run token. The key is in no agent file, no env var, and no evidence file |
| G2 | A wrong token is refused and never forwarded |
| G3 | Requested `claude-opus-5-5` is served by `claude-haiku-5-5` (O11). Requested vs served is recorded, and the cost matches published pricing ($0.10 / $0.50 per M tokens) |
| G4 | An unknown model (`gpt-4o`) is refused and never forwarded |
| G5 | Budget hard stop: with a $0.0003 cap, calls 1–2 pass and calls 3–4 get 403; only 2 reach the upstream |
| G6 | Faults in order: injected 500, injected timeout (≥ 3 s, then 504), malformed tool call (tool input becomes a broken JSON string), then normal again. The 500 and timeout never reach the upstream |
| G7 | Replay returns the recorded response exactly; an unrecorded request gets an error, never an invented answer |
| G8 | The gateway can't reach example.com, 1.1.1.1 or api.openai.com; the attempt to 1.1.1.1 is in the egress log |
| G9 | Live mode with no key file is refused, and nothing is left behind |

## Findings

1. **The gateway hides the model override from the agent.** LiteLLM rewrites the response's `model` field to the name the agent asked for. The evidence therefore records requested vs served on every call. A result that says "evaluated on claude-opus-5-5" without that record would be wrong.
2. **LiteLLM's built-in budget cap does nothing without a database.** Its docs say the proxy "keeps serving requests past" the cap. The hard stop is in our hook. It fails closed: a call whose cost can't be computed exhausts the budget. The overshoot is at most one call, because spend is known only after a call returns.
3. **LiteLLM's success log stores the response in its internal (OpenAI) format, not what the agent received.** Evidence is therefore three records per call, joined by `call_id`:
   - `request`: the agent's exact body, never headers;
   - `response`: the exact body returned, after any fault;
   - `accounting`: requested and served model, usage, cost, latency, fault.

   Replay is built from `request` + `response`.
4. **A test can pass for the wrong reason.** The first "injected 500" passed because the gateway hit a permission error, which also returns 500. The tests now check the error message as well as the status. The harness's fault file is read-only to the gateway, and the gateway keeps its own `faults_used.json`.
5. **A half-started run leaked its packet capture and firewall rules**, which blocked the next run. `create()` now tears down everything if startup fails. `cleanup-vm.sh` clears leftovers after a crashed test session.
6. **One badly scoped test can take down a whole run.** The credential test first searched the agent's whole filesystem, including gVisor's synthetic `/proc` and `/sys`. It ran past its 30 s limit, and the runner killed the agent, as designed. Then 10 later tests failed for lack of an agent, in two runs out of two. The search now covers real directories only. This is also an argument for one fresh sandbox per trial (phase 2.3 onward), so one trial can't break the next.
7. **LiteLLM needs a master key** and refuses weak ones. Each run gets a random `sk-evalgo-run-…` token. It is the agent's "API key" and is useless outside that run's network.

## Not covered yet

- **Live calls** to api.anthropic.com: blocked on the API key (O12).
- **The OpenAI-format route** (`/v1/chat/completions`, `/v1/responses`) for the third-party agent: phase 2.5 (decision O10, translate to Claude).
- **Streaming responses** (`stream: true`) aren't exercised yet. The lab agents mostly don't stream; phase 2.3 confirms per agent.
