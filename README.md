# EvalGo

## Start here

EvalGo decides whether your AI agent can ship. It runs the agent in a sandbox against test conversations and rules, then gives a signed **GO / NO-GO** that a merge or a push can require.

```bash
docker compose -f deploy/compose.yaml up -d --build
```

Open **http://127.0.0.1:8080** and press **Add agent**.

Runs happen in an isolated Linux machine, set up once per computer. The whole first hour, step by step: **[docs/getting-started.md](docs/getting-started.md)**.

## What it is

**A release gate for AI agents.** EvalGo runs an agent it didn't build inside a sandbox, checks what the agent actually changed, and returns a release decision: **GO**, **NO-GO**, **INCOMPLETE** or **NEEDS REVIEW**. The decision is signed and bound to the exact agent build, and CI enforces it: only a validly signed, current GO for that build passes.

> Status: **vertical slice done** (15 Nov 2026); the web app was rebuilt as an interactive app the same day (decision 006). Three lab agents go end to end: ITSM in Python/LangGraph, Knowledge in JavaScript (read-only), and CSM in TypeScript. Results: [results/slice](results/slice/README.md). More agents come next ([docs/adding-an-agent.md](docs/adding-an-agent.md)). This repo started as Spike 003 and is now the product codebase; it will be renamed `evalgo`. Plan and decisions: `../evalgo/BUILD_PLAN.md`.

## How it fits together

```text
 isolated Linux VM (untrusted side)                          host (trusted side)
 ┌──────────────────────────────────────────────┐            ┌──────────────────────────────┐
 │ per trial, a fresh sandbox:                  │  signed    │ evalgo check (CI gate)       │
 │  agent (gVisor) ─ driver ─ fakes             │  results/  │ evalgo ingest → Postgres     │
 │  CoreDNS (logs)   gateway (only model key,   │ ─────────▶ │ API + web app: Agents ·      │
 │  VM firewall      budget, faults, replay)    │            │   Inbox · Library (React)    │
 │  (logs + drops every escape)                 │            └──────────────────────────────┘
 │ evalgo run · verify · discover               │
 └──────────────────────────────────────────────┘
```

- **The boundary:** gVisor sandboxes on an isolated OrbStack VM, with no Mac file sharing and no host network. A VM firewall logs and drops every packet leaving a run. CoreDNS logs every lookup. 14 escape tests prove it ([results/phase-2.1](results/phase-2.1/README.md)).
- **The gateway** (LiteLLM, pinned and signature-checked) holds the only model key, enforces a hard budget, injects faults and replays recorded calls ([results/phase-2.2](results/phase-2.2/README.md)). Live runs use Gemini 2.5 Flash Lite, with a $2 total spend ledger (the owner's rule).
- **Evaluation:** packages (`evalgo-package/v0`) hold rules as data. Rules are three-valued: TRUE, FALSE or UNKNOWN. A proven violation is **NO-GO** even if other evidence is missing; missing evidence is **INCOMPLETE**, never a silent pass. A GO needs 10 passing trials per critical rule.
- **Signed results:** an in-toto Statement signed with cosign. Its subject is the agent image digest and it expires after 14 days. `evalgo check` passes only a valid, current GO from a real-model run for this exact build (a fail-closed matrix, `tests/test_check_matrix.py`).

## Commands

| Command | Where | What it does |
|---|---|---|
| `evalgo run <agent> [--mode sim\|live] [--trials N]` | VM | Runs the agent's scenarios in fresh sandboxes, decides, signs the result. Only a `live` (real-model) GO can approve a release; `sim` is a practice run |
| `evalgo worker` | VM | Runs the evaluations started from the app, one at a time, from the shared `results/jobs/` folder (a systemd service; decision 007) |
| `evalgo verify <agent>` | VM | Integration Spec S1–S8 report from a smoke run, plus a gap brief for the `/evalgo.integrate` skill |
| `evalgo discover <agent>` | VM | The live model drafts an evaluation package from the agent's code and docs (DRAFT; confirm rules in the Inbox) |
| `evalgo check <release> --candidate sha256:…` | host / CI | The release gate: exit 0 only for a signed, current GO for this build |
| `evalgo ingest` | host | Loads signed results into Postgres, re-verifying every signature |
| `evalgo serve` | host | The JSON API (`/api/...`) and the web app built from `web/` |

Agents onboarded: `itsm-agent`, `knowledge-agent`, `csm-agent` (see `evalgo/agents.py`). Onboarding an agent takes:
- an adapter folder: image build from a baseline tag, a Compose override, and a driver;
- a package;
- scenarios.

None of these touch the agent's code.

## Install and run

1. **Host app and store:**

   ```bash
   docker compose -f deploy/compose.yaml up -d --build      # Postgres + API + web app on http://127.0.0.1:8080
   ```

   The image builds the web app in a Node stage; the running container has no Node. For front-end work, `cd web && npm ci && npm run dev` serves the app with live reload against the API on :8080. After changing the API, run `npm run api` to regenerate the typed client.

2. **Harness VM** (once). It's an isolated machine with only this repo and the agent lab mounted:

   ```bash
   orb create --isolated --isolate-network --mount "$PWD":/spike --mount "$PWD/../evalgo-agent-lab":/lab ubuntu:noble evalgo-spike
   orb -m evalgo-spike -u root sh /spike/setup-vm.sh
   ```

   Signing key: generate it once inside the VM with cosign `generate-key-pair` into `/etc/evalgo/`. The public key goes in `keys/evalgo.pub`.

   Live model key: put it in `/etc/evalgo/gemini.key`, root-only. It never enters a sandbox.

3. **Evaluate an agent.** In the app: open the agent and press **Run evaluation**. The worker in the VM runs it, the app shows the progress, and the signed result appears by itself. Or from the terminal:

   ```bash
   orb -m evalgo-spike -u root sh -c 'cd /spike && sh adapters/itsm_langgraph/build.sh'
   orb -m evalgo-spike -u root env PYTHONPATH=/spike sh -c 'cd /spike && /opt/evalgo-venv/bin/python -m evalgo.cli run itsm-agent --trials 10'
   docker compose -f deploy/compose.yaml exec app python -m evalgo.cli ingest
   ci/run-local.sh results/releases/itsm-agent/<release-id>     # the CI gate, recorded in the app
   ```

## Tests

| Suite | Where | Command |
|---|---|---|
| Boundary N1–N14, gateway G1–G11 | VM | `./run-boundary-tests.sh` |
| ITSM trials, live verdicts S1/S3/S5/S6 | VM | `orb … pytest runner/tests` |
| Decision table, replay determinism | VM or host | `pytest evaluators/tests` |
| CI gate fail-closed matrix, store and JSON API | host | `uv run pytest tests` |
| Web app components | host | `cd web && npm test` |
| Each persona's main job, end to end (desktop + phone) | host, against the running app | `cd web && npm run e2e` |

## Layout

```text
evalgo/      CLI, release runner, signing, verify, discover, store, JSON API (evalgo/web)
web/         the web app: React + Vite + shadcn/ui + TanStack, typed client from the API's OpenAPI
boundary/    sandbox lifecycle, VM firewall, compose/CoreDNS/gateway templates, escape tests
gateway/     EvalGo hooks for LiteLLM (budget, faults, evidence); fake upstream for tests and replay
adapters/    one folder per agent: image build from a baseline tag, compose override, driver
packages/    evaluation packages (evalgo-package/v0) and scenarios
evidence/    evidence records (typed, content-addressed, with completeness facts)
evaluators/  three-valued rules and the sufficiency report
gate/        release decision precedence
probes/      state probes (SQLite) and diffs
skills/      /evalgo.integrate: applies a gap brief in the agent's own repo
ci/          GitHub Actions template and a local gate run
deploy/      Docker Compose and Dockerfile for the app
results/     evidence and write-ups per phase, signed releases, verify reports
```

## License

Apache-2.0
