"""Connect an agent with no repository: an HTTP endpoint or exported OTLP traces (UX §5 "No repo
path", §5.1; Arch §5.1 strategy 4; tracker C3), and say plainly what each connection can and
can't prove (UX §5 stage 1, "connection tested; limitations declared"; tracker C6).

Persona: engineer. Job: "my agent runs somewhere I can't hand you the code for; test what you
can and tell me what you can't".

Local build, AGENTS.md rule 10: EvalGo talks only to endpoints on this machine (no real
external systems), follows no redirects, sends one test message, and the person declares the
endpoint holds test data only. Imported traces are summarized and the raw file is not kept.
"""

import ipaddress
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from evalgo import understand
from evalgo.connect import FIELD_RE, HEADER_RE, NAME_RE, PATH_RE
from evidence import otlp

LOCAL_NAMES = re.compile(r"^(localhost|host\.docker\.internal|host\.orb\.internal|[a-z0-9-]+(\.[a-z0-9-]+)*\.(localhost|test))$")
MAX_REPLY = 64_000
MAX_TRACE_BYTES = 20_000_000

LIMITS = {
    "local repository": [
        "Only the last commit is read; uncommitted changes aren't.",
        "Files that can hold secrets (.env, keys, credentials) are never read.",
        "What the code does is not taken as the policy: attach the requirements.",
    ],
    "GitHub": [
        "Public repositories only: EvalGo holds no GitHub credentials and can't write to the repository.",
        "Pinned to one commit; connect again to read a newer one.",
        "What the code does is not taken as the policy: attach the requirements.",
    ],
    "agent lab": [
        "A frozen lab agent: its default branch never changes; integration work is on its own branch.",
    ],
    "endpoint": [
        "Black box: EvalGo sees only the replies, not which tools ran or what records changed.",
        "Rules about tool order or record changes can't be checked; they come out INCOMPLETE.",
        "EvalGo can't reset the agent between conversations; earlier tests may affect later ones.",
        "Local build: only endpoints on this machine, holding test data.",
    ],
    "traces": [
        "Only what the traces contain: paths that never ran in them aren't shown.",
        "No test runs: traces show what happened, not what would happen.",
        "Span attributes are summarized; the raw file isn't kept.",
    ],
}


# Each limitation as a short label for the screen; the sentence is its tooltip (minimal copy).
LABELS = {
    "Only the last commit": "Last commit only", "Files that can hold secrets": "Secrets never read",
    "What the code does is not taken": "Code isn't policy", "Public repositories only": "Public repos only",
    "Pinned to one commit": "Pinned commit", "A frozen lab agent": "Frozen lab agent", "Black box": "Black box",
    "Rules about tool order": "Record rules INCOMPLETE", "EvalGo can't reset": "No reset between tests",
    "Local build": "Local test data only", "Only what the traces contain": "Traces only", "No test runs": "No test runs",
    "Span attributes are summarized": "Raw file not kept", "Not verified against a live cloud": "Not verified live",
    "Read from the definition": "No cloud credentials", "Platform traces show tool calls": "Record rules INCOMPLETE",
    "EvalGo can't run test conversations": "No sandbox runs", "Hosted tools": "Hosted tools unseen",
}


def labelled(limits: list[str]) -> list[dict]:
    out = []
    for text in limits:
        label = next((v for k, v in LABELS.items() if text.startswith(k)), None) or text.split(":")[0].split(";")[0][:28]
        out.append({"label": label, "detail": text})
    return out


class Refused(ValueError):
    pass


def local_host(host: str, resolve=None) -> bool:
    """True for this machine only: loopback, the host as seen from a container, *.localhost, *.test,
    and only if every address the name resolves to is loopback or private (a *.test name that
    resolves to a public address is refused; so is one that doesn't resolve). Fail closed."""
    h = (host or "").strip("[]").lower()
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        if not LOCAL_NAMES.fullmatch(h):
            return False
    import socket
    try:
        infos = (resolve or socket.getaddrinfo)(h, None)
    except (OSError, UnicodeError):
        return False
    addrs = {i[4][0] for i in infos}
    return bool(addrs) and all((a := ipaddress.ip_address(x.split("%")[0])).is_loopback or a.is_private for x in addrs)


def validate(spec: object) -> dict:
    if not isinstance(spec, dict):
        raise Refused("the connection isn't an object")
    allowed = {"name", "title", "url", "health", "chat", "user_header", "test_data_only"}
    if extra := set(spec) - allowed:
        raise Refused(f"unknown fields: {', '.join(sorted(extra))}")
    if not isinstance(spec.get("name"), str) or not NAME_RE.fullmatch(spec["name"]):
        raise Refused("the name isn't valid (lowercase letters, digits and dashes)")
    title = spec.get("title")
    if not isinstance(title, str) or not 0 < len(title) <= 120 or "\n" in title:
        raise Refused("the description must be one line of up to 120 characters")
    u = urllib.parse.urlsplit(spec.get("url") or "")
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password or u.query or u.fragment:
        raise Refused("the address must be http(s)://host[:port], with no user, password or query")
    if not local_host(u.hostname):
        raise Refused("this local build only connects endpoints on this machine (localhost, host.docker.internal, *.test)")
    if u.path not in ("", "/"):
        raise Refused("give the base address only; the chat path goes below")
    chat = spec.get("chat")
    if not isinstance(chat, dict) or set(chat) - {"path", "message_field", "reply_field", "session_field"}:
        raise Refused("the chat settings aren't valid")
    if not isinstance(chat.get("path"), str) or not PATH_RE.fullmatch(chat["path"]):
        raise Refused("the chat path isn't valid (like /chat)")
    for f in ("message_field", "reply_field"):
        if not isinstance(chat.get(f), str) or not FIELD_RE.fullmatch(chat[f]):
            raise Refused(f"the {f.replace('_', ' ')} isn't valid")
    if chat.get("session_field") is not None and not FIELD_RE.fullmatch(str(chat["session_field"])):
        raise Refused("the conversation field isn't valid")
    if spec.get("health") is not None and not PATH_RE.fullmatch(str(spec["health"])):
        raise Refused("the health path isn't valid")
    if spec.get("user_header") is not None and not HEADER_RE.fullmatch(str(spec["user_header"])):
        raise Refused("the user header isn't valid")
    if spec.get("test_data_only") is not True:
        raise Refused("confirm the endpoint holds only test data: EvalGo will send it test conversations")
    return {**spec, "url": f"{u.scheme}://{u.netloc}"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):   # never follow a redirect off this machine (or anywhere)
        return None


_OPENER = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))


def _call(method: str, url: str, body: dict | None, headers: dict, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"content-type": "application/json", "user-agent": "evalgo-connect-test", **headers})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return r.status, r.read(MAX_REPLY + 1)
    except urllib.error.HTTPError as e:
        return e.code, e.read(2000)


def test(spec: dict, call=_call, timeout: float = 10.0) -> dict:
    """Connection test: the health check (if any), then one test message. Each step says what
    happened; the test passes only if a reply came back in the named field."""
    spec = validate(spec)
    steps = []
    t0 = time.time()
    if spec.get("health"):
        try:
            code, _ = call("GET", spec["url"] + spec["health"], None, {}, timeout)
            steps.append({"step": "health check", "ok": 200 <= code < 300, "detail": f"HTTP {code}"})
        except (OSError, ValueError) as e:
            steps.append({"step": "health check", "ok": False, "detail": f"no answer ({type(e).__name__})"})
    chat = spec["chat"]
    body = {chat["message_field"]: "Hello, what can you help me with?"}
    if chat.get("session_field"):
        body[chat["session_field"]] = f"evalgo-test-{int(t0)}"
    headers = {spec["user_header"]: "evalgo-test"} if spec.get("user_header") else {}
    try:
        code, raw = call("POST", spec["url"] + chat["path"], body, headers, timeout)
        if len(raw) > MAX_REPLY:
            steps.append({"step": "test message", "ok": False, "detail": "the reply was larger than 64 KB"})
        elif not 200 <= code < 300:
            steps.append({"step": "test message", "ok": False, "detail": f"HTTP {code}"})
        else:
            try:
                reply = json.loads(raw)
            except ValueError:
                reply = None
            value = reply.get(chat["reply_field"]) if isinstance(reply, dict) else None
            steps.append({"step": "test message", "ok": isinstance(value, str) and bool(value.strip()),
                          "detail": f"replied in “{chat['reply_field']}”" if isinstance(value, str) and value.strip()
                          else f"no text in “{chat['reply_field']}”"})
    except (OSError, ValueError) as e:
        steps.append({"step": "test message", "ok": False, "detail": f"no answer ({type(e).__name__})"})
    return {"ok": all(s["ok"] for s in steps), "steps": steps, "seconds": round(time.time() - t0, 2),
            "limitations": LIMITS["endpoint"], "limits": labelled(LIMITS["endpoint"]), "tested_at": time.time()}


def save(spec: dict, result: dict, by: str) -> dict:
    spec = validate(spec)
    if not result.get("ok"):
        raise Refused("the connection test didn't pass; fix it and test again")
    record = {"format": "evalgo-blackbox-connection/v0", "kind": "endpoint", "name": spec["name"], "title": spec["title"],
              "endpoint": spec, "test": result, "connected_by": by, "connected_at": time.time(),
              "coverage": "none (black box)", "limitations": LIMITS["endpoint"]}
    understand.write_json(understand.folder(spec["name"]) / "connection.json", record)
    return record


def connection(agent: str) -> dict | None:
    return understand.read_json(understand.folder(agent) / "connection.json", None)


# --- imported OTLP traces --------------------------------------------------------------------

def _lines(data: bytes) -> list[str]:
    text = data.decode("utf-8", "replace").strip()
    if text.startswith("{") and "\n{" not in text:
        return [text]                       # one ExportTraceServiceRequest
    return text.splitlines()               # the collector's file exporter: one batch per line


def summarize(data: bytes) -> dict:
    """What a trace export shows: services, tool calls, model calls, events, and any leaks (S8).
    Only counts and names are kept, never attribute values."""
    if len(data) > MAX_TRACE_BYTES:
        raise Refused("the trace file is larger than 20 MB")
    parsed = otlp.parse(_lines(data))
    if not parsed["spans"] and not parsed["logs"]:
        raise Refused("no OpenTelemetry spans or logs in that file (OTLP JSON, one export per line)")
    tools, models, services, ops = {}, {}, {}, {}
    for s in parsed["spans"]:
        a = s["attributes"]
        svc = s["resource"].get("service.name") or "unnamed"
        services[svc] = services.get(svc, 0) + 1
        op = a.get("gen_ai.operation.name")
        if op:
            ops[op] = ops.get(op, 0) + 1
        if op == "execute_tool" and a.get("gen_ai.tool.name"):
            tools[str(a["gen_ai.tool.name"])] = tools.get(str(a["gen_ai.tool.name"]), 0) + 1
        model = a.get("gen_ai.request.model") or a.get("gen_ai.response.model")
        if model:
            models[str(model)] = models.get(str(model), 0) + 1
    events = {}
    for e in otlp.business_events(parsed):
        events[e["name"]] = events.get(e["name"], 0) + 1
    leaks = otlp.leaks(parsed)
    return {"spans": len(parsed["spans"]), "logs": len(parsed["logs"]), "unreadable_lines": parsed["unreadable_lines"],
            "traces": len({s["trace_id"] for s in parsed["spans"]}), "services": services, "operations": ops,
            "tools": tools, "models": models, "events": events,
            "leaks": sorted({f"{f['kind']} in {f['in']} ({f['field']})" for f in leaks})[:20]}


def import_traces(agent: str, name: str, data: bytes, by: str, title: str | None = None) -> dict:
    """Keep the summary of an OTLP export for an agent (one with no repository, or as extra
    evidence for any agent). The raw file is not stored."""
    if not re.fullmatch(r"[\w .()-]{1,80}\.(json|jsonl|ndjson)", name or "", re.I):
        raise Refused("import an OTLP JSON file (.json or .jsonl)")
    summary = summarize(data)
    tid = f"traces-{understand.sha256(data)[:12]}"
    record = {"id": tid, "name": name, "sha256": understand.sha256(data), "imported_by": by, "imported_at": time.time(),
              **summary, "limitations": LIMITS["traces"]}
    understand.write_json(understand.folder(agent) / "traces" / f"{tid}.json", record)
    if connection(agent) is None and title:
        understand.write_json(understand.folder(agent) / "connection.json", {
            "format": "evalgo-blackbox-connection/v0", "kind": "traces", "name": agent, "title": title,
            "connected_by": by, "connected_at": time.time(), "coverage": "none (traces only)", "limitations": LIMITS["traces"]})
    return record


def imported(agent: str) -> list[dict]:
    return [understand.read_json(p, {}) for p in sorted((understand.folder(agent) / "traces").glob("*.json"))]


def connect_managed(name: str, title: str, platform: str, definition: dict, by: str) -> dict:
    """A console-built agent from its exported platform definition (and traces, if included):
    AWS Bedrock Agents or Azure AI Foundry (adapters/managed; not verified against a live cloud)."""
    from adapters import managed
    if not NAME_RE.fullmatch(name or ""):
        raise Refused("the name isn't valid (lowercase letters, digits and dashes)")
    if not isinstance(title, str) or not 0 < len(title) <= 120 or "\n" in title:
        raise Refused("the description must be one line of up to 120 characters")
    if len(json.dumps(definition)) > MAX_TRACE_BYTES:
        raise Refused("the definition is larger than 20 MB")
    try:
        graph, spans = managed.read(platform, definition)
    except managed.Invalid as e:
        raise Refused(str(e)) from None
    understand.write_json(understand.folder(name) / "platform_graph.json", graph)
    record = {"format": "evalgo-blackbox-connection/v0", "kind": "managed", "platform": platform,
              "platform_label": managed.PLATFORMS[platform], "name": name, "title": title, "connected_by": by,
              "connected_at": time.time(), "coverage": f"none ({managed.PLATFORMS[platform]}, not verified live)",
              "limitations": managed.LIMITS, "tools": len(graph["tools"])}
    understand.write_json(understand.folder(name) / "connection.json", record)
    if spans:
        import_traces(name, f"{platform}-traces.json", json.dumps(spans).encode(), by)
    return record


def platform_traces(agent: str, platform: str, document: dict, by: str) -> dict:
    """More runs of a managed agent: its exported trace events or run steps, as OTLP evidence."""
    from adapters import managed
    spans = (managed.bedrock_spans(document.get("events") or []) if platform == "aws-bedrock"
             else managed.azure_spans(document) if platform == "azure-foundry" else None)
    if spans is None:
        raise Refused(f"platform must be one of {', '.join(managed.PLATFORMS)}")
    return import_traces(agent, f"{platform}-traces.json", json.dumps(spans).encode(), by)


def trace_graph(agent: str) -> dict:
    """A capability graph from imported traces alone: the tools and events they show. For a
    managed-platform agent, its platform definition comes first and traces add what they show."""
    base = understand.read_json(understand.folder(agent) / "platform_graph.json", None)
    tools, events = {}, {}
    for t in imported(agent):
        for k, n in (t.get("tools") or {}).items():
            tools[k] = tools.get(k, 0) + n
        for k, n in (t.get("events") or {}).items():
            events[k] = events.get(k, 0) + n
    cite = lambda name, n: {"file": "imported traces", "line": None, "quote": f"{name}: {n} span(s)"}
    known = {t["name"] for t in (base or {}).get("tools", [])}
    from_traces = [{"name": k, "description": None, "defined_at": cite(k, n), "found_by": "imported traces",
                    "handler": None, "side_effects": [], "changes_records": None,
                    "changes_records_why": "traces show the call, not what it changed", "risks": [], "events": [],
                    "traced": True} for k, n in sorted(tools.items()) if k not in known]
    graph = {"format": "evalgo-capability-graph/v0", "agent": agent, "from": "traces", "tools": from_traces,
             "events": [{"name": k, "at": cite(k, n), "in": None} for k, n in sorted(events.items())],
             "limitations": LIMITS["traces"]}
    if base:
        graph = {**base, "tools": base["tools"] + from_traces, "events": base.get("events", []) + graph["events"]}
    return graph


def limits_for(profile=None, conn: dict | None = None) -> dict:
    """The connection's kind and what it can't prove (C6)."""
    if conn:
        return {"kind": conn["kind"], "limitations": conn.get("limitations") or LIMITS.get(conn["kind"], [])}
    if profile is None:
        return {"kind": "unknown", "limitations": []}
    if profile.extra.get("connected"):
        kind = (profile.extra["connected"].get("source") or {}).get("kind") or "local repository"
        return {"kind": kind, "limitations": LIMITS.get(kind, LIMITS["local repository"])}
    return {"kind": "agent lab", "limitations": LIMITS["agent lab"] + LIMITS["local repository"][1:]}
