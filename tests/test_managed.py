"""Console-built agents on managed platforms (U9): Bedrock and Azure definitions become a capability
graph, their traces become execute_tool spans verify accepts, and the limits say plainly that this
was never checked against a live cloud. Inputs are the hand-written recorded responses."""

import json
from pathlib import Path

import pytest

from adapters import managed
from evalgo import blackbox, brief, coverage, understand, verify
from evidence import otlp

REC = Path(__file__).resolve().parents[1] / "adapters" / "managed" / "recorded"
load = lambda n: json.loads((REC / n).read_text())


def test_bedrock_definition_gives_tools_guards_and_systems():
    g = managed.bedrock_graph(load("bedrock-agent.json"))
    tools = {t["name"]: t for t in g["tools"]}
    assert set(tools) == {"get_order", "issue_refund", "send_message", "get_message"}
    assert tools["get_order"]["changes_records"] is False and tools["issue_refund"]["changes_records"] is True
    assert tools["send_message"]["changes_records"] is True and "HTTP POST" in tools["send_message"]["changes_records_why"]
    assert {r["risk"] for r in tools["issue_refund"]["risks"]} >= {"money_movement", "irreversible"}
    assert tools["issue_refund"]["asks_confirmation"] is True
    assert any("requireConfirmation" in x["name"] for x in g["guards"]) and any("guardrail" in x["name"] for x in g["guards"])
    assert g["purpose"]["text"].startswith("You help customers") and g["model_clients"][0]["provider"].startswith("anthropic.")
    assert any("Not verified against a live cloud" in l for l in g["limitations"])


def test_bedrock_trace_parts_join_into_tool_spans_verify_accepts():
    parsed = otlp.parse([json.dumps(managed.bedrock_spans(load("bedrock-trace.json")["events"]))])
    tools = {s["attributes"]["gen_ai.tool.name"]: s for s in verify.tool_spans(parsed["spans"])}
    assert set(tools) == {"get_order", "issue_refund"} and all(s["status"] == "unset" for s in tools.values())
    failure = [s for s in parsed["spans"] if s["name"] == "agent_failure"]
    assert failure and failure[0]["status"] == "error"
    assert tools["get_order"]["attributes"]["evalgo.tool.args_sha256"] == managed._sha({"order_id": "A-100"})
    assert "A-100" not in json.dumps([s["attributes"] for s in parsed["spans"]])
    assert verify.check_leaks(parsed, [])[0] == "met"


@pytest.mark.parametrize("doc, names", [
    ("azure-agent-classic.json", {"get_employee", "reset_password", "open_ticket"}),
    ("azure-agent-v2.json", {"lookup_device", "open_ticket"})])
def test_azure_classic_and_v1_definitions(doc, names):
    d = load(doc)
    g = managed.azure_graph(d)
    assert {t["name"] for t in g["tools"]} == names
    assert g["systems"] and any("Hosted tools" in l for l in g["limitations"])
    parsed = otlp.parse([json.dumps(managed.azure_spans(d))])
    spans = verify.tool_spans(parsed["spans"])
    assert spans
    if doc.startswith("azure-agent-classic"):
        by = {s["attributes"]["gen_ai.tool.name"]: s for s in spans}
        assert by["reset_password"]["status"] == "error" and by["reset_password"]["attributes"]["error.type"] == "server_error"
        reset = next(t for t in g["tools"] if t["name"] == "reset_password")
        assert any(r["risk"] == "identity_or_permissions" for r in reset["risks"])


def test_bad_documents_are_refused():
    with pytest.raises(managed.Invalid):
        managed.bedrock_graph({"nope": 1})
    with pytest.raises(managed.Invalid):
        managed.azure_graph({"agent": {"object": "thread"}})
    with pytest.raises(managed.Invalid):
        managed.read("gcp-vertex", {})


def test_a_managed_agent_gets_a_brief_and_honest_coverage(tmp_path, monkeypatch):
    from evalgo import agents
    monkeypatch.setattr(understand, "ROOT", tmp_path)
    monkeypatch.setattr(agents, "REGISTRY", tmp_path / "registry")   # never the machine's connected agents (one may share the name)
    monkeypatch.setattr(agents, "AGENTS", dict(agents.AGENTS))          # and leave the real registry as it was
    agents.refresh()
    doc = {**load("bedrock-agent.json"), "events": load("bedrock-trace.json")["events"]}
    rec = blackbox.connect_managed("refund-desk", "Refund desk (Bedrock console)", "aws-bedrock", doc, "eng@test")
    assert rec["kind"] == "managed" and rec["tools"] == 4
    b = brief.build("refund-desk")
    purpose = next(c for c in b["claims"] if c["section"] == "purpose")
    assert purpose["status"] == "inferred" and "Bedrock GetAgent" in purpose["citations"][0]["file"]
    assert any(c["section"] == "observability" and "AWS Bedrock" in c["text"] for c in b["claims"])
    refund = next(c for c in b["claims"] if c.get("tool") == "issue_refund")
    assert refund["impact"] == "high" and refund["needs_review"]
    rep = coverage.report("refund-desk", blackbox.trace_graph("refund-desk"), [], None, traces_show_tools=True)
    assert {x["tool"] for x in rep["groups"]["observed"]} == {"get_order", "issue_refund"}
    assert {x["tool"] for x in rep["groups"]["not_observed"]} == {"send_message", "get_message"}
    with pytest.raises(blackbox.Refused, match="platform"):
        blackbox.connect_managed("other-one", "x", "gcp", doc, "eng@test")
