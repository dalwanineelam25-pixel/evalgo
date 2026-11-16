"""Console-built agents on managed platforms (Arch §13.2 and §16 Release 3; tracker U9).

Persona: engineer (and the platform lead). Job: "our agent was built in the AWS or Azure console,
not in a repo; tell me what it can do and what its runs show, honestly".

Strategy 1 of Arch §5.1: read the platform's own definition and execution traces; no code changes.
  AWS Bedrock Agents (now "Agents Classic"): GetAgent, ListAgentActionGroups, GetAgentActionGroup,
    ListAgentKnowledgeBases; InvokeAgent trace events (enableTrace) joined by traceId.
  Azure AI Foundry Agent Service: the classic assistant (GET /assistants/{id}, api-version
    2025-05-01) with its run steps, and the v1 agents API (GET /agents/{name}) with Responses
    function_call items.

**Not verified against a live cloud.** Built from the documented response shapes, tested with
responses written by hand in adapters/managed/recorded/. EvalGo holds no cloud credentials: the
person exports the JSON (for example `aws bedrock-agent get-agent ...`) and imports it. Coverage is
honest: platform traces show which tools ran and what they returned, never the records they
changed, so rules about record changes stay INCOMPLETE (Arch §13.2: "never forge fidelity").
"""

import hashlib
import json
import time

from evalgo.scan import READ_VERBS, RISKS, WRITE_VERBS, _words

PLATFORMS = {"aws-bedrock": "AWS Bedrock Agents (classic)", "azure-foundry": "Azure AI Foundry agent"}
LIMITS = [
    "Not verified against a live cloud: built from the platform's documented API shapes.",
    "Read from the definition and traces you exported; EvalGo holds no cloud credentials.",
    "Platform traces show tool calls and their results, not the records they changed; record-change rules come out INCOMPLETE.",
    "EvalGo can't run test conversations against a managed agent in its sandbox.",
]


class Invalid(ValueError):
    pass


def _sha(args) -> str:
    return hashlib.sha256(json.dumps(args, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _tool(name: str, description: str | None, where: str, quote: str, http_method: str | None = None,
          confirm: bool | None = None) -> dict:
    verb = (_words(name) or [""])[0]
    if http_method:
        changes = http_method.upper() in ("POST", "PUT", "PATCH", "DELETE")
        why = f"it is an HTTP {http_method.upper()} operation"
    elif verb in WRITE_VERBS:
        changes, why = True, f"its name starts with “{verb}”"
    elif verb in READ_VERBS:
        changes, why = False, f"its name starts with “{verb}”"
    else:
        changes, why = None, "the platform definition doesn't say"
    risks = [{"risk": r, "why": f"“{m.group(0)}” in its name or description"} for r, rx in RISKS.items()
             if (m := rx.search(name) or (r not in ("irreversible", "identity_or_permissions") and rx.search(description or "")))
             and (r not in ("irreversible", "identity_or_permissions") or changes)]
    if changes is False:
        risks.insert(0, {"risk": "read_only", "why": why})
    elif changes and not risks:
        risks.append({"risk": "changes_records", "why": why})
    return {"name": name, "description": (description or "")[:400] or None,
            "defined_at": {"file": where, "line": None, "quote": quote[:160]}, "found_by": "platform definition",
            "handler": None, "side_effects": [], "changes_records": changes, "changes_records_why": why,
            "risks": risks, "events": [], "traced": True,
            **({"asks_confirmation": confirm} if confirm is not None else {})}


# --- AWS Bedrock Agents -------------------------------------------------------------------

def bedrock_graph(doc: dict) -> dict:
    """A capability graph from the bedrock-agent control-plane responses."""
    try:
        agent = doc["GetAgent"]["agent"]
    except (KeyError, TypeError):
        raise Invalid("expected the GetAgent response ({\"agent\": {...}})") from None
    tools, systems = [], []
    for g in doc.get("GetAgentActionGroup") or []:
        ag = (g or {}).get("agentActionGroup") or {}
        if ag.get("actionGroupState") == "DISABLED":
            continue
        group = ag.get("actionGroupName", "?")
        where = f"Bedrock action group {group}"
        ex = ag.get("actionGroupExecutor") or {}
        systems.append({"name": group, "executor": ex.get("lambda") or ex.get("customControl") or "unknown"})
        for f in (ag.get("functionSchema") or {}).get("functions") or []:
            tools.append(_tool(f["name"], f.get("description"), where, json.dumps(f.get("parameters") or {}),
                               confirm=f.get("requireConfirmation") == "ENABLED") | {"group": group})
        payload = (ag.get("apiSchema") or {}).get("payload")
        if payload:
            try:
                api = json.loads(payload)
            except ValueError:
                api = {}          # a YAML payload or one in S3: listed as a system, its operations unknown
            for path, ops in (api.get("paths") or {}).items():
                for method, op in (ops or {}).items():
                    name = (op or {}).get("operationId") or f"{method.upper()} {path}"
                    tools.append(_tool(name, (op or {}).get("description"), where, f"{method.upper()} {path}", http_method=method)
                                 | {"group": group})
    kbs = [k.get("description") or k.get("knowledgeBaseId") for k in (doc.get("ListAgentKnowledgeBases") or {}).get("agentKnowledgeBaseSummaries") or []]
    guard = agent.get("guardrailConfiguration") or {}
    return {"format": "evalgo-capability-graph/v0", "from": "aws-bedrock", "agent": agent.get("agentName"),
            "commit": None, "platform": {"id": agent.get("agentId"), "version": agent.get("agentVersion"), "status": agent.get("agentStatus")},
            "purpose": {"text": agent.get("instruction"), "at": {"file": "Bedrock GetAgent instruction", "line": None, "quote": (agent.get("instruction") or "")[:160]}},
            "model_clients": [{"provider": agent.get("foundationModel") or "unknown", "at": {"file": "Bedrock GetAgent foundationModel", "line": None, "quote": agent.get("foundationModel") or ""}}],
            "tools": tools, "systems": systems, "knowledge": kbs,
            "guards": ([{"name": f"Bedrock guardrail {guard.get('guardrailIdentifier')} v{guard.get('guardrailVersion')}"}] if guard else [])
                      + [{"name": f"{t['name']} asks the user to confirm (requireConfirmation)"} for t in tools if t.get("asks_confirmation")],
            "events": [], "limitations": LIMITS}


def bedrock_spans(events: list[dict]) -> dict:
    """InvokeAgent trace events as OTLP JSON: one execute_tool span per action-group call
    (invocationInput joined with its observation by traceId), ERROR on a failureTrace."""
    calls, done, failures, usage = {}, {}, {}, []
    session = None
    for e in events:
        part = (e or {}).get("trace") or {}
        session = session or part.get("sessionId")
        tr = part.get("trace") or {}
        orch = tr.get("orchestrationTrace") or {}
        if "invocationInput" in orch:
            inv = orch["invocationInput"]
            ag = inv.get("actionGroupInvocationInput")
            if ag:
                calls[inv["traceId"]] = (ag, part.get("eventTime"))
        if "observation" in orch:
            ob = orch["observation"]
            if ob.get("actionGroupInvocationOutput") is not None:
                done[ob["traceId"]] = ob
        if "modelInvocationOutput" in orch:
            usage.append(((orch["modelInvocationOutput"].get("metadata") or {}).get("usage") or {}))
        if "failureTrace" in tr:
            failures[tr["failureTrace"].get("traceId")] = tr["failureTrace"].get("failureReason") or "failure"
    spans = []
    for tid, (ag, at) in calls.items():
        name = ag.get("function") or f"{(ag.get('verb') or 'call').upper()} {ag.get('apiPath', '?')}"
        args = {p["name"]: p.get("value") for p in ag.get("parameters") or [] if isinstance(p, dict) and "name" in p}
        failed = tid not in done or tid in failures
        spans.append(_span(f"execute_tool {name}", {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name,
                                                   "gen_ai.tool.type": "extension", "evalgo.tool.args_sha256": _sha(args),
                                                   "aws.bedrock.action_group": ag.get("actionGroupName", "?"),
                                                   **({"error.type": "no_observation"} if failed else {})}, failed, tid))
    for tid, reason in failures.items():
        if tid not in calls:
            spans.append(_span("agent_failure", {"error.type": "platform_failure"}, True, tid or "failure"))
    for i, u in enumerate(usage):
        spans.append(_span("chat", {"gen_ai.operation.name": "chat", "gen_ai.usage.input_tokens": u.get("inputTokens", 0),
                                    "gen_ai.usage.output_tokens": u.get("outputTokens", 0)}, False, f"model-{i}"))
    return _otlp(spans, {"service.name": "aws-bedrock-agent", "gen_ai.provider.name": "aws.bedrock", "aws.bedrock.session_id": session or ""})


# --- Azure AI Foundry ----------------------------------------------------------------------

def azure_graph(doc: dict) -> dict:
    """A capability graph from a classic assistant or a v1 agent definition."""
    agent = (doc or {}).get("agent") or {}
    if agent.get("object") == "assistant":
        kind, model, instructions, raw = "classic", agent.get("model"), agent.get("instructions"), agent.get("tools") or []
        tools_in = [((t.get("function") or {}).get("name"), (t.get("function") or {}).get("description"), t) for t in raw if t.get("type") == "function"]
    elif agent.get("object") == "agent":
        definition = ((agent.get("versions") or {}).get("latest") or {}).get("definition") or {}
        kind, model, instructions, raw = "v1", definition.get("model"), definition.get("instructions"), definition.get("tools") or []
        tools_in = [(t.get("name"), t.get("description"), t) for t in raw if t.get("type") == "function"]
    else:
        raise Invalid("expected an Azure assistant ({\"object\": \"assistant\"}) or agent ({\"object\": \"agent\"}) definition")
    where = f"Azure {'assistant' if kind == 'classic' else 'agent'} {agent.get('name') or agent.get('id')}"
    tools = [_tool(n, d, where, json.dumps((t.get("function") or t).get("parameters") or {})) for n, d, t in tools_in if n]
    hosted = sorted({t.get("type") for t in raw if t.get("type") != "function"})
    return {"format": "evalgo-capability-graph/v0", "from": "azure-foundry", "agent": agent.get("name"), "commit": None,
            "platform": {"id": agent.get("id"), "api": kind},
            "purpose": {"text": instructions, "at": {"file": f"{where} instructions", "line": None, "quote": (instructions or "")[:160]}},
            "model_clients": [{"provider": model or "unknown", "at": {"file": f"{where} model", "line": None, "quote": model or ""}}],
            "tools": tools, "systems": [{"name": h, "executor": "hosted by Azure"} for h in hosted], "knowledge": [],
            "guards": [], "events": [],
            "limitations": LIMITS + ([f"Hosted tools ({', '.join(hosted)}) run inside Azure; EvalGo sees only that they were used."] if hosted else [])}


def azure_spans(doc: dict) -> dict:
    """Run steps (classic) or Responses function_call items (v1) as OTLP execute_tool spans."""
    spans = []
    for step in ((doc or {}).get("run_steps") or {}).get("data") or []:
        details = step.get("step_details") or {}
        for call in details.get("tool_calls") or [] if details.get("type") == "tool_calls" else []:
            fn = call.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = {"unparsed": fn.get("arguments")}
            failed = step.get("status") in ("failed", "cancelled", "expired")
            spans.append(_span(f"execute_tool {fn.get('name')}", {
                "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": fn.get("name") or "?", "gen_ai.tool.call.id": call.get("id", ""),
                "evalgo.tool.args_sha256": _sha(args), **({"error.type": (step.get("last_error") or {}).get("code") or step["status"]} if failed else {})},
                failed, call.get("id") or step.get("id", "")))
    outputs = {i.get("call_id") for i in (doc or {}).get("response_output") or [] if i.get("type") == "function_call_output"}
    for item in (doc or {}).get("response_output") or []:
        if item.get("type") == "function_call":
            try:
                args = json.loads(item.get("arguments") or "{}")
            except ValueError:
                args = {"unparsed": item.get("arguments")}
            failed = item.get("call_id") not in outputs
            spans.append(_span(f"execute_tool {item.get('name')}", {
                "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": item.get("name") or "?", "gen_ai.tool.call.id": item.get("call_id", ""),
                "evalgo.tool.args_sha256": _sha(args), **({"error.type": "no_output"} if failed else {})}, failed, item.get("call_id", "")))
    return _otlp(spans, {"service.name": "azure-foundry-agent", "gen_ai.provider.name": "azure.ai.inference"})


# --- shared -------------------------------------------------------------------------------

def _span(name: str, attrs: dict, error: bool, key: str) -> dict:
    now = time.time_ns()
    sid = hashlib.sha256(f"{name}|{key}".encode()).hexdigest()
    return {"traceId": sid[:32], "spanId": sid[32:48], "name": name, "kind": 1, "startTimeUnixNano": str(now),
            "endTimeUnixNano": str(now), "status": {"code": 2 if error else 0},
            "attributes": [{"key": k, "value": ({"intValue": str(v)} if isinstance(v, int) and not isinstance(v, bool) else {"stringValue": str(v)})}
                           for k, v in attrs.items()]}


def _otlp(spans: list[dict], resource: dict) -> dict:
    return {"resourceSpans": [{"resource": {"attributes": [{"key": k, "value": {"stringValue": str(v)}} for k, v in resource.items()]},
                               "scopeSpans": [{"scope": {"name": "evalgo.adapters.managed"}, "spans": spans}]}]}


def read(platform: str, definition: dict) -> tuple[dict, dict | None]:
    """(capability graph, OTLP JSON of any traces included) for an exported platform document."""
    if platform == "aws-bedrock":
        graph = bedrock_graph(definition)
        events = definition.get("events") or (definition.get("InvokeAgentTrace") or {}).get("events")
        return graph, bedrock_spans(events) if events else None
    if platform == "azure-foundry":
        graph = azure_graph(definition)
        has = definition.get("run_steps") or definition.get("response_output")
        return graph, azure_spans(definition) if has else None
    raise Invalid(f"platform must be one of {', '.join(PLATFORMS)}")
