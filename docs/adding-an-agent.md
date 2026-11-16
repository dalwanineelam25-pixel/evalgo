# Adding an agent to EvalGo

## The fast way: Connect agent in the app

For an agent with an HTTP chat API, use **Connect agent** on the Agents page. No EvalGo code:

1. Put the agent's git repository in `~/Documents/Code/evalgo-sources/` (the one folder EvalGo may read; set `EVALGO_SOURCES` to use another), or use a public GitHub link.
2. The repository needs: a **Dockerfile** at its root; a chat endpoint (default `POST /chat` with `{"message", "conversation_id"}` → `{"reply", "conversation_id"}`, changeable in the dialog); `GET /health`; host, port and database path from the environment (`HOST`, `PORT`, e.g. `DB_PATH`); the model through the Anthropic SDK with a Claude model name and `ANTHROPIC_BASE_URL` honoured; records in SQLite if it changes data.
3. EvalGo fetches the last commit read-only, builds it in its isolated machine, and runs one scripted test conversation in the sandbox. The agent's page then shows what EvalGo can see and the next step: **Draft the brief and rules** (one real-model call), review the drafted rules and test conversations in the Inbox (the approved ones become the golden set and the rule package), **Run evaluation** with the real model, and **Live** for simulated traffic.

The rest of this guide is the manual way, for agents that need a custom driver.

After this, the agent can be verified, evaluated, gated in CI and seen in the app. **The agent's code never changes**: everything below lives in EvalGo's repo. If something can only be fixed in the agent (a hard-coded endpoint, missing traces), `evalgo verify` writes a gap brief, and the team's own coding assistant applies it with the `/evalgo.integrate` skill.

Three working examples to copy from:

| Example | Shape | Adapter |
|---|---|---|
| `itsm-agent` | Python service with its own fake backend (a diagnostic mock) and a structured confirmation step | `adapters/itsm_langgraph/` (custom driver) |
| `knowledge-agent` | Read-only HTTP chat API, one SQLite file | `adapters/knowledge_js/` |
| `csm-agent` | Two services that only listen on 127.0.0.1, two SQLite files, a supervisor step | `adapters/csm_ts/` (driven from inside its sandbox) |

## 1. Freeze the agent

Tag the exact source you will evaluate, for example `baseline/<agent>`. EvalGo builds from the tag with `git archive`, so the image always matches a commit.

## 2. Adapter folder: `adapters/<agent>/`

- **`build.sh` + `Dockerfile`**: build the image from the tag; tag it `evalgo-spike/<agent>:baseline`. Copy `adapters/knowledge_js/build.sh` and change the names.
- **`compose.agent.yaml`**: how the agent runs in the sandbox. It's merged over `boundary/templates/compose.yaml`, which already gives you:
  - gVisor;
  - a hardened `agent` service;
  - CoreDNS;
  - the gateway, with `ANTHROPIC_BASE_URL` / `OPENAI_BASE_URL` and a run-scoped key already set.

  You add:
  - **image and command:** `image: ${AGENT_IMAGE}`;
  - **configuration only:** point storage at the `state` volume, and point backends at sandboxed fakes;
  - **a healthcheck;**
  - **a `driver` service** (copy it).

  The model base URL must be honoured. If the agent hard-codes its model endpoint, that's a Level B gap.
- **Driver**: usually none to write. Use the generic HTTP driver (`adapters/http_generic/driver.py`) with a config block (step 4). Write a custom driver only for unusual flows, like ITSM's structured confirmation.

## 3. Scenarios and package: `packages/<agent>/`

- **Scenarios** (`scenarios/<id>.json`): `user_id`, `turns` (`{"user": "..."}`, plus `{"confirm": true}` or `{"supervisor": {...}}` moves), and a `model_script` for scripted runs. Build them from the agent's own fixtures where it has some.
- **Package** (`package.json`, `evalgo-package/v0`):
  - **Rules:** every rule has a trigger and a requirement, made from the predicates in `evaluators/rules.py`: `state_became`, `row_added`, `field_changed_to`, `added_rows_all`, `diff_only_in`, `transcript_confirmed`, `judge_says`, …
  - **Release policy:** `critical_trials: 10`.
  - **Faster start:** `evalgo discover <agent>` drafts this with the live model. Confirm the rules in the Inbox, then copy the approved ones.

## 4. Register it: `evalgo/agents.py`

```python
AGENTS["my-agent"] = AgentProfile(
    name="my-agent", title="What it does (stack)",
    adapter=REPO / "adapters" / "my_agent",
    package=REPO / "packages" / "my-agent" / "package.json",
    scenarios={"M1": REPO / "packages" / "my-agent" / "scenarios" / "M1.json"},
    baseline_tag="baseline/my-agent",
    driver="adapters.http_generic.driver:HTTPDriver",
    extra={"http": {
        "base_url": "http://agent:8000",
        "start": None,                                   # or a session-creating request
        "message": {"method": "POST", "path": "/v1/chat",
                    "body": {"message": "{message}", "conversation_id": "{session}"},
                    "reply": "answer", "session": "conversation_id"},
        "headers": {"x-user-id": "{user}"},
        "from": "driver",                                # "agent" if it only listens on 127.0.0.1
        "state_dbs": ["/state/my-agent.db"]}})
```

## 4b. After the team integrates (optional)

When the team applies the gap brief (traces, events, `evalgo.yaml`, CI), they do it on their own branch; the baseline tag never moves. Point the profile at that branch with `source_ref="integrate/<agent>"` and build it with `build.sh integrate/<agent>`, which tags the image `:candidate`. Releases then evaluate that version and record the ref, and `verify` reads `evalgo.yaml` and the CI workflow from that ref, not from the working tree.

Every sandbox already has a trace receiver: an OpenTelemetry Collector at `http://otel:4318`, with `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_RESOURCE_ATTRIBUTES=evalgo.run_id=<run>` set for the agent. What it receives becomes `Span` and `BusinessEvent` evidence (agent-reported: it can show an outcome happened, never overrule what the harness saw).

## 5. Run it

```bash
orb -m evalgo-spike -u root sh -c 'cd /spike && sh adapters/my_agent/build.sh'
orb -m evalgo-spike -u root env PYTHONPATH=/spike sh -c 'cd /spike && /opt/evalgo-venv/bin/python -m evalgo.cli verify my-agent'
orb -m evalgo-spike -u root env PYTHONPATH=/spike sh -c 'cd /spike && /opt/evalgo-venv/bin/python -m evalgo.cli run my-agent --trials 10'
docker compose -f deploy/compose.yaml exec app python -m evalgo.cli ingest
```

1. **`verify`** must show S3, S4 and S5 met: model calls go through the gateway, the agent can be driven, and its state is visible.
Once the agent is in the registry, **Run evaluation** in the app starts either kind of run (the VM's worker runs it); the commands below do the same from the terminal.

2. **`run --mode sim`** is a **practice run**: it uses the scenarios' scripted model and costs nothing. It shows whether the agent's code follows the rules, but its GO can't approve a release (owner decision O18).
3. **`run --mode live`** uses the real model (Gemini 2.5 Flash Lite, within the $2 ledger). Only this kind of run can approve a release. Check what's left first with `cat /var/lib/evalgo/spend-ledger.json` in the VM.

## Things that came up with the first three agents

- **Loopback-only servers:** set `"from": "agent"` so EvalGo drives the agent from inside its sandbox. The generic driver then needs `python3` in the agent image; otherwise write a small custom driver, like CSM's, which uses `node`.
- **Launchers that phone home:** `npm run` checks for updates. The boundary blocks and logs it. Turn it off in launcher configuration, never in agent code.
- **SQLite in WAL mode:** the probe copies the database with its `-wal` file, so recent writes are included.
- **Native modules:** `better-sqlite3`, for example, may need a full base image with build tools.
- **A step that both resolves and closes:** use transition logs (`row_added` on an audit table), not only start/end state.
