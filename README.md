# evalgo-harness-spike

Spike 003 for [EvalGo](../evalgo): can EvalGo safely run an AI agent it didn't build, check what the agent actually changed, and return a release decision that CI enforces?

The plan is decision 003 v2 plus the TPM review in the EvalGo repo. It's built in gated phases (see EvalGo's `BUILD_PLAN.md`, Step 2). Spike-quality code, but the safety parts have tests and fail closed.

## Status

| Phase | Status | Evidence |
|---|---|---|
| 2.1 Isolation boundary | **Gate met**: 16/16 escape tests, 5 runs in a row | [results/phase-2.1](results/phase-2.1/README.md) |
| 2.2 Gateway | **Gate met against a fake upstream**: 25/25 tests, 3 runs in a row; live calls wait on the API key | [results/phase-2.2](results/phase-2.2/README.md) |
| 2.3 Driving the agent | **Gate met**: the unchanged lab ITSM agent runs S1 and S3 in the sandbox in real-model mode via a scripted upstream; 27/27, 3 runs | [results/phase-2.3](results/phase-2.3/README.md) |
| 2.4 Evaluation | in progress: rules, decision table and package v0 written; 13 unit tests pass | — |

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
boundary/   compose, CoreDNS and gateway templates, VM firewall rules, sandbox lifecycle, tests N1–N14 and G1–G9
gateway/    EvalGo hooks for the LiteLLM gateway (budget, faults, evidence); fake upstream for tests and replay
adapters/   one folder per agent: image build from a baseline tag, compose override, driver, script converter
contract/   the agent-driver contract (start/step)
probes/     state probes (SQLite) and the snapshot diff
runner/     scripted trials and their evidence bundles
experiments/ one-off probes behind design choices
results/    evidence and write-up per phase
```

## License

Apache-2.0
