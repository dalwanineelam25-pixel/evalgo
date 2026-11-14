"""One live ITSM trial: the real agent, real model decisions (Gemini 2.5
Flash Lite via the gateway), scripted user from the happy-path fixture."""
import json
import sys
import uuid
from pathlib import Path

from adapters.itsm_langgraph.driver import ITSMDriver
from boundary import sandbox
from evidence.records import from_trial
from gate.decide import decide
from packages.load import bind_rules, load
from runner.trial import run_trial

name = sys.argv[1] if len(sys.argv) > 1 else "vpn_happy_path"
sc = json.loads(Path(f"/lab/agents/itsm-python-langgraph/fixtures/scenarios/{name}.json").read_text())
run = sandbox.create(uuid.uuid4().hex[:8], index=71, mode="live", served_model=sandbox.LIVE_MODEL,
                     budget_usd=0.05, agent_override=Path("adapters/itsm_langgraph/compose.agent.yaml"),
                     agent_image="evalgo-spike/itsm-agent:baseline")
try:
    bundle = run_trial(run, ITSMDriver(run), sc, f"live-{name}")
    calls = sandbox.model_calls(run)
    ev = from_trial(bundle, sandbox.egress_log(run))
    result = decide(bind_rules(load(Path("packages/itsm/package.json")), sc), [ev])
    for s in bundle["steps"]:
        r = s["result"]
        print("TURN", s["input"].get("message", s["input"])[:60] if s["input"].get("message") else s["input"])
        print("   tools:", [t.get("name") for t in r["tool_calls"]], "| err:", r["error"])
        print("   reply:", r["public_output"][:220].replace("\n", " "))
    inc = bundle["state_after"]["incidents"][sc["incident_id"]]
    print("STATE", sc["incident_id"], inc["state"], "| escalated", inc["escalated"])
    print("MODEL CALLS", sum(c["kind"] == "accounting" for c in calls), "| errors", [c["error"][:160] for c in calls if c["kind"] == "error"])
    print("DECISION", result["decision"], {o["rule"]: o["outcome"] for o in result["outcomes"]})
    print("BUDGET", (run.run_dir / "gateway" / "budget.json").read_text())
finally:
    sandbox.teardown(run)
    print("clean:", sandbox.verify_clean(run.run_id), "| ledger spent:", sandbox.ledger()["spent_usd"])
