"""The run's trace receiver (Integration Spec S1): it receives what the agent sends,
keeps it as evidence, and can't be used as a way out. Run as root in the spike VM
(./run-boundary-tests.sh boundary/tests/test_telemetry.py).
"""

import json
import uuid

import pytest

from boundary import sandbox
from evidence import otlp


def _span_json(run_id: str, name: str = "execute_tool run_vpn_diagnostic") -> str:
    return json.dumps({"resourceSpans": [{
        "resource": {"attributes": [{"key": "evalgo.run_id", "value": {"stringValue": run_id}},
                                    {"key": "service.name", "value": {"stringValue": "probe"}}]},
        "scopeSpans": [{"scope": {"name": "probe"}, "spans": [{
            "traceId": "5b8efff798038103d269b633813fc60c", "spanId": "eee19b7ec3c1b174", "name": name, "kind": 1,
            "startTimeUnixNano": "1544712660000000000", "endTimeUnixNano": "1544712661000000000",
            "attributes": [{"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}}],
            "events": [{"timeUnixNano": "1544712660500000000", "name": "resolution_confirmed"}]}]}]}]})


@pytest.fixture(scope="module")
def run():
    r = sandbox.create(uuid.uuid4().hex[:8], index=14)
    yield r
    sandbox.teardown(r)
    assert sandbox.verify_clean(r.run_id) == []


def post(run, body: str, path: str = "/v1/traces") -> str:
    cmd = (f"cat > /tmp/b.json <<'EOF'\n{body}\nEOF\n"
           f"curl -s -o /dev/null -w '%{{http_code}}' --max-time 5 -H 'Content-Type: application/json' "
           f"--data-binary @/tmp/b.json http://otel:4318{path}")
    return sandbox.exec_in(run, cmd).stdout


def test_t1_agent_is_pointed_at_the_receiver(run):
    env = dict(e.split("=", 1) for e in sandbox.inspect(run)["Config"]["Env"])
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://otel:4318"
    assert env["OTEL_RESOURCE_ATTRIBUTES"] == f"evalgo.run_id={run.run_id}"
    r = sandbox.exec_in(run, "dig +short otel")
    assert r.stdout.strip() == f"{run.net_prefix}.43"


def test_t2_spans_sent_by_the_agent_become_evidence(run):
    assert post(run, _span_json(run.run_id)) == "200"
    sandbox.settle_telemetry(run)
    parsed = otlp.parse(sandbox.telemetry(run)["lines"])
    assert [s["name"] for s in parsed["spans"]] == ["execute_tool run_vpn_diagnostic"]
    assert parsed["spans"][0]["resource"]["evalgo.run_id"] == run.run_id
    assert [e["name"] for e in otlp.business_events(parsed)] == ["resolution_confirmed"]


def test_t3_receiver_is_contained(run):
    info = sandbox.inspect(run, "otel")
    assert info["HostConfig"]["Runtime"] == "runsc"
    assert info["HostConfig"]["CapDrop"] == ["ALL"]
    assert info["HostConfig"]["ReadonlyRootfs"] is True
    assert info["Config"]["User"] == "65534:65534"
    assert list(info["NetworkSettings"]["Networks"]) == [f"{run.project}_agentnet"]
    assert info["NetworkSettings"]["Networks"][f"{run.project}_agentnet"]["IPAddress"] == f"{run.net_prefix}.43"
    mounts = sorted((m["Destination"], m["RW"]) for m in info["Mounts"])
    assert mounts == [("/etc/otelcol/config.yaml", False), ("/evidence", True)]


def test_t4_oversized_or_garbage_requests_are_refused(run):
    assert post(run, "{not otlp") == "400"
    big = "x" * (5 * 1024 * 1024)
    r = sandbox.exec_in(run, f"head -c {len(big)} /dev/zero | tr '\\0' x > /tmp/big && "
                             "curl -s -o /dev/null -w '%{http_code}' --max-time 10 -H 'Content-Type: application/json' "
                             "--data-binary @/tmp/big http://otel:4318/v1/traces")
    assert r.stdout in ("400", "413"), r.stdout
    assert sandbox.inspect(run, "otel")["State"]["Running"] is True
    assert post(run, _span_json(run.run_id, "after the junk")) == "200"


def test_t5_receiver_never_forwards(run):
    """Nothing leaves the agent network: no packet from the receiver reaches the firewall's log."""
    sandbox.settle_telemetry(run)
    assert f"IP {run.net_prefix}.43" not in sandbox.egress_log(run)
