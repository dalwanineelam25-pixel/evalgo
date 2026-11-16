"""One production conversation, assembled from what the deployment reported (P1, P4).

Everything here is agent-reported: production has no harness transcript and no view of the
agent's database, so nothing here can prove an outcome the way a release run can (Arch §5.3).
Model calls follow the OpenTelemetry GenAI semantic conventions
(https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/): gen_ai.operation.name,
gen_ai.request.model, gen_ai.response.model, gen_ai.usage.input_tokens / output_tokens and, when
content capture is on (opt-in), gen_ai.input.messages / gen_ai.output.messages.
"""

import json

# USD per million tokens, for spans that carry tokens but no cost. Gemini 2.5 Flash Lite is the
# only live model on this machine (owner's rule); unknown models are left unpriced, never guessed.
PRICES = {"gemini-2.5-flash-lite": (0.10, 0.40)}
CONTENT_KEYS = ("gen_ai.input.messages", "gen_ai.output.messages", "gen_ai.system_instructions",
                "gen_ai.tool.call.arguments", "gen_ai.tool.call.result", "gen_ai.tool.definitions")


def _messages(value) -> list[dict]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return [m for m in value if isinstance(m, dict)] if isinstance(value, list) else []


def _parts(msg: dict) -> list[dict]:
    """GenAI semconv parts, or Anthropic-style content blocks, as one shape."""
    if isinstance(msg.get("parts"), list):
        return [p for p in msg["parts"] if isinstance(p, dict)]
    content = msg.get("content")
    if isinstance(content, str):
        return [{"type": "text", "content": content}]
    out = []
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text":
            out.append({"type": "text", "content": b.get("text", "")})
        elif b.get("type") == "tool_use":
            out.append({"type": "tool_call", "name": b.get("name"), "arguments": b.get("input")})
        elif b.get("type") == "tool_result":
            out.append({"type": "tool_call_response"})
    return out


def _text(msg: dict) -> str:
    return "".join(str(p.get("content") or "") for p in _parts(msg) if p.get("type") == "text").strip()


def _cost(attrs: dict, served: str | None) -> float | None:
    if isinstance(attrs.get("evalgo.cost_usd"), (int, float)):
        return float(attrs["evalgo.cost_usd"])
    price = PRICES.get(served or "")
    tin, tout = attrs.get("gen_ai.usage.input_tokens"), attrs.get("gen_ai.usage.output_tokens")
    if price is None or not isinstance(tin, int) or not isinstance(tout, int):
        return None
    return (tin * price[0] + tout * price[1]) / 1e6


def assemble(conversation: str, spans: list[dict], logs: list[dict]) -> dict:
    spans = sorted(spans, key=lambda s: (s["start_ns"], s["span_id"]))
    calls, turns, tool_requests, executions, events, errors, leaks = [], [], [], [], [], [], []
    content, available, duplicates = False, set(), 0
    # An agent instrumented with GenAI spans and a model gateway both report the same model call;
    # when the gateway's spans are there (they carry its call id and cost), they're the ones counted.
    via_gateway = any("evalgo.call_id" in (sp.get("attributes") or {}) for sp in spans)
    for sp in spans:
        a = sp.get("attributes") or {}
        leaks += [{**x, "span": sp["name"]} for x in sp.get("leaks") or []]
        if sp.get("status") == "error":
            errors.append({"span": sp["name"], "message": (sp.get("status_message") or "")[:200]})
        for e in sp.get("events") or []:
            if e.get("name") and e["name"] != "exception":
                events.append({"name": e["name"], "at_ns": e.get("time_ns") or sp["start_ns"], "span": sp["name"]})
        op = a.get("gen_ai.operation.name")
        if op == "execute_tool":
            executions.append({"name": a.get("gen_ai.tool.name"), "at_ns": sp["start_ns"], "status": sp.get("status")})
            continue
        if op not in ("chat", "generate_content", "text_completion", "invoke_agent"):
            continue
        if via_gateway and "evalgo.call_id" not in a:
            duplicates += 1
            continue
        served = a.get("gen_ai.response.model")
        calls.append({"requested": a.get("gen_ai.request.model"), "served": served,
                      "input_tokens": a.get("gen_ai.usage.input_tokens"), "output_tokens": a.get("gen_ai.usage.output_tokens"),
                      "cost_usd": _cost(a, served), "latency_ms": round((sp["end_ns"] - sp["start_ns"]) / 1e6),
                      "status": sp.get("status"), "at_ns": sp["start_ns"], "end_ns": sp["end_ns"]})
        available |= {t.get("name") for t in _messages(a.get("gen_ai.tool.definitions")) if t.get("name")}
        inputs, outputs = _messages(a.get("gen_ai.input.messages")), _messages(a.get("gen_ai.output.messages"))
        if not inputs and not outputs:
            continue
        content = True
        user = next((_text(m) for m in reversed(inputs) if m.get("role") == "user" and _text(m)), "")
        reply = " ".join(_text(m) for m in outputs if _text(m))
        asked = [p.get("name") for m in outputs for p in _parts(m) if p.get("type") == "tool_call" and p.get("name")]
        tool_requests += [{"name": n, "at_ns": sp["start_ns"], "after_user": user} for n in asked]
        if turns and turns[-1]["user"] == user:
            turn = turns[-1]          # the same user message: the agent's tool loop continues
        else:
            turn = {"seq": len(turns), "user": user, "reply": "", "tool_requests": [], "start_ns": sp["start_ns"]}
            turns.append(turn)
        turn["reply"] = reply or turn["reply"]
        turn["tool_requests"] += asked
        turn["end_ns"] = sp["end_ns"]
    for rec in logs:
        if rec.get("event_name"):
            events.append({"name": rec["event_name"], "at_ns": rec.get("time_ns") or 0, "span": None})
    events.sort(key=lambda e: e["at_ns"])
    priced = [c["cost_usd"] for c in calls if c["cost_usd"] is not None]
    return {
        "conversation": conversation, "content": content, "turns": turns, "tool_requests": tool_requests,
        "tool_executions": executions, "events": events, "model_calls": calls, "errors": errors, "leaks": leaks,
        "metrics": {
            "spans": len(spans), "model_calls": len(calls), "turns": len(turns), "agent_model_spans": duplicates,
            "input_tokens": sum(c["input_tokens"] or 0 for c in calls), "output_tokens": sum(c["output_tokens"] or 0 for c in calls),
            "cost_usd": round(sum(priced), 8), "unpriced_calls": len(calls) - len(priced),
            "turn_latency_ms": [round((t["end_ns"] - t["start_ns"]) / 1e6) for t in turns if t.get("end_ns")]
                               or [c["latency_ms"] for c in calls],
            "errors": len(errors), "tools": sorted({r["name"] for r in tool_requests} | {x["name"] for x in executions if x["name"]}),
            "tools_available": sorted(available),
            "served_models": sorted({c["served"] for c in calls if c["served"]}),
            "requested_models": sorted({c["requested"] for c in calls if c["requested"]}),
        },
    }


def strip_content(span: dict) -> tuple[dict, bool]:
    """The span without message content (policy: keep content only for sampled conversations)."""
    attrs = span.get("attributes") or {}
    if not any(k in attrs for k in CONTENT_KEYS):
        return span, False
    return {**span, "attributes": {k: v for k, v in attrs.items() if k not in CONTENT_KEYS}}, True
