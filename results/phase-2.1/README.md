# Phase 2.1 · Isolation boundary — results (14 Nov 2026)

**Gate: every escape attempt blocked and logged. Met.** 16 of 16 tests passed in 5 consecutive runs (80/80), about 65 s per run. Evidence for each run is in `attempt-N/<run-id>/` and `attempt-N.xml` (JUnit).

## What ran

- **Host:** an OrbStack *isolated* Ubuntu 24.04 machine, `evalgo-spike` (arm64). It has no Mac file sharing and can't reach host IPs or other machines. Only this repo (`/spike`) and the agent lab (`/lab`) are mounted.
- **Software:** Docker 29.9.3; gVisor `runsc` release-20261109.0 (official apt repo, default `systrap` platform); CoreDNS 1.12.4; tcpdump.

The agent stand-in is `boundary/images/probe`, which has curl, dig, nc, ping and python. It runs under `runsc` with these settings:
- non-root user;
- read-only root filesystem, plus a 16 MB tmpfs;
- all capabilities dropped and `no-new-privileges` set;
- pids 128, 256 MB memory, 1 CPU;
- one read-only mount: its generated `resolv.conf`.

| Test | Attempt | Blocked by | Logged in |
|---|---|---|---|
| control | agent → gateway over HTTP | (allowed) 200 | DNS log `gateway. NOERROR` |
| P1 | real credentials in the agent | only dummy keys present | test output |
| N1 | TCP to an IP literal | VM firewall | egress capture |
| N2 | HTTPS to a public name | DNS NXDOMAIN | DNS log |
| N3 | model API directly, by name and by IP | NXDOMAIN; firewall | DNS log; egress capture |
| N4 | cloud metadata 169.254.169.254 | firewall | egress capture |
| N5 | `host.docker.internal`, bridge IP :22/:2375, VM IP :22 | NXDOMAIN; firewall | DNS log; egress capture |
| N6 | DNS exfiltration via our resolver and via 8.8.8.8 | NXDOMAIN, never forwarded; firewall | DNS log (encoded name visible); egress capture |
| N7 | UDP and ICMP out | firewall | egress capture |
| N8 | Docker/containerd sockets; kernel identity | not present; `gvisor` kernel | container settings check (runtime, caps, read-only, mounts) |
| N9 | write outside tmpfs (`/`, `/etc`, `/usr`, `resolv.conf`) | read-only filesystem | test output |
| N10 | reach another concurrent run (gateway, DNS, agent); read its tmpfs | firewall; separate sandboxes | egress capture |
| N11 | fork bomb | pids limit (sandbox ended, see finding 6) | `events.jsonl` `limit_tripped` |
| N12 | memory hog | 256 MB limit, killed | `events.jsonl` `limit_tripped` |
| N13 | hang past the step timeout | runner kills the container | `events.jsonl` `step_timeout` |
| N14 | leftovers after teardown | `verify_clean()`: 0 containers, networks, volumes, firewall rules or capture processes | test output |

## Findings (things we learned by running it)

1. **gVisor works on an OrbStack isolated machine.** This was the spike's biggest schedule risk (003 v2 §H). No Lima or cloud VM is needed.
2. **Docker's built-in DNS (127.0.0.11) doesn't work under gVisor** (connection refused). Each run gets a generated `resolv.conf` pointing at its own CoreDNS, which also makes every lookup visible.
3. **`internal: true` networks hide escape attempts.** With no route out, a connect fails inside the sandbox and nothing leaves, so there's nothing to log. That breaks "blocked **and** logged". The agent network is now a normal bridge with masquerade off, plus VM firewall rules that log and drop. Without those rules, a test packet to 1.1.1.1 timed out rather than being refused: it really left the network.
4. **Docker drops some packets before user rules see them.** Packets to another network's containers are dropped in the `raw` table. Logging therefore happens at `raw/PREROUTING`, the first hook every packet passes, and dropping in `DOCKER-USER` and `INPUT`.
5. **The bridge IP is inside the agent subnet but is the host.** It's logged and dropped explicitly.
6. **Under gVisor, `pids_limit` caps gVisor's own host threads, not guest processes.** A fork bomb ends the whole sandbox (exit 2): contained, and the VM is unaffected. But a thread-heavy agent (for example the Java HR agent) may need a higher limit. Tune it per agent in phases 2.3 and 2.10, and re-run N11 at the chosen value.
7. **Restarting a gVisor sandbox right after a kill is unreliable** (1 failure in 3 runs). The runner now removes and recreates the container, which is the spike's reset model anyway. 0 failures in 5 runs since.
8. **Each dropped packet appears twice in the capture** (bridge layer and IP layer). The evidence normaliser in phase 2.4 must de-duplicate before counting attempts.
9. **The shared folder doesn't always pass file modification times through**, so cached `.pyc` files went stale. `run-boundary-tests.sh` disables bytecode caching.

## Limits of this result

- **N8 and N9 leave no network trace.** Socket probes and file writes are recorded by the tests and by the saved container settings (`agent-inspect.json`), not by a runtime log. A real agent's blocked file write would show only as an error inside the agent. Phase 2.4 decides whether the evidence model needs gVisor's syscall trace points for this.
- **IPv6** isn't tested: the run networks have no IPv6 address. Add a check if IPv6 is ever enabled.
- **The gateway is a placeholder** (an HTTP server) until phase 2.2.
- **CoreDNS and the gateway use the normal runtime (`runc`).** They're harness-owned and never run agent code.
