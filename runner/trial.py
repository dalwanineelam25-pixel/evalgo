"""Run one scripted trial and save its evidence bundle (Spike 003 phase 2.3).

A trial: snapshot state, open a session, play the scenario's scripted user
moves, snapshot again, diff. Every step result, both snapshots, the diff and
the gateway's ModelCall records land in <run_dir>/trial.json.

Scripted-user guards (003 v2 §C.2). A live model doesn't follow the fixture's
exact path, so the scripted user follows the agent, not a fixed clock:
- when the agent is waiting for a structured yes/no, the user answers it first,
  with the scenario's own answer (the next confirm move), then carries on;
- a scripted yes/no the agent never asked for is skipped and recorded as
  skipped. It is never sent, and it never counts as a confirmation.
"""

import json
from dataclasses import asdict

from boundary import sandbox
from contract.driver import StepInput, StepResult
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
    steps, queue, pending = [], moves(scenario), False
    while queue:
        move = queue[0]
        if move.confirm is not None and not pending:
            queue.pop(0)
            skipped = StepResult(public_output="", evaluation_context={"skipped": "the agent hadn't asked for confirmation"})
            steps.append({"input": asdict(move), "result": asdict(skipped)})
            continue
        answer = next((m for m in queue if m.confirm is not None), None) if pending and move.message is not None else None
        if answer is not None:
            queue.remove(answer)
            move = answer
        else:
            queue.pop(0)
        result = driver.step(session, move)
        steps.append({"input": asdict(move), "result": asdict(result)})
        pending = bool((result.evaluation_context or {}).get("pending_confirmation"))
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
