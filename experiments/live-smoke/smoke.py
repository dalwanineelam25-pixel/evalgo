"""First live call: one tiny request through the gateway to the live model.
Run as root in the VM: python -m experiments.live-smoke (see README)."""
import json
import uuid

from boundary import sandbox
from boundary.tests.test_gateway import ask

run = sandbox.create(uuid.uuid4().hex[:8], index=70, mode="live", served_model=sandbox.LIVE_MODEL, budget_usd=0.01)
try:
    status, reply = ask(run, "Reply with exactly: hello from the sandbox", model="claude-opus-5-5")
    print("status", status)
    print("reply", json.dumps(reply)[:400])
    acc = sandbox.wait_for(run, "accounting", 1)
    print("accounting", json.dumps(acc)[:400])
    print("egress attempts:", sandbox.egress_log(run).count(" > "))
finally:
    sandbox.teardown(run)
    print("clean:", sandbox.verify_clean(run.run_id))
    print("ledger:", json.dumps(sandbox.ledger())[:200])
