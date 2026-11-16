"""The simulated deployment's telemetry exporter (VM side of P1).

A production deployment sends two streams, and so does this one:
  - the agent's own OpenTelemetry export batches, exactly as its SDK sent them to the run's
    collector, with the conversation id and version added as resource attributes (what a
    collector's resource processor does for a deployment);
  - its model gateway's spans, one per model call, in the OpenTelemetry GenAI semantic
    conventions (https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/), the way an
    LLM gateway such as LiteLLM exports them. Message content is opt-in (capture_content).
Both go out as OTLP/HTTP JSON requests (written to the spool; see intake.py).
"""

import base64
import hashlib
import json
import os
import secrets
import time
from pathlib import Path

from evalgo.production import paths


def _attr(key: str, value) -> dict:
    if isinstance(value, bool):
        v = {"boolValue": value}
    elif isinstance(value, int):
        v = {"intValue": str(value)}
    elif isinstance(value, float):
        v = {"doubleValue": value}
    else:
        v = {"stringValue": str(value)}
    return {"key": key, "value": v}


def _attrs(d: dict) -> list[dict]:
    return [_attr(k, v) for k, v in d.items() if v is not None]


def trace_id(conversation: str) -> str:
    return hashlib.sha256(conversation.encode()).hexdigest()[:32]


def _parts(content) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "content": content}]
    parts = []
    for b in content if isinstance(content, list) else []:
        if b.get("type") == "text":
            parts.append({"type": "text", "content": b.get("text", "")})
        elif b.get("type") == "tool_use":
            parts.append({"type": "tool_call", "id": b.get("id"), "name": b.get("name"), "arguments": b.get("input")})
        elif b.get("type") == "tool_result":
            c = b.get("content")
            parts.append({"type": "tool_call_response", "id": b.get("tool_use_id"),
                          "response": c if isinstance(c, str) else json.dumps(c)})
    return parts


def input_messages(body: dict) -> list[dict]:
    msgs = [{"role": "system", "parts": _parts(body["system"])}] if isinstance(body.get("system"), str) else []
    return msgs + [{"role": m.get("role"), "parts": _parts(m.get("content"))} for m in body.get("messages") or []]


def output_messages(resp: dict) -> list[dict]:
    return [{"role": "assistant", "parts": _parts(resp.get("content")), "finish_reason": resp.get("stop_reason")}]


def gateway_batch(raw: list[dict], conversation: str, agent: str, version: str, cohort: dict,
                  capture_content: bool = True) -> dict | None:
    """OTLP JSON for the model calls in `raw` (the gateway's request/response/accounting records)."""
    by_id: dict[str, dict] = {}
    for r in raw:
        by_id.setdefault(r.get("call_id") or f"anon-{len(by_id)}", {})[r["kind"]] = r
    spans, tid = [], trace_id(conversation)
    for call_id, parts in by_id.items():
        req, res, acc = parts.get("request"), parts.get("response"), parts.get("accounting")
        if req is None:
            continue
        body, resp = req.get("body") or {}, (res or {}).get("response") or {}
        usage = resp.get("usage") or {}
        end = (res or acc or parts.get("error") or parts.get("refused_budget") or req)["ts"]
        a = {"gen_ai.operation.name": "chat", "gen_ai.provider.name": "anthropic",
             "gen_ai.request.model": body.get("model"), "gen_ai.response.model": (acc or {}).get("served_model") or resp.get("model"),
             "gen_ai.usage.input_tokens": usage.get("input_tokens"), "gen_ai.usage.output_tokens": usage.get("output_tokens"),
             "gen_ai.conversation.id": conversation,
             "evalgo.cost_usd": (acc or {}).get("cost_usd"), "evalgo.call_id": call_id, **cohort}
        if capture_content:
            a["gen_ai.input.messages"] = json.dumps(input_messages(body))
            if body.get("tools"):
                a["gen_ai.tool.definitions"] = json.dumps([{"type": "function", "name": t.get("name"),
                                                            "description": t.get("description")} for t in body["tools"]])
            if resp:
                a["gen_ai.output.messages"] = json.dumps(output_messages(resp))
        failed = acc is None
        spans.append({"traceId": tid, "spanId": secrets.token_hex(8), "name": f"chat {body.get('model')}", "kind": 3,
                      "startTimeUnixNano": str(int(req["ts"] * 1e9)), "endTimeUnixNano": str(int(end * 1e9)),
                      "attributes": _attrs(a),
                      "status": {"code": 2, "message": "the model call failed"} if failed else {"code": 1}})
    if not spans:
        return None
    resource = _attrs({"service.name": f"{agent}-model-gateway", "service.version": version, "evalgo.agent": agent,
                       "deployment.environment.name": "simulated"})
    return {"resourceSpans": [{"resource": {"attributes": resource},
                               "scopeSpans": [{"scope": {"name": "evalgo.simulated_gateway"}, "spans": spans}]}]}


def tag_agent_lines(lines: list[str], conversation: str, agent: str, version: str) -> tuple[list[dict], list[dict]]:
    """The agent's own export batches with conversation and version on every resource:
    (trace requests, log requests)."""
    traces, logs = [], []
    extra = [_attr("session.id", conversation), _attr("evalgo.agent", agent)]
    for line in lines:
        try:
            batch = json.loads(line)
        except ValueError:
            continue
        for kind, out in (("resourceSpans", traces), ("resourceLogs", logs)):
            if batch.get(kind):
                for rs in batch[kind]:
                    res = rs.setdefault("resource", {}).setdefault("attributes", [])
                    keys = {a.get("key") for a in res}
                    res += [a for a in extra if a["key"] not in keys]
                    if "service.version" not in keys:
                        res.append(_attr("service.version", version))
                out.append({kind: batch[kind]})
    return traces, logs


def export(agent: str, key: str, traces: list[dict], logs: list[dict], folder=None) -> int:
    """Each request as OTLP/HTTP JSON into the spool. Returns how many requests were written."""
    n = 0
    for path, items in (("/v1/traces", traces), ("/v1/logs", logs)):
        for item in items:
            spool_request(agent, path, "application/json", f"Bearer {key}", json.dumps(item).encode(), folder)
            n += 1
    return n


def spool_request(agent: str, path: str, content_type: str, authorization: str, body: bytes,
                  folder: Path | None = None) -> Path:
    """Writer side (the deployment's exporter in the VM): one request, written atomically."""
    out = (folder or paths.root() / "spool") / agent
    out.mkdir(parents=True, exist_ok=True)
    name = f"{time.time_ns()}-{secrets.token_hex(3)}.json"
    tmp = out / f".{name}.tmp"
    tmp.write_text(json.dumps({"path": path, "content_type": content_type, "authorization": authorization,
                               "body_b64": base64.b64encode(body).decode()}))
    os.chmod(tmp, 0o600)
    tmp.rename(out / name)
    return out / name
