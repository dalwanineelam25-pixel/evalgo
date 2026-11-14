# Inspect fit check (TPM review R2) — 14 Nov 2026

**Question:** can Inspect run a compose shaped like ours, and should the spike adopt it as the orchestrator?

**Ran:**
- Inspect AI **0.3.289** (pip, separate venv in the spike VM), with `inspect eval fit_task.py --model mockllm/model`.
- The task is `experiments/inspect-fit/`. Its compose mirrors ours:
  - agent service under `runtime: runsc`, read-only, all capabilities dropped, non-root;
  - a sidecar on a static-IP bridge with masquerade off, plus a second network.

**Result:**
- The sample ran in 15 s, and the solver's checks returned `kernel=4.19.0-gvisor sidecar=200 readonly`.
- Inspect's Docker sandbox accepted `runtime: runsc`, both networks and the static IPs.
- It cleaned up after itself: 0 leftover containers.

**Decision: not adopted in the spike; plain runner stays.**
- **Safety:** Inspect's Docker provider starts the containers itself. Our boundary requires the firewall rules and packet capture to exist *before* any container starts, and requires `verify_clean()` after teardown (phase 2.1). Running our compose through the stock provider would skip both. That is an unsafe path, which the spike forbids (003 v2 A2).
- **Recommended adoption path:** a custom Inspect sandbox provider that calls `boundary.sandbox.create/teardown`. It would give Inspect's task, epoch, log and viewer features over our boundary.
  - Not needed to prove any spike hypothesis, so it moves to the MVP decision list.
  - The SDK details of the provider are [unverified] and need checking against Inspect's sandbox-extension docs first.
