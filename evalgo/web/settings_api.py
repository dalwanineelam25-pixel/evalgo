"""Settings: notifications and webhooks, privacy and data lifecycle, connections,
configuration as code, plugins, the playbook registry and compliance templates
(W6; UX §13; Arch §13.1, §14.2, §14.3, §16 R3).

Personas: head of engineering (connections, notifications, plugins, config),
CISO (privacy, retention, deletion, compliance evidence), engineer (connections
that concern their agent). Secondary screens: each section is shown only to the
people whose rights it needs (UX §13: "visible only when relevant").
"""

import html
import json
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from evalgo import activity, auth, compliance, db, jobs, notify, orgconfig, plugins, privacy

router = APIRouter(prefix="/api")

auth.ROUTE_ACTIONS.update({
    ("POST", "/api/notify/sink/{channel}"): auth.PUBLIC,      # signed per Standard Webhooks; checked on receipt
    ("PUT", "/api/me/notifications"): auth.SIGNED,
})


def _run(fn, *args, **kw):
    try:
        with db.connect() as conn:
            return fn(conn, *args, **kw)
    except notify.Refused as e:
        raise HTTPException(422, str(e)) from e
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except PermissionError as e:
        raise HTTPException(409, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


# --- notifications and webhooks (UX §9.4, §12, §13.4; Arch §13.1) ---------------------------

class ChannelIn(BaseModel):
    kind: Literal["file", "email", "slack", "webhook"]
    name: str = Field(max_length=41)
    target: str = Field(max_length=300)
    events: list[str] = Field(default_factory=list, max_length=40)
    min_severity: Literal["info", "low", "medium", "high", "critical"] = "info"


@router.get("/settings/notifications")
def notifications(_: auth.Principal = Depends(auth.require("settings.manage"))) -> dict:
    with db.connect() as conn:
        return {"channels": notify.channels(conn), "deliveries": notify.deliveries(conn, 30), "counts": notify.counts(conn),
                "received": notify.sink(conn, 10), "events": notify.EVENT_TYPES, "severities": list(notify.SEVERITIES),
                "sink_url": f"{notify.PUBLIC_URL}/api/notify/sink/<name>"}


@router.post("/settings/notifications")
def add_channel(body: ChannelIn, p: auth.Principal = Depends(auth.require("settings.manage"))) -> dict:
    """The response holds the signing secret once (webhook and Slack-shaped destinations)."""
    return _run(notify.add_channel, body.kind, body.name, body.target, p.name, body.events, body.min_severity)


@router.delete("/settings/notifications/{channel_id}")
def remove_channel(channel_id: int, _: auth.Principal = Depends(auth.require("settings.manage"))) -> dict:
    with db.connect() as conn:
        if not notify.remove_channel(conn, channel_id):
            raise HTTPException(404, "No such destination.")
        return {"removed": channel_id}


@router.post("/settings/notifications/{channel_id}/test")
def test_channel(channel_id: int, p: auth.Principal = Depends(auth.require("settings.manage"))) -> dict:
    """Send one test event to this destination now and report what happened."""
    try:
        return _run(notify.test_channel, channel_id, p.name)
    except HTTPException:
        raise


@router.post("/notify/sink/{channel}")
async def sink(channel: str, request: Request) -> dict:
    """The local stand-in for a Slack or webhook receiver: keeps what arrives and checks its signature."""
    body = await request.body()
    if len(body) > 256_000:
        raise HTTPException(413, "Too large.")
    with db.connect() as conn:
        return notify.receive(conn, channel, {k.lower(): v for k, v in request.headers.items()}, body)


class PrefIn(BaseModel):
    kind: Literal["email", "slack", "none"]
    target: str = Field("", max_length=300)


@router.get("/me/notifications")
def my_pref(request: Request) -> dict:
    with db.connect() as conn:
        kind, target = notify.pref(conn, request.state.principal.name)
        return {"kind": kind, "target": target}


@router.put("/me/notifications")
def set_my_pref(body: PrefIn, request: Request) -> dict:
    _run(notify.set_pref, request.state.principal.name, body.kind, body.target)
    return my_pref(request)


# --- privacy and the data lifecycle (UX §13.3; Arch §14.2) -------------------------------------

class PrivacyIn(BaseModel):
    redact: list[str] = Field(max_length=10)
    retention: dict[str, int | None]


@router.get("/settings/privacy")
def privacy_view(_: auth.Principal = Depends(auth.require("privacy.manage"))) -> dict:
    with db.connect() as conn:
        s = privacy.settings(conn)
        return {**s, "detectors": {k: v[0] for k, v in privacy.DETECTORS.items()}, "always_on": list(privacy.ALWAYS_ON),
                "classes": privacy.RETENTION_CLASSES, "would_remove": privacy.plan(conn),
                "kept_always": ["The activity log", "Signed decisions and each agent's latest real-model evidence"],
                "leaves_this_machine": "Conversation text, to the model provider, during real-model runs only.",
                "product_telemetry": "Off. EvalGo sends none."}


@router.put("/settings/privacy")
def save_privacy(body: PrivacyIn, p: auth.Principal = Depends(auth.require("privacy.manage"))) -> dict:
    _run(privacy.save_settings, body.redact, body.retention, p.name)
    return privacy_view(p)


class DeleteIn(BaseModel):
    agent: str | None = Field(None, max_length=80)
    classes: list[str] = Field(min_length=1, max_length=10)   # keys of privacy.RETENTION_CLASSES (others can add theirs)
    reason: str = Field(min_length=3, max_length=300)
    confirm: str = Field(max_length=80)      # the agent's name, or "retention", typed by the person


def _known(classes: list[str]) -> None:
    unknown = set(classes) - set(privacy.RETENTION_CLASSES)
    if unknown:
        raise HTTPException(422, f"Unknown data: {', '.join(sorted(unknown))}")


@router.post("/settings/privacy/preview")
def preview(body: DeleteIn, _: auth.Principal = Depends(auth.require("data.delete"))) -> dict:
    _known(body.classes)
    with db.connect() as conn:
        return privacy.plan(conn, body.classes, body.agent)


@router.post("/settings/privacy/delete")
def delete(body: DeleteIn, p: auth.Principal = Depends(auth.require("data.delete"))) -> dict:
    """Run retention now (agent unset, confirm "retention"), or delete one agent's data (confirm its name)."""
    _known(body.classes)
    expected = body.agent or "retention"
    if body.confirm != expected:
        raise HTTPException(422, f"Type {expected} to confirm.")
    with db.connect() as conn:
        if body.agent and not conn.execute("SELECT 1 FROM agents WHERE name = %s", (body.agent,)).fetchone():
            raise HTTPException(404, "No such agent.")
        if body.agent and not auth.allowed(p, "data.delete", body.agent):
            raise auth.Denied("You can't delete this agent's data.")
        return {"removed": privacy.apply(conn, p.name, body.reason, body.classes, body.agent)}


# --- connections, shown only where something is connected (UX §13.1) ----------------------------

@router.get("/settings/connections")
def connections(request: Request) -> dict:
    from evalgo.agents import refresh
    p = request.state.principal
    out: dict[str, list] = {}
    with db.connect() as conn:
        for name, a in sorted(refresh().items()):
            if not auth.can_see_agent(p, name):
                continue
            src = (a.extra.get("connected") or {}).get("source") or {}
            commit = (a.extra.get("connected") or {}).get("commit")
            out.setdefault("sources", []).append({
                "agent": name, "what": (f"{src['kind']} at {str(commit)[:8]}" if src.get("kind") else "lab fixture"),
                "status": "Connected",
                "scope": "Committed files only, read-only; secret folders masked", "leaves": "Nothing"})
        ledger = jobs.ledger_snapshot()
        if ledger:
            out["model"] = [{"what": ledger.get("model"), "status": "Connected", "scope": "Through the harness gateway, "
                             "which holds the only key", "leaves": "Conversation text during real-model runs",
                             "budget": f"${ledger.get('left_usd', 0):.2f} left of ${ledger.get('cap_usd', 0):.2f}"}]
        if conn.execute("SELECT to_regclass('ci_connections') IS NOT NULL").fetchone()[0]:
            from evalgo.web import views as v
            for agent, provider, repo in conn.execute("SELECT agent, provider, repo FROM ci_connections ORDER BY agent").fetchall():
                if auth.can_see_agent(p, agent):
                    g = v.ci_gate(conn, agent)
                    out.setdefault("ci", []).append({"agent": agent, "what": f"{provider}: {repo}", "status": g["status"],
                                                     "scope": "Posts EvalGo's own check; no write access to code",
                                                     "leaves": "The decision, to the CI provider"})
        if conn.execute("SELECT to_regclass('prod_keys') IS NOT NULL").fetchone()[0]:
            for agent, env, n, last in conn.execute(
                    "SELECT agent, environment, count(*), max(last_used_at) FROM prod_keys WHERE revoked_at IS NULL "
                    "GROUP BY agent, environment ORDER BY agent").fetchall():
                if auth.can_see_agent(p, agent):
                    delayed = not last or time.time() - last > 86400
                    out.setdefault("traces", []).append({
                        "agent": agent, "what": f"OTLP intake ({env})", "keys": n, "last_seen": last,
                        "status": "Telemetry delayed" if delayed else "Connected", "scope": "Receives traces; redacted on arrival",
                        "leaves": "Nothing"})
        if auth.allowed(p, "settings.manage"):
            out["alerts"] = [{"id": c["id"], "what": f"{c['kind']}: {c['name']}", "target": c["target"],
                              "status": "Connected" if c["enabled"] else "Disconnected", "signed": c["signed"],
                              "leaves": "Nothing: this machine only"} for c in notify.channels(conn)]
    return out


# --- configuration as code (Arch §13.3; UX §13.4) -----------------------------------------------

class ConfigIn(BaseModel):
    yaml: str = Field(max_length=200_000)


@router.get("/settings/config", response_class=PlainTextResponse)
def export_config(_: auth.Principal = Depends(auth.require("settings.manage"))) -> str:
    with db.connect() as conn:
        return orgconfig.export(conn)


@router.post("/settings/config/plan")
def plan_config(body: ConfigIn, _: auth.Principal = Depends(auth.require("settings.manage"))) -> dict:
    return {"changes": _run(orgconfig.plan, body.yaml)}


@router.post("/settings/config/apply")
def apply_config(body: ConfigIn, p: auth.Principal = Depends(auth.require("settings.manage"))) -> dict:
    return _run(orgconfig.apply, body.yaml, p)


@router.get("/settings/config/versions")
def config_versions(_: auth.Principal = Depends(auth.require("settings.manage"))) -> list[dict]:
    with db.connect() as conn:
        return orgconfig.versions(conn)


# --- plugins and the playbook registry (UX §13.4; Arch §13.6, §16 R3) ---------------------------

@router.get("/settings/plugins")
def plugin_list(_: auth.Principal = Depends(auth.require("settings.manage"))) -> dict:
    with db.connect() as conn:
        return {"plugins": plugins.catalog(conn), "kinds": plugins.KINDS, "checks_version": plugins.CHECKS_VERSION,
                "group": plugins.GROUP}


@router.post("/settings/plugins/{plugin_id}/checks")
def plugin_checks(plugin_id: str, p: auth.Principal = Depends(auth.require("settings.manage"))) -> dict:
    return _run(plugins.run_checks, plugin_id, p.name)


class ApproveIn(BaseModel):
    version: str = Field(max_length=40)
    digest: str = Field(max_length=80)


@router.post("/settings/plugins/{plugin_id}/approve")
def plugin_approve(plugin_id: str, body: ApproveIn, p: auth.Principal = Depends(auth.require("settings.manage"))) -> dict:
    _run(plugins.approve, plugin_id, body.version, body.digest, p.name)
    return plugin_list(p)


@router.get("/registry/playbooks")
def registry() -> list[dict]:
    return plugins.registry()


class PublishIn(BaseModel):
    kind: str = Field(max_length=30)
    id: str = Field(max_length=61)
    version: str = Field(max_length=21)


@router.post("/registry/playbooks")
def publish(body: PublishIn, p: auth.Principal = Depends(auth.require("standard.publish"))) -> dict:
    try:
        return plugins.publish_playbook(body.kind, body.id, body.version, p.name)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except (PermissionError, ValueError) as e:
        raise HTTPException(409, str(e)) from e


@router.post("/registry/playbooks/{playbook_id}/{version}/install")
def install(playbook_id: str, version: str, p: auth.Principal = Depends(auth.require("check.draft"))) -> dict:
    try:
        return plugins.install_playbook(playbook_id, version, p.name)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except (PermissionError, ValueError) as e:
        raise HTTPException(409, str(e)) from e


# --- compliance evidence templates (E5; never "certified") ---------------------------------------

@router.get("/compliance/templates")
def compliance_templates() -> dict:
    return {"templates": compliance.templates(), "notice": compliance.NOT_A_CERTIFICATION}


@router.get("/compliance/templates/{template_id}/agents/{name}")
def compliance_report(template_id: str, name: str,
                      _: auth.Principal = Depends(auth.require("evidence.export"))) -> dict:
    return _run(compliance.report, template_id, name)


@router.get("/compliance/templates/{template_id}/agents/{name}/export")
def compliance_export(template_id: str, name: str, format: str = Query("html", pattern="^(html|json)$"),
                      p: auth.Principal = Depends(auth.require("evidence.export"))) -> Response:
    r = _run(compliance.report, template_id, name)
    with db.connect() as conn:
        activity.record(conn, p.name, "evidence.exported", agent=name, object_kind="compliance_template",
                        object_id=template_id, detail={"format": format})
    fname = f"evalgo-{template_id}-{name}-evidence"
    if format == "json":
        return Response(json.dumps(r, indent=1), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{fname}.json"'})
    e = html.escape
    rows = "".join(
        f"<tr><td>{e(i['ref'])}</td><td>{e(i['heading'])}</td><td class='{i['status']}'>{e(i['status'])}</td><td><ul>"
        + "".join(f"<li><b>{e(x['status'])}</b> · {e(x['label'])}: {e(str(x['found']))}</li>" for x in i["evidence"])
        + "</ul></td></tr>" for i in r["items"])
    page = (f"<!doctype html><meta charset=utf-8><title>{e(r['title'])}: {e(name)}</title>"
            "<style>body{font:14px system-ui;margin:2rem;max-width:60rem}td,th{border:1px solid #ccc;padding:.4rem;"
            "vertical-align:top}table{border-collapse:collapse}.missing{color:#b00}.partial{color:#a60}"
            ".present{color:#070}.notice{border:2px solid #a60;padding:.6rem}</style>"
            f"<h1>{e(r['title'])}</h1><p>Agent: <b>{e(name)}</b> · generated "
            f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(r['generated_at']))}</p>"
            f"<p class=notice>{e(r['notice'])}</p><p>Source: {e(r['source'])}</p>"
            f"<table><tr><th>Ref</th><th>Heading</th><th>Evidence</th><th>What EvalGo holds</th></tr>{rows}</table>")
    return HTMLResponse(page)


# --- what's in the store, for the activity log screen's filters -------------------------------

@router.get("/settings/overview")
def overview(request: Request) -> dict:
    """Which settings sections this person can open (the screen shows only these)."""
    p = request.state.principal
    sections = {"people": "access.manage", "activity": "audit.read", "notifications": "settings.manage",
                "privacy": "privacy.manage", "operations": "ops.view", "cost": "cost.view",
                "connections": "agent.read", "config": "settings.manage", "plugins": "settings.manage",
                "compliance": "evidence.export", "you": "agent.read"}
    return {"sections": [s for s, a in sections.items() if auth.allowed(p, a)], "mode": auth.MODE}
