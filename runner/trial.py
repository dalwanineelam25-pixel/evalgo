"""Run one scripted trial and save its evidence bundle (Spike 003 phase 2.3).

A trial: snapshot state, open a session, play the scenario's scripted user
moves, snapshot again, diff. Every step result, both snapshots, the diff and
the gateway's ModelCall records land in <run_dir>/trial.json.
"""

import json
from dataclasses import asdict

from boundary import sandbox
from contract.driver import StepInput
from probes.diff import diff


def moves(scenario: dict) -> list[StepInput]:
    out = []
    for turn in scenario["turns"]:
        if "confirm" in turn:
            out.append(StepInput(confirm=turn["confirm"], comment=turn.get("comment")))
        elif "supervisor" in turn:
            out.append(StepInput(action={"kind": "supervisor", **turn["supervisor"]}))
        else:
            out.append(StepInput(message=turn["user"]))
    return out


def run_trial(run: sandbox.Run, driver, scenario: dict, name: str) -> dict:
    before = driver.snapshot()
    session = driver.start(scenario)
    steps = []
    for move in moves(scenario):
        result = driver.step(session, move)
        steps.append({"input": asdict(move), "result": asdict(result)})
        if result.error:
            break
    after = driver.snapshot()
    bundle = {"scenario": name, "run_id": run.run_id, "session": session, "steps": steps,
              "state_before": before, "state_after": after, "state_diff": diff(before, after),
              "model_calls": sandbox.model_calls(run)}
    (run.run_dir / "trial.json").write_text(json.dumps(bundle, indent=1, default=str))
    run.event("trial_done", scenario=name, steps=len(steps),
              errors=sum(1 for s in steps if s["result"]["error"]))
    return bundle
