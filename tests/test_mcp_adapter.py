"""MCP tool adapter (U8): discovery through tools/list gives the same tools as the static scan of
the code, and the recording proxy forwards calls unchanged while emitting the S1 spans
`evalgo verify` checks. The stand-in MCP server serves the lab HR agent's own tool catalogue
(agents/hr-java/src/main/resources/agent/tools.json at its frozen tag); the agent isn't changed."""

import asyncio
import json
import subprocess
from pathlib import Path

import mcp.types as t
import pytest
from google.protobuf.json_format import MessageToJson
from mcp import Client
from mcp.server.lowlevel import Server
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import evalgo_sdk
from adapters.mcp import RecordingProxy, discover, to_graph_tools
from evalgo import scan, verify
from evidence import otlp

LAB = Path(__file__).resolve().parents[2] / "evalgo-agent-lab"
READ = ("get_", "search_", "evaluate_")


def _hr_catalogue() -> list[dict]:
    r = subprocess.run(["git", "-C", str(LAB), "show", "baseline-v2/hr-java:agents/hr-java/src/main/resources/agent/tools.json"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("the agent lab isn't on this machine")
    return json.loads(r.stdout)


def stand_in(catalogue: list[dict], fail: set[str] = frozenset()) -> Server:
    """An MCP server offering the catalogue's tools; read tools are annotated read-only."""
    tools = [t.Tool(name=x["name"], description=x["description"],
                    input_schema={"type": "object", "properties": x.get("properties", {}), "required": x.get("required", [])},
                    annotations=t.ToolAnnotations(read_only_hint=x["name"].startswith(READ),
                                                  destructive_hint=False if x["name"].startswith(READ) else None))
             for x in catalogue]
    calls = []

    async def list_tools(ctx, params):
        return t.ListToolsResult(tools=tools)

    async def call_tool(ctx, params):
        calls.append((params.name, params.arguments))
        if params.name in fail:
            return t.CallToolResult(content=[t.TextContent(type="text", text='{"error": "DETAILS_LOCKED"}')], is_error=True)
        return t.CallToolResult(content=[t.TextContent(type="text", text=json.dumps({"ok": params.name}))])

    srv = Server("hr-stand-in", on_list_tools=list_tools, on_call_tool=call_tool)
    srv.calls = calls
    return srv


def test_mcp_discovery_finds_the_same_tools_as_the_java_scan(tmp_path):
    catalogue = _hr_catalogue()
    out = tmp_path / "hr"
    out.mkdir()
    archive = subprocess.Popen(["git", "-C", str(LAB), "archive", "baseline-v2/hr-java", "agents/hr-java"], stdout=subprocess.PIPE)
    subprocess.run(["tar", "-x", "-C", str(out), "--strip-components=2"], stdin=archive.stdout, check=True)
    archive.wait()
    from_code = {x["name"] for x in scan.scan(out)["tools"]}
    graph = asyncio.run(discover(stand_in(catalogue), "hr stand-in"))
    from_mcp = {x["name"]: x for x in graph["tools"]}
    assert set(from_mcp) == from_code == {x["name"] for x in catalogue}
    assert from_mcp["get_case"]["changes_records"] is False and from_mcp["get_case"]["risks"][0]["risk"] == "read_only"
    assert from_mcp["update_case_status"]["changes_records"] is True
    assert "readOnlyHint false" in from_mcp["update_case_status"]["changes_records_why"]
    assert from_mcp["get_employee_profile"]["defined_at"]["file"].startswith("MCP server")


def test_annotations_are_hints_and_silence_is_not_read_only():
    tools = [t.Tool(name="close_ticket", input_schema={"type": "object"}),
             t.Tool(name="lookup_order", input_schema={"type": "object"}),
             t.Tool(name="wipe_disk", input_schema={"type": "object"}, annotations=t.ToolAnnotations(destructive_hint=True, read_only_hint=False)),
             t.Tool(name="post_to_slack", input_schema={"type": "object"}, annotations=t.ToolAnnotations(open_world_hint=True))]
    g = {x["name"]: x for x in to_graph_tools(tools, "test")}
    assert g["close_ticket"]["changes_records"] is True and "MCP's default" in g["close_ticket"]["changes_records_why"]
    assert g["lookup_order"]["changes_records"] is False
    assert {r["risk"] for r in g["wipe_disk"]["risks"]} >= {"irreversible"}
    assert any(r["risk"] == "external_communication" for r in g["post_to_slack"]["risks"])


@pytest.fixture
def exporter(monkeypatch):
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "evalgo.run_id=run-mcp")
    monkeypatch.setattr(trace, "_TRACER_PROVIDER_SET_ONCE", trace.Once())
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", None)
    exp = InMemorySpanExporter()
    evalgo_sdk.configure("hr-agent", exporter=exp)
    return exp


def test_the_recording_proxy_forwards_unchanged_and_emits_s1_spans(exporter):
    upstream = stand_in(_hr_catalogue(), fail={"update_request_details"})
    proxy = RecordingProxy(upstream)

    async def agent_session():
        async with Client(proxy.server) as client:
            listed = await client.list_tools()
            ok = await client.call_tool("get_case", {})
            bad = await client.call_tool("update_request_details", {"course_title": "MBA"})
            return listed, ok, bad

    listed, ok, bad = asyncio.run(agent_session())
    assert len(listed.tools) == 9                                                     # same tools through the proxy
    assert json.loads(ok.content[0].text) == {"ok": "get_case"} and bad.is_error       # same results
    assert upstream.calls == [("get_case", {}), ("update_request_details", {"course_title": "MBA"})]
    parsed = otlp.parse([MessageToJson(encode_spans(exporter.get_finished_spans()), indent=None)])
    status, detail = verify.check_spans(parsed, "run-mcp")
    assert status == "met" and "2 tool call span(s), 4 MCP protocol span(s)" in detail, detail
    own = [s for s in parsed["spans"] if s["name"].startswith("execute_tool ")]
    assert [(s["name"], s["status"], s["attributes"].get("error.type")) for s in own] == [
        ("execute_tool get_case", "unset", None), ("execute_tool update_request_details", "error", "tool_error")]
    # the SDK's own MCP spans alone don't meet S1: they carry no arguments hash
    only_protocol = {**parsed, "spans": [s for s in parsed["spans"] if "mcp.method.name" in s["attributes"]]}
    assert verify.check_spans(only_protocol, "run-mcp")[0] == "not met"
    assert "MBA" not in json.dumps(parsed["spans"])                                   # arguments are hashed, never recorded
    assert [c["tool"] for c in proxy.calls] == ["get_case", "update_request_details"]
