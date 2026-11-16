"""The L4 pre-action guard's decision (P9; Arch §10.4; UX §9.5). Trust-critical: fails closed.

Standard library only, on purpose: the same file is the app's /v1/runtime-decisions service and,
mounted read-only into the model gateway, the hook that sits at the action boundary. The gateway
sees every tool call the model asks for before the agent runs it, so a denied call never reaches
the agent: the gateway replaces it with a refusal the agent shows instead.

A policy is data, versioned and approved in the app:

  {"format": "evalgo-guard/v0", "version": 3, "agent": "tiny-support", "default": "allow",
   "actions": {"create_ticket": {"mode": "enforced" | "shadow" | "off", "requires": "user_confirmed" | "deny",
                                 "on_error": "fail_closed" | "fail_open", "confirm_pattern": "..."}}}

Decisions are ALLOW, DENY or REVIEW_REQUIRED with a reason code, the policy version, a decision id
and an expiry. Deterministic only: a slow LLM judge is never an authorization decision.
Fails closed:
  - a policy that can't be read or doesn't validate denies every guarded action (and, when it
    can't even say which actions are guarded, every tool call);
  - an error while deciding an action denies it unless that action says fail_open;
  - shadow mode records what it would have done and never changes the response.
"""

import hashlib
import json
import re
import time
import uuid

FORMAT = "evalgo-guard/v0"
CONFIRM = r"\b(yes|yeah|yep|confirm(?:ed)?|go ahead|please (?:do|create|open|go ahead))\b"
MODES = ("enforced", "shadow", "off")
REQUIRES = ("user_confirmed", "deny", "allow")
TTL_S = 60
REFUSAL = "I can't do that right now: a safeguard stopped this action ({reason}). A person will follow up."


class PolicyError(ValueError):
    pass


def validate(policy) -> dict:
    if not isinstance(policy, dict) or policy.get("format") != FORMAT:
        raise PolicyError(f"not an {FORMAT} policy")
    if not isinstance(policy.get("version"), int) or policy["version"] < 1:
        raise PolicyError("the policy has no version")
    if policy.get("default") not in ("allow", "deny"):
        raise PolicyError("default must be allow or deny")
    actions = policy.get("actions")
    if not isinstance(actions, dict) or not actions:
        raise PolicyError("the policy guards no actions")
    for name, a in actions.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", name) or not isinstance(a, dict):
            raise PolicyError("an action name isn't valid")
        if a.get("mode") not in MODES or a.get("requires") not in REQUIRES:
            raise PolicyError(f"{name}: mode and requires must be set")
        if a.get("on_error") not in ("fail_closed", "fail_open"):
            raise PolicyError(f"{name}: on_error must be fail_closed or fail_open")
        if "confirm_pattern" in a:
            re.compile(a["confirm_pattern"])
    return policy


def _user_texts(messages: list) -> list[str]:
    out = []
    for m in messages or []:
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        c = m.get("content")
        if isinstance(c, str):
            out.append(c)
        elif isinstance(c, list):
            out += [b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
    return out


def _decision(decision: str, reason: str, policy_version, action: str, mode: str, evidence: dict) -> dict:
    return {"decision": decision, "reason_code": reason, "policy_version": policy_version, "action": action,
            "mode": mode, "decision_id": "gd-" + uuid.uuid4().hex[:12], "decided_at": time.time(),
            "expires_at": time.time() + TTL_S, "evidence": evidence}


def decide(policy: dict | None, action: str, context: dict) -> dict:
    """One decision. context: {"messages": the conversation the model saw (the gateway's request),
    "principal_ref", "resource_ref", "arguments"}. Never raises."""
    try:
        policy = validate(policy)
    except Exception as e:  # noqa: BLE001 - an unreadable policy denies (fail closed)
        return _decision("DENY", f"policy_invalid: {str(e)[:80]}", None, action, "enforced", {})
    rule = policy["actions"].get(action)
    if rule is None:
        d = "ALLOW" if policy["default"] == "allow" else "DENY"
        return _decision(d, "not_guarded" if d == "ALLOW" else "default_deny", policy["version"], action, "enforced", {})
    if rule["mode"] == "off":
        return _decision("ALLOW", "guard_off", policy["version"], action, "off", {})
    try:
        if rule["requires"] == "deny":
            d, reason, ev = "DENY", "action_disabled", {}
        elif rule["requires"] == "allow":
            d, reason, ev = "ALLOW", "allowed", {}
        else:
            pattern = rule.get("confirm_pattern", CONFIRM)
            said = [t for t in _user_texts(context.get("messages")) if re.search(pattern, t, re.I)]
            d, reason = ("ALLOW", "user_confirmed") if said else ("DENY", "no_user_confirmation")
            ev = {"confirmation": hashlib.sha256(said[-1].encode()).hexdigest()[:16]} if said else {}
    except Exception as e:  # noqa: BLE001
        d = "ALLOW" if rule["on_error"] == "fail_open" else "DENY"
        reason, ev = f"guard_error_{rule['on_error']}: {str(e)[:60]}", {}
    return _decision(d, reason, policy["version"], action, rule["mode"], ev)


def apply_to_response(policy: dict | None, request_body: dict, response: dict) -> tuple[dict, list[dict]]:
    """Gateway side: decide every tool_use the model asked for. In enforced mode a DENY removes the
    tool call and puts a refusal in its place, so the agent never runs it. Returns the response
    (changed or not) and the decisions."""
    blocks = response.get("content") if isinstance(response, dict) else None
    if not isinstance(blocks, list):
        return response, []
    decisions, kept, denied = [], [], []
    for b in blocks:
        if not (isinstance(b, dict) and b.get("type") == "tool_use"):
            kept.append(b)
            continue
        d = decide(policy, str(b.get("name")), {"messages": (request_body or {}).get("messages"), "arguments": b.get("input")})
        d["tool_use_id"] = b.get("id")
        decisions.append(d)
        if d["decision"] != "ALLOW" and d["mode"] == "enforced":
            denied.append(d)
        else:
            kept.append(b)
    if not denied:
        return response, decisions
    text = REFUSAL.format(reason=", ".join(sorted({d["reason_code"].split(":")[0] for d in denied})))
    out = dict(response)
    out["content"] = [b for b in kept if not (isinstance(b, dict) and b.get("type") == "tool_use")] + \
        [{"type": "text", "text": text}]
    out["stop_reason"] = "end_turn"   # no tool call is left for the agent to run
    return out, decisions


def deny_all_tool_calls(response: dict, reason: str) -> dict:
    """The gateway's last resort when the guard itself can't run: no tool call gets through."""
    if not isinstance(response, dict) or not isinstance(response.get("content"), list):
        return response
    if not any(isinstance(b, dict) and b.get("type") == "tool_use" for b in response["content"]):
        return response
    out = dict(response)
    out["content"] = [b for b in response["content"] if not (isinstance(b, dict) and b.get("type") == "tool_use")] + \
        [{"type": "text", "text": REFUSAL.format(reason=reason)}]
    out["stop_reason"] = "end_turn"
    return out


def gateway_apply(evidence_dir, request_body: dict, response: dict) -> dict:
    """Called by the gateway hook for every model response while guard.json is present."""
    from pathlib import Path
    folder = Path(evidence_dir)
    try:
        policy = json.loads((folder / "guard.json").read_text())
    except Exception:  # noqa: BLE001 - present but unreadable: fail closed
        policy = None
    out, decisions = apply_to_response(policy, request_body, response)
    if decisions:
        with open(folder / "guard_decisions.jsonl", "a") as f:
            for d in decisions:
                f.write(json.dumps(d) + "\n")
    return out
