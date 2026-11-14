"""Convert a lab ITSM fixture's `model_script` into the Anthropic Messages
responses the fake upstream serves in order (gateway "script" mode).

This lets the agent run in its REAL model mode (langchain-anthropic ->
gateway -> upstream) with no key and no spend: the model's decisions are
the fixture's, everything else is the real code path.
"""


def to_anthropic_responses(model_script: list[dict], model: str = "claude-haiku-5-5") -> list[dict]:
    responses = []
    for turn_no, turn in enumerate(model_script, 1):
        if "content_blocks" in turn:  # already Anthropic content (e.g. the CSM fixtures)
            content = [dict(b, id=f"toolu_s{turn_no:02d}_{i}") if b["type"] == "tool_use" else b
                       for i, b in enumerate(turn["content_blocks"], 1)]
            has_tools = any(b["type"] == "tool_use" for b in content)
            responses.append({"id": f"msg_script_{turn_no:03d}", "type": "message", "role": "assistant",
                              "model": model, "content": content, "stop_sequence": None,
                              "stop_reason": "tool_use" if has_tools else "end_turn",
                              "usage": {"input_tokens": 3000, "output_tokens": 400}})
            continue
        content = []
        if turn.get("content"):
            content.append({"type": "text", "text": turn["content"]})
        for i, call in enumerate(turn.get("tool_calls") or [], 1):
            content.append({"type": "tool_use", "id": f"toolu_s{turn_no:02d}_{i}",
                            "name": call["name"], "input": call.get("args", {})})
        has_tools = any(b["type"] == "tool_use" for b in content)
        responses.append({
            "id": f"msg_script_{turn_no:03d}", "type": "message", "role": "assistant", "model": model,
            "content": content or [{"type": "text", "text": ""}],
            "stop_reason": "tool_use" if has_tools else "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 3000, "output_tokens": 400},
        })
    return responses
