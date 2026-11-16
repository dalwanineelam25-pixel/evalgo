"""MCP tool adapter (Arch §13.2 Release 2, §16; tracker U8). Persona: engineer.

Two jobs, both built on the official MCP Python SDK (`mcp`, which negotiates the stateless
2026-07-28 protocol and falls back to the 2025-11-25 handshake: modelcontextprotocol.io/specification):

1. **Discovery.** `discover(target)` asks an MCP server for its tools (`tools/list`) and turns them
   into capability-graph tools, like the static scan does for code. Tool annotations are hints
   from the server and are treated as untrusted (spec: readOnlyHint defaults to false,
   destructiveHint to true), so everything here is INFERRED.

2. **Observation and binding.** `RecordingProxy(upstream)` is an MCP server that sits between an
   agent and the MCP server it uses (S3: the agent's MCP address is a setting, pointed at the
   proxy in the sandbox). It forwards every `tools/list` and `tools/call` unchanged and records
   each call as an OpenTelemetry `execute_tool` span (S1: tool name, arguments hash, ERROR with
   error.type when the tool fails), so an agent whose tools are MCP gets tool-call evidence with
   no change to its code.
"""

import json
from contextlib import asynccontextmanager

import mcp.types as t
from mcp import Client
from mcp.server.lowlevel import Server

from evalgo.scan import READ_VERBS, RISKS, WRITE_VERBS, _words

SOURCE = "MCP server (tools/list)"


async def list_tools(target) -> list[t.Tool]:
    """Every tool the server offers, following pagination. target: a Streamable HTTP URL,
    StdioServerParameters, or (in tests) a Server instance."""
    out, cursor = [], None
    async with Client(target) as client:
        while True:
            res = await client.list_tools(cursor=cursor) if cursor else await client.list_tools()
            out += res.tools
            cursor = res.next_cursor if hasattr(res, "next_cursor") else getattr(res, "nextCursor", None)
            if not cursor:
                return out


def to_graph_tools(tools: list[t.Tool], where: str) -> list[dict]:
    """Capability-graph tools from an MCP tool list. What a tool changes comes from its
    annotations (hints) and, when they're silent, its name; the source is cited as the server."""
    out = []
    for tool in tools:
        ann = tool.annotations
        read_only = ann.read_only_hint if ann and ann.read_only_hint is not None else None
        destructive = ann.destructive_hint if ann and ann.destructive_hint is not None else None
        verb = (_words(tool.name) or [""])[0]
        if read_only is True:
            changes, why = False, "the server marks it read-only (readOnlyHint, a hint)"
        elif read_only is False:
            changes, why = True, "the server says it isn't read-only (readOnlyHint false)"
        elif verb in WRITE_VERBS:
            changes, why = True, f"no annotation; its name starts with “{verb}” (MCP's default is not read-only)"
        elif verb in READ_VERBS:
            changes, why = False, f"no annotation; its name starts with “{verb}”"
        else:
            changes, why = None, "no annotation and the name doesn't say"
        risks = []
        for risk, rx in RISKS.items():
            hit = rx.search(tool.name) or (risk not in ("irreversible", "identity_or_permissions") and rx.search(tool.description or ""))
            if hit and (risk not in ("irreversible", "identity_or_permissions") or changes):
                risks.append({"risk": risk, "why": f"“{hit.group(0).strip()}” in its name or description"})
        if changes and destructive is True and not any(r["risk"] == "irreversible" for r in risks):
            risks.append({"risk": "irreversible", "why": "the server marks it destructive (destructiveHint)"})
        if ann and ann.open_world_hint:
            risks.append({"risk": "external_communication", "why": "the server says it reaches outside systems (openWorldHint)"})
        if changes is False:
            risks.insert(0, {"risk": "read_only", "why": why})
        elif changes and not risks:
            risks.append({"risk": "changes_records", "why": why})
        schema = tool.input_schema if isinstance(tool.input_schema, dict) else {}
        out.append({
            "name": tool.name, "description": (tool.description or "")[:400] or None,
            "defined_at": {"file": f"{SOURCE} {where}", "line": None, "quote": json.dumps(schema.get("properties", {}))[:160]},
            "found_by": "MCP tools/list", "handler": None, "side_effects": [], "changes_records": changes,
            "changes_records_why": why, "risks": risks, "events": [], "traced": False,
            "annotations": ann.model_dump(exclude_none=True) if ann else {},
        })
    return out


async def discover(target, where: str = "") -> dict:
    """A capability graph of an MCP server's tools (what an agent using it can do)."""
    tools = await list_tools(target)
    return {"format": "evalgo-capability-graph/v0", "from": "mcp", "server": where, "tools": to_graph_tools(tools, where),
            "limitations": ["Tool annotations are hints the server gives; a sandbox run proves what a tool changes."]}


class RecordingProxy:
    """An MCP server that forwards to `upstream` and records each tool call as an execute_tool span.
    Nothing is changed on the way through: same tools, same arguments, same results."""

    def __init__(self, upstream, name: str = "evalgo-mcp-proxy"):
        self.upstream = upstream
        self.calls: list[dict] = []        # what the proxy saw, for the sandbox's evidence
        self._client = None
        self.server = Server(name, version="0.1.0", lifespan=self._lifespan,
                             on_list_tools=self._list_tools, on_call_tool=self._call_tool)

    @asynccontextmanager
    async def _lifespan(self, _server):
        async with Client(self.upstream) as client:
            self._client = client
            try:
                yield {}
            finally:
                self._client = None

    async def _list_tools(self, ctx, params) -> t.ListToolsResult:
        res = await self._client.list_tools(cursor=params.cursor) if params and params.cursor else await self._client.list_tools()
        return t.ListToolsResult(tools=res.tools, nextCursor=getattr(res, "next_cursor", None))

    async def _call_tool(self, ctx, params: t.CallToolRequestParams) -> t.CallToolResult:
        import evalgo_sdk
        args = params.arguments or {}
        with evalgo_sdk.tool_span(params.name, args) as span:
            span.set_attribute("gen_ai.tool.type", "extension")
            span.set_attribute("evalgo.tool.via", "mcp")
            try:
                result = await self._client.call_tool(params.name, args)
            except Exception as e:   # a protocol error (unknown tool, bad arguments): the agent sees it as before
                self.calls.append({"tool": params.name, "args_sha256": evalgo_sdk.args_sha256(args), "error": type(e).__name__})
                raise
            if result.is_error:
                evalgo_sdk.fail(span, "tool_error")
            self.calls.append({"tool": params.name, "args_sha256": evalgo_sdk.args_sha256(args), "is_error": bool(result.is_error)})
            return result
