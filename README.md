# EvalGo

**A release gate for AI agents: any agent, any company, any language.**

EvalGo answers one question before your agent ships: **can this exact build go live?** It runs your agent in a locked-down sandbox against real test conversations and your business rules. It checks what the agent *actually did*, not only what it said, and returns a signed decision your CI can enforce:

| Decision | Meaning |
|---|---|
| **GO** | Every blocking rule held, with enough evidence to be sure |
| **NO-GO** | A blocking rule broke. EvalGo shows you the conversation where it happened |
| **INCOMPLETE** | Not enough evidence to decide. Missing evidence never counts as a pass |
| **NEEDS REVIEW** | A person has to make the call. It goes to their Inbox |

EvalGo never changes your agent's code, never holds credentials that could, and never lets the agent reach a real system while it's being tested.

---

## Why EvalGo

Teams ship agents on vibes: a few demo conversations, a dashboard score, a thumbs-up in Slack. That breaks down once an agent can **do things**, like closing tickets, issuing refunds or changing someone's access.

| The usual way | With EvalGo |
|---|---|
| "It worked when I tried it" | Every scenario runs many times, because agents give different answers on different runs |
| One average score | Rules come in two kinds. A **blocking** rule stops the release when it breaks; others only report |
| Reads what the agent *said* | Also checks what it *changed* in the data, what tools it called and what it sent out |
| Missing data counts as fine | Missing evidence means **INCOMPLETE**. EvalGo fails closed |
| Score lives on a dashboard | The decision is **signed**, tied to the exact build, and **enforced at merge** |
| Tests run against real systems | Tests run in a sandbox with fakes. Nothing leaves it |

---

## Who it's for

EvalGo is one app with three places: **Agents**, **Inbox** and **Library**. Each person gets the job they need done:

- **Developer:** connect the agent, see what's broken and why, and get a clear GO before merging.
- **Domain owner** (support lead, legal ops, HR, IT): say in plain words what "good" means, and approve the test conversations and rules.
- **Risk owner:** set the hard stops, such as no data leaks and no action without approval, and see they're enforced.
- **Platform lead:** set standards once and apply them to every agent in the company.
- **Auditor:** see a signed record of what was tested, on which build, with which result.

---

## How it works

```text
  1. Connect        2. Understand       3. Agree on good     4. Run              5. Decide         6. Gate + monitor
  ───────────       ─────────────       ────────────────     ─────────           ───────────       ─────────────────
  Git repo or   →   EvalGo reads    →   Golden test      →   Many trials in  →   GO / NO-GO /  →   Merge check or
  HTTP endpoint     the code, drafts    conversations +      a sandbox, real     INCOMPLETE /      pre-push hook;
                    a brief             blocking rules       model or replay     NEEDS REVIEW,     live alerts become
                                        (people approve)                         signed            regression tests
```

1. **Connect your agent.** Point EvalGo at a local folder, a GitHub link or an HTTP endpoint. It builds the last commit read-only and runs one test conversation.
2. **Read and confirm the brief.** EvalGo drafts what it understood (purpose, tools, data, rules), and links each line to its source. A PM or domain owner corrects it.
3. **Agree on good.** Approve the drafted test conversations (the **golden set**) and rules. You need at least one **blocking** rule.
4. **Run.** A **practice run** replays recorded model replies for free. A **real-model run** shows its cost on the button before anything is spent, and stops at its budget.
5. **Read the result.** The decision comes first with one next step. Every failure opens in three layers: **Checks** (which rule broke), **Conversation** (transcript plus data changes) and **Trace** (every step and model call).
6. **Wire the gate and monitor.** Add a GitHub merge check or a pre-push hook. Only a valid, current, signed GO for that exact build passes. In **Live**, alerts can be turned into new regression tests with one click.

---

## What makes the decision trustworthy

- **A real sandbox.** Each trial runs in a fresh gVisor sandbox inside an isolated Linux VM, with no host file sharing and no host network. A VM firewall logs and drops every packet that tries to leave, and CoreDNS logs every lookup. Escape tests in `boundary/` prove it.
- **One door to the model.** A gateway (LiteLLM, pinned and signature-checked) holds the only model key. It enforces a hard budget, can inject faults such as timeouts and errors, and records calls so they can be replayed. The agent never sees a real key.
- **Rules as data, with three values.** A rule can be **TRUE**, **FALSE** or **UNKNOWN**. A proven violation is NO-GO even when other evidence is missing. Missing evidence is INCOMPLETE, never a silent pass. A GO needs repeated passing trials for every blocking rule.
- **Evidence, not vibes.** EvalGo collects tool calls, data diffs (before and after, from the agent's database), outbound messages and OpenTelemetry traces, as typed, content-addressed evidence records.
- **Signed and bound to the build.** Results are in-toto Statements signed with cosign (Sigstore). The subject is the agent image digest, and a result expires after 14 days. `evalgo check` is the CI gate. It is tested against a fail-closed matrix: anything unsigned, stale, practice-only or for a different build fails.
- **Re-evaluation when things change.** If the code, rules, golden set or model change after a GO, the agent shows **RE-EVALUATION REQUIRED** until it's run again.

---

## Works with any agent

EvalGo is built on open standards, so it doesn't care what framework or language your agent uses.

**The default contract** (each part can be changed when you connect):

| What | EvalGo expects |
|---|---|
| Build | A `Dockerfile` at the repo root. It runs as an unprivileged user on a read-only filesystem |
| Address | Listens on `HOST` and `PORT` from the environment |
| Chat | `POST /chat` with `{"message", "conversation_id"}`, replying `{"reply"}` |
| Health | `GET /health` returns 200 when ready |
| Model | Calls through `ANTHROPIC_BASE_URL` or `OPENAI_BASE_URL`, both set by EvalGo |
| Records | If it changes data: SQLite at `DB_PATH`, so EvalGo can see what changed |
| Traces (optional) | OpenTelemetry to `OTEL_EXPORTER_OTLP_ENDPOINT` |

**Verified examples.** The same small "returns helper" agent appears in `examples/` in **Python, TypeScript and Go**. Each uses plain OpenTelemetry and no EvalGo code, and each meets the [Integration Spec v0.1](docs/integration-spec-v0.1.md) in full.

**Custom shapes.** Agents with several services, private ports or supervised steps get a small adapter in `adapters/`, and still need no change to their code. When something can only be fixed in the agent, such as a hard-coded endpoint or missing traces, `evalgo verify` writes a **gap brief**. Your own coding assistant applies it with the `/evalgo.integrate` skill in `skills/`. EvalGo never writes to your repo.

---

## Quick start

> **Status: early.** The full flow works end to end on several agents in Python, JavaScript, TypeScript and Go: connect, brief, golden set, real-model run, signed decision, merge gate and live monitoring. Today it runs on **macOS with [OrbStack](https://orbstack.dev)**. Expect rough edges.

**1. Start the app** (Postgres, API and web app):

```bash
docker compose -f deploy/compose.yaml up -d --build
```

Open **http://127.0.0.1:8080** and press **Add agent**.

**2. Set up the isolated machine** (once per computer) where agents run:

```bash
orb create --isolated --isolate-network --mount "$PWD":/spike --mount "$PWD/../evalgo-agent-lab":/lab ubuntu:noble evalgo-spike
orb -m evalgo-spike -u root sh /spike/setup-vm.sh
```

Then create the signing key and, for real-model runs, add a model key inside the machine. A key never enters a sandbox. Practice runs need no key.

**3. Connect your agent** and follow the screens. The whole first hour is written out step by step in **[docs/getting-started.md](docs/getting-started.md)**.

---

## Commands

| Command | Where | What it does |
|---|---|---|
| `evalgo run <agent> [--mode sim\|live] [--trials N]` | VM | Runs the scenarios in fresh sandboxes, decides and signs. Only a `live` GO can approve a release |
| `evalgo worker` | VM | Runs evaluations started from the app, one at a time |
| `evalgo verify <agent>` | VM | Integration Spec report (S1–S8) plus a gap brief |
| `evalgo discover <agent>` | VM | Drafts an evaluation package from the agent's code and docs, for people to confirm |
| `evalgo check <release> --candidate sha256:…` | host / CI | The release gate: exits 0 only for a signed, current GO for this build |
| `evalgo ingest` | host | Loads signed results into Postgres and re-checks every signature |
| `evalgo serve` | host | JSON API and web app |

---

## Tests

| Suite | Where | Command |
|---|---|---|
| Sandbox escape and gateway tests | VM | `./run-boundary-tests.sh` |
| Decision table, replay determinism | VM or host | `pytest evaluators/tests` |
| CI gate fail-closed matrix, store, API | host | `uv run pytest tests` |
| Web app components | host | `cd web && npm test` |
| Each persona's main job, end to end (desktop and phone) | host | `cd web && npm run e2e` |

---

## Repository layout

```text
evalgo/      CLI, release runner, signing, verify, discover, store, JSON API
web/         the web app: React, Vite, shadcn/ui, TanStack; typed client from the API's OpenAPI
boundary/    sandbox lifecycle, VM firewall, compose/CoreDNS/gateway templates, escape tests
gateway/     LiteLLM hooks: budget, faults, evidence; fake upstream for tests and replay
adapters/    per-agent adapters (generic HTTP, MCP, managed, custom drivers)
packages/    evaluation packages (rules as data) and scenarios
evidence/    typed, content-addressed evidence records
evaluators/  three-valued rules and the evidence sufficiency report
gate/        release decision precedence
probes/      state probes (SQLite) and data diffs
sdk/         optional Python and TypeScript helpers
examples/    verified example agents in Python, TypeScript and Go
skills/      /evalgo.integrate: applies a gap brief in the agent's own repo
ci/          GitHub Actions template and a local gate run
docs/        getting started, adding an agent, integration spec, threat model
```

## Built on

OpenTelemetry (traces) · gVisor (sandboxing) · LiteLLM (model gateway) · in-toto and Sigstore cosign (signed results) · Postgres · React

## Further reading

- [Getting started: your first hour](docs/getting-started.md)
- [Adding an agent](docs/adding-an-agent.md)
- [Integration Spec v0.1](docs/integration-spec-v0.1.md)
- [Threat model](docs/threat-model.md)

## License

Apache-2.0. See [LICENSE](LICENSE) and [THIRD_PARTY.md](THIRD_PARTY.md).
