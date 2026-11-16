"""Per-field access (UX §4: "a PM may see a business explanation but not an employee's
private prompt or credentials"; OWASP ASVS 5.0 8.1.2, 8.2.3). Trust-critical: fails closed.

One table, FIELDS, says which parts of which responses need which right. A person
without it still gets the business story (the conversation, the decision, why),
with the raw parts replaced and listed under "restricted", so the screen can say
what's hidden instead of pretending it isn't there (UX §15.2).

Applied as ASGI middleware after the route has answered, so no route has to
remember it. If a protected response can't be read, it isn't sent.
"""

import json
import re

HIDDEN = "[hidden for your role]"

# route template -> [(path into the JSON, action needed)]. "*" walks every list item.
FIELDS: dict[str, list[tuple[str, str]]] = {
    "/api/releases/{release_id}/trials/{trial_id}": [
        ("evidence", "trace.raw"),
        ("changes.*.changed.*.before", "trace.raw"),
        ("changes.*.changed.*.after", "trace.raw"),
        ("trace.model_calls.*.text", "trace.raw"),
        ("trace.events.*.attributes", "trace.raw"),
    ],
    "/api/live/{agent}/{session}/{conversation}": [
        ("trace.model_calls.*.text", "trace.raw"),
        ("trace.events.*.attributes", "trace.raw"),
    ],
}
_RX = {t: re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", t) + "$") for t in FIELDS}


def _hide(obj, parts: list[str]) -> int:
    """Replace the value at parts; returns how many were hidden."""
    if not parts:
        return 0
    head, rest = parts[0], parts[1:]
    if head == "*":
        return sum(_hide(x, rest) for x in obj) if isinstance(obj, list) else 0
    if not isinstance(obj, dict) or head not in obj:
        return 0
    if not rest:
        if obj[head] in (None, {}, [], ""):
            return 0
        obj[head] = {} if isinstance(obj[head], dict) else HIDDEN
        return 1
    return _hide(obj[head], rest)


def restrict(template: str, body: dict, can) -> dict:
    """The body with every field the viewer may not see replaced; `can(action) -> bool`."""
    hidden = []
    for path, action in FIELDS.get(template, []):
        if not can(action) and _hide(body, path.split(".")):
            hidden.append(path)
    if hidden:
        body["restricted"] = hidden
    return body


def protected(path: str) -> str | None:
    return next((t for t, rx in _RX.items() if rx.match(path)), None)


class FieldAccess:
    """ASGI middleware: buffers only protected GET responses and filters them for the viewer."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        template = protected(scope.get("path", "")) if scope["type"] == "http" and scope["method"] == "GET" else None
        if not template:
            return await self.app(scope, receive, send)
        start, chunks = {}, []

        async def hold(message):
            if message["type"] == "http.response.start":
                start.update(message)
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
        await self.app(scope, receive, hold)
        body = b"".join(chunks)
        if start.get("status") == 200:
            from evalgo import auth
            p = (scope.get("state") or {}).get("principal")
            agent = (scope.get("state") or {}).get("agent") or (scope.get("path_params") or {}).get("agent")
            try:
                data = restrict(template, json.loads(body), lambda a: auth.allowed(p, a, agent))
                body = json.dumps(data).encode()
            except Exception:  # noqa: BLE001 - can't check it, so it isn't sent
                start["status"], body = 500, b'{"detail":"EvalGo could not check who may see this, so it isn\'t shown."}'
        headers = [(k, v) for k, v in start.get("headers", []) if k.lower() != b"content-length"]
        headers.append((b"content-length", str(len(body)).encode()))
        await send({**start, "headers": headers})
        await send({"type": "http.response.body", "body": body})
