# evalgo-harness-spike

Spike 003 for [EvalGo](../evalgo): can EvalGo safely run an AI agent it didn't build, check what the agent actually changed, and return a release decision that CI enforces?

The plan is decision 003 v2 plus the TPM review in the EvalGo repo. It's built in gated phases (see EvalGo's `BUILD_PLAN.md`, Step 2). Spike-quality code, but the safety parts have tests and fail closed.

## Status

| Phase | Status | Evidence |
|---|---|---|
| 2.1 Isolation boundary | **Gate met**: 16/16 escape tests, 5 runs in a row | [results/phase-2.1](results/phase-2.1/README.md) |
| 2.2 Gateway | in progress | — |

## Setup (once)

Everything runs inside an OrbStack *isolated* Linux machine. It has no Mac file sharing and no host network access, and only this repo and the agent lab are mounted:

```bash
orb create --isolated --isolate-network \
  --mount "$PWD":/spike --mount "$PWD/../evalgo-agent-lab":/lab \
  ubuntu:noble evalgo-spike
```

Then install Docker, gVisor `runsc`, tcpdump and pytest, and build the probe image. All of it comes from official apt repositories:

```bash
orb -m evalgo-spike -u root sh /spike/setup-vm.sh
```

## Run the boundary tests

```bash
./run-boundary-tests.sh -v
```

## Layout

```text
boundary/   compose and CoreDNS templates, VM firewall rules, sandbox lifecycle, negative tests N1–N14
results/    evidence and write-up per phase
```

## License

Apache-2.0
