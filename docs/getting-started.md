# Getting started: your first hour with EvalGo

From an empty app to a signed decision, a gate that blocks, and live monitoring. Each step says what to do and what you'll see.

**You need:**
- macOS with [OrbStack](https://orbstack.dev) (it runs Docker and the isolated Linux machine);
- this repository, with the agent lab next to it (`../evalgo-agent-lab`, read-only);
- your agent in a git repository: an HTTP chat API with a `Dockerfile` (the contract is in step 3).

---

## 1. Start the app

```bash
docker compose -f deploy/compose.yaml up -d --build
```

Open **http://127.0.0.1:8080**.

**You'll see:** "No agents yet", with one button, **Add agent**. If agents are already connected, you'll see your agents and what each one needs from you.

The app (Postgres, the web app, EvalGo's GitHub check and the scheduler) runs on your Mac. It never runs an agent itself.

## 2. Set up the harness machine (once per computer)

Agents run in sandboxes inside an isolated Linux machine, which has no access to your Mac's files or network. Create it from this repository's folder:

```bash
orb create --isolated --isolate-network --mount "$PWD":/spike --mount "$PWD/../evalgo-agent-lab":/lab ubuntu:noble evalgo-spike
```

```bash
orb -m evalgo-spike -u root sh /spike/setup-vm.sh
```

This installs Docker and gVisor, and starts the **worker** that runs what you start from the app.

Then make the signing key (EvalGo signs every decision with it):

```bash
orb -m evalgo-spike -u root sh -c 'mkdir -p -m 700 /etc/evalgo && docker run --rm --user 0:0 --network none -e COSIGN_PASSWORD= -v /etc/evalgo:/k -w /k ghcr.io/sigstore/cosign/cosign:v2.6.1 generate-key-pair && cp /etc/evalgo/cosign.pub /spike/keys/evalgo.pub'
```

For real-model runs, put the model key in `/etc/evalgo/gemini.key` inside the machine, readable by root only. It never enters a sandbox. Practice runs need no key.

**You'll see:** Settings → Operations no longer says "the harness worker isn't running".

## 3. Make your agent connectable

EvalGo builds your agent from its last commit and talks to it over HTTP. Nothing in your repository is changed.

| What | EvalGo expects (each can be changed on Add agent) |
|---|---|
| Build | A `Dockerfile` at the repository's root. The container runs as user 65534 with a read-only filesystem |
| Address | Listens on `HOST` and `PORT` from the environment (default port 8000) |
| Chat | `POST /chat` with `{"message": "…", "conversation_id": "…"}`, answering `{"reply": "…"}` |
| Health | `GET /health` answers 200 when ready |
| Who's talking | Optional: a header such as `X-User-Id` carrying the user's ID |
| Model | Calls the model through `ANTHROPIC_BASE_URL` or `OPENAI_BASE_URL` (both set by EvalGo), asking for **`claude-haiku-5-5`**, `claude-sonnet-5-5` or `claude-opus-5-5`. Any other model name is refused. Real-model runs serve these with Gemini 2.5 Flash Lite |
| Records | If it changes data: SQLite at the path in `DB_PATH`, so EvalGo can see what changed |
| Traces (optional, for full coverage) | OpenTelemetry to `OTEL_EXPORTER_OTLP_ENDPOINT` |

Agents that need a custom driver: [adding-an-agent.md](adding-an-agent.md).

## 4. Add agent

In the app: **Add agent** → **Local folder** (or **GitHub link**, **HTTP endpoint**).

1. Type the repository's path, for example `~/Documents/Code/my-agent`. **You'll see** the last commit's message in green; a missing `Dockerfile` shows in amber.
2. Check **How EvalGo calls your agent** under the path. Change any field your agent names differently.
3. Press **Connect**.

**You'll see:** Fetch the code → Build → Test conversation → Connected, in about a minute. If the test conversation fails, the screen says so, shows the request EvalGo sent and the reply it expected, and **Change how EvalGo calls it** brings your settings back to fix.

Only the last commit is read, never `.env` files, keys or credentials, and nothing is sent to a model yet.

## 5. Read, then confirm the brief

1. **Read:** EvalGo shows exactly which files it will send to the model and what it costs (about 1 cent). Press **Agree and draft**.
2. **Brief:** what EvalGo understood about your agent (its purpose, tools, data and rules), each line linked to its source. Answer the open questions, correct what's wrong, then press **Looks right**. A product manager can do this step instead.

## 6. Tracing: what EvalGo can see

**You'll see** a checklist of eight things (spans, events, model calls through the gateway, records changed …) with what's met and what's missing.

- **Copy fix for your coding assistant** gives a short brief your own assistant applies in your repository; EvalGo never writes to it. Commit, then press **Re-check**.
- Or press **Go on with limited coverage**; it's recorded, and you can come back.

## 7. Conversations and rules

Approve the drafted test conversations (**Add to golden set**) and rules (**Approve rule**) right in setup. A rule marked **Blocking** stops a release when it breaks; **Reported** rules only report.

You need at least one blocking rule. If a rule can't be checked as written, the reason shows under it.

## 8. First run

- **Practice run (free):** pre-written model replies, no cost. It checks your agent's code paths but can't approve a release. Offered when every test conversation has pre-written replies.
- **Real-model run:** the button shows the estimated cost (for example "Start real-model run (about $0.06)") and the budget left, before anything is spent. The run stops at its ceiling.

If something would stop the run (no approved rules yet, or a test conversation missing a value a rule needs), the dialog says so and links to the step that fixes it, before you start.

**You'll see** progress: Queued → Preparing → Running (trial 3 of 50, spent so far) → Scoring → Deciding.

## 9. Read the result

The agent's page leads with the decision and one next step:

| Decision | What it means | Next step on screen |
|---|---|---|
| **GO** | Every blocking rule held, with enough evidence | Wire the gate |
| **NO-GO** | A blocking rule broke | Open failing conversation |
| **INCOMPLETE** | Not enough evidence to decide (for example conversations stopped early) | Open failing conversation |
| **NEEDS REVIEW** | A person must decide | Review in Inbox |
| **RE-EVALUATION REQUIRED** | The code, rules, golden set or model changed since the GO | Run evaluation |
| **NOT CLEARED** | A required org standard isn't adopted, or a newer run or the gate disagrees | Adopt standards · Open result · Open gate |

A failing conversation opens in three layers: **Checks** (which rule held or broke), **Conversation** (the transcript and what changed in the data), **Trace** (every step and model call, with the reason a call failed).

Only a real-model run can approve a release. Every result is signed and tied to the exact build.

## 10. Wire the gate

Agent → **Gate** tab.

- **Pre-push hook:** copy it into `.git/hooks/pre-push` in your agent's repository and `chmod +x` it. A push to `main` then needs EvalGo's GO for exactly that code. **Proof:** after your next push, the Gate tab shows "Seen from your hook" with the result. A local hook can be skipped (`--no-verify`), so EvalGo never calls it enforced.
- **GitHub merge check:** five steps on the same tab, ending with a test pull request that EvalGo blocks. Only then does the gate read **Enforced at merge**.

## 11. Monitor

Agent → **Live** tab. **Simulate traffic** (cost shown on the button) sends simulated users to your agent's sandbox. Every simulated item says so.

**You'll see:** calls, cost, latency and open alerts at the top. Open an alert to act on it: **Add as regression test**, **Propose fix**, or dismiss it with a reason. The alert count drops.

---

## When something goes wrong

| You see | Do this |
|---|---|
| "No Dockerfile" in amber | Add a `Dockerfile` at the repository's root and commit it; only committed files are read |
| Test conversation failed | Compare the request EvalGo sent with your agent's API; **Change how EvalGo calls it** and connect again |
| A model call "refused" in a trace | Ask for `claude-haiku-5-5` (or sonnet/opus 5.5) by name |
| "Can't run yet" in the run dialog | Follow its link: approve a rule, or fix the conversation or rule it names |
| A run stays "Queued" | Settings → Operations: is the worker running? (step 2) |

## Stop and update

```bash
docker compose -f deploy/compose.yaml down
```

After pulling a newer EvalGo, start it again with the same `up -d --build` command. Your agents and results stay in the `evalgo-db` volume and the `results/` folder.
