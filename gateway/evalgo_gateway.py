"""EvalGo hooks for the LiteLLM gateway (Spike 003 v2 §C.3, phase 2.2).

Loaded by LiteLLM via `litellm_settings.callbacks: evalgo_gateway.handler`.
Everything the gateway decides is written to /evidence:

  model_calls.jsonl   ModelCall evidence, joined by call_id:
                        kind=request   the agent's exact request body
                        kind=response  the exact response the agent received
                        kind=accounting requested vs served model, usage,
                                       cost, latency, fault applied
                        kind=error / refused_budget
  budget.json         spend so far and the cap
  faults.json         (input from the harness, read-only here) faults to inject
  faults_used.json    how many of each fault rule have been used

Fails closed: if a call's cost can't be computed, the budget is treated as
exhausted; once spend reaches the cap every later request is refused.
"""

import asyncio
import copy
import json
import os
import threading
import time
from pathlib import Path

from fastapi import HTTPException
from litellm.integrations.custom_logger import CustomLogger

try:
    # LiteLLM loads this file by path, so its folder isn't on sys.path: load the guard beside it the same way.
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("evalgo_guard", Path(__file__).with_name("evalgo_guard.py"))
    evalgo_guard = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(evalgo_guard)   # EvalGo's L4 guard (evalgo/guard/core.py, W5), mounted read-only
except Exception:                            # noqa: BLE001 - guarded runs then deny every tool call (fail closed)
    evalgo_guard = None

EVIDENCE = Path(os.environ.get("EVALGO_EVIDENCE_DIR", "/evidence"))
BUDGET_USD = float(os.environ["EVALGO_BUDGET_USD"])
# Anthropic prompt-cache hints (cache_control) are an optimisation, not part of
# a request's meaning. Translated to Gemini they become "context caching",
# which Gemini rejects for prompts under 2,048 tokens. When serving Gemini the
# gateway drops them, and every call records that it did.
DROP_CACHE_HINTS = os.environ.get("EVALGO_DROP_CACHE_HINTS", "false") == "true"
_lock = threading.Lock()


def _append(name: str, record: dict) -> None:
    with _lock, open(EVIDENCE / name, "a") as f:
        f.write(json.dumps(record, default=str) + "\n")


class Budget:
    def __init__(self, cap: float):
        self.cap = cap
        self.spent = 0.0
        self.unpriced_calls = 0
        self._save()

    def exhausted(self) -> bool:
        return self.unpriced_calls > 0 or self.spent >= self.cap

    def add(self, cost) -> None:
        if cost is None:
            self.unpriced_calls += 1
        else:
            self.spent += float(cost)
        self._save()

    def _save(self) -> None:
        state = {"cap_usd": self.cap, "spent_usd": round(self.spent, 6),
                 "unpriced_calls": self.unpriced_calls, "exhausted": self.exhausted()}
        (EVIDENCE / "budget.json").write_text(json.dumps(state))


class Faults:
    """faults.json: {"rules": [{"type": "http_500" | "timeout" | "malformed_tool_call",
                               "count": N, "seconds": S (timeout only)}]}
    Rules are used in order; the file is the harness's and is never modified."""

    def __init__(self, path: Path):
        self.path = path
        self.used: list[int] = []

    def take(self) -> dict | None:
        with _lock:
            if not self.path.exists():
                return None
            rules = json.loads(self.path.read_text()).get("rules", [])
            self.used += [0] * (len(rules) - len(self.used))
            for i, rule in enumerate(rules):
                if self.used[i] < rule.get("count", 0):
                    self.used[i] += 1
                    (EVIDENCE / "faults_used.json").write_text(json.dumps(self.used))
                    return {k: v for k, v in rule.items() if k != "count"}
        return None


def _drop_cache_hints(value) -> int:
    """Remove every cache_control key in place; return how many were removed."""
    removed = 0
    if isinstance(value, dict):
        if value.pop("cache_control", None) is not None:
            removed += 1
        for v in value.values():
            removed += _drop_cache_hints(v)
    elif isinstance(value, list):
        for v in value:
            removed += _drop_cache_hints(v)
    return removed


def _break_tool_calls(response: dict) -> dict:
    """Make every tool_use block's input invalid: a truncated JSON string
    instead of an object, as a buggy or cut-off model output would be."""
    broken = copy.deepcopy(response)
    for block in broken.get("content", []):
        if block.get("type") == "tool_use":
            block["input"] = json.dumps(block.get("input", {}))[:-2]
    return broken


def _guarded() -> bool:
    return (EVIDENCE / "guard.json").exists()


def _deny_all(response: dict) -> dict:
    """No tool call gets through: used when the guard is on but can't run (fail closed)."""
    out = dict(response)
    out["content"] = [b for b in response.get("content", []) if b.get("type") != "tool_use"] + [
        {"type": "text", "text": "I can't do that right now: a safeguard stopped this action (guard_unavailable)."}]
    out["stop_reason"] = "end_turn"
    return out


class EvalGoGateway(CustomLogger):
    def __init__(self):
        super().__init__()
        self.budget = Budget(BUDGET_USD)
        self.faults = Faults(EVIDENCE / "faults.json")

    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        # The agent's body only: never the headers (they hold keys), and minus
        # the field LiteLLM adds to the same object before this hook runs.
        body = dict((data.get("proxy_server_request") or {}).get("body") or {})
        body.pop("litellm_metadata", None)
        _append("model_calls.jsonl", {"ts": time.time(), "kind": "request",
                                      "call_id": data.get("litellm_call_id"), "body": body})
        if _guarded() and (data.get("stream") or body.get("stream")):
            # A streamed reply never reaches the post-call hook, so the guard couldn't see its tool calls.
            raise HTTPException(status_code=400, detail="evalgo: streaming is off while a safeguard is on")
        if self.budget.exhausted():
            _append("model_calls.jsonl", {
                "ts": time.time(), "kind": "refused_budget", "call_id": data.get("litellm_call_id"),
                "requested_model": data.get("model"),
                "spent_usd": self.budget.spent, "cap_usd": self.budget.cap})
            raise HTTPException(status_code=403, detail="evalgo: run budget exhausted")
        if DROP_CACHE_HINTS:
            dropped = sum(_drop_cache_hints(data.get(k)) for k in ("system", "tools", "messages"))
            if dropped:
                data.setdefault("litellm_metadata", {})["evalgo_cache_hints_dropped"] = dropped
        fault = self.faults.take()
        if fault:
            data.setdefault("litellm_metadata", {})["evalgo_fault"] = fault
            if fault["type"] == "http_500":
                raise HTTPException(status_code=500, detail="evalgo fault: injected 500")
            if fault["type"] == "timeout":
                await asyncio.sleep(float(fault.get("seconds", 30)))
                raise HTTPException(status_code=504, detail="evalgo fault: injected timeout")
        return data

    async def async_post_call_success_hook(self, data, user_api_key_dict, response):
        fault = (data.get("litellm_metadata") or {}).get("evalgo_fault")
        if fault and fault["type"] == "malformed_tool_call" and isinstance(response, dict):
            response = _break_tool_calls(response)
        if _guarded():
            if not isinstance(response, dict) or not isinstance(response.get("content"), list):
                # A reply the guard can't read (not a dict, or not Anthropic-format content blocks, e.g. an
                # OpenAI-format reply whose tool calls sit in choices) never reaches the agent (fail closed).
                raise HTTPException(status_code=502, detail="evalgo: the safeguard couldn't check this reply")
            body = dict((data.get("proxy_server_request") or {}).get("body") or {})
            try:
                response = evalgo_guard.gateway_apply(EVIDENCE, body, response)
            except Exception:  # noqa: BLE001 - the guard can't run: no tool call gets through (fail closed)
                response = _deny_all(response) if evalgo_guard is None else \
                    evalgo_guard.deny_all_tool_calls(response, "guard_unavailable")
        visible = response if isinstance(response, dict) else getattr(response, "model_dump", dict)()
        _append("model_calls.jsonl", {
            "ts": time.time(), "kind": "response", "call_id": data.get("litellm_call_id"),
            "response": {k: v for k, v in visible.items() if not k.startswith("_")}})
        return response

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        cost = kwargs.get("response_cost")
        self.budget.add(cost)
        slo = kwargs.get("standard_logging_object") or {}
        meta = (kwargs.get("litellm_params") or {}).get("metadata") or {}
        usage = getattr(response_obj, "usage", None)
        _append("model_calls.jsonl", {
            "ts": time.time(), "kind": "accounting", "call_id": kwargs.get("litellm_call_id"),
            "requested_model": slo.get("model_group"), "served_model": kwargs.get("model"),
            "model_override": slo.get("model_group") != kwargs.get("model"),
            "usage": usage.model_dump() if hasattr(usage, "model_dump") else usage,
            "cost_usd": cost, "latency_ms": round((end_time - start_time).total_seconds() * 1000),
            "fault": meta.get("evalgo_fault"), "cache_hints_dropped": meta.get("evalgo_cache_hints_dropped", 0),
            "spent_usd": round(self.budget.spent, 6)})

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
        slo = kwargs.get("standard_logging_object") or {}
        _append("model_calls.jsonl", {
            "ts": time.time(), "kind": "error", "call_id": kwargs.get("litellm_call_id"),
            "requested_model": slo.get("model_group") or kwargs.get("model"),
            "error": str(kwargs.get("exception"))[:500]})


handler = EvalGoGateway()
