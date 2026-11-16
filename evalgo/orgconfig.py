"""Org configuration as code (Arch §13.1, §13.3; UX §13.4): teams, agent ownership, roles,
approvals that need a second person, notification destinations and privacy settings,
as one versioned YAML file a team can keep in its own repository.

Persona: head of engineering. Job: "review EvalGo's org settings as a diff, keep
them in version control, and apply a reviewed file", instead of clicking through
screens. EvalGo never writes to anyone's repository: it exports the file, shows the
diff of an uploaded one, and applies it only when a person says so.

Secrets and passwords are never in the file. Accounts are created in the app (or by
the identity provider); the file only binds existing accounts to roles.
"""

import hashlib
import time

import yaml

from evalgo import activity, auth, db, notify, org, privacy

FORMAT = "evalgo-org/v1alpha1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS org_config_versions (
  version SERIAL PRIMARY KEY, sha256 TEXT NOT NULL, body TEXT NOT NULL, applied_by TEXT NOT NULL,
  applied_at DOUBLE PRECISION NOT NULL);
"""
db.register(SCHEMA)


def current(conn) -> dict:
    db.ensure(conn)
    agents = {}
    for (name,) in conn.execute("SELECT name FROM agents ORDER BY name").fetchall():
        s = org.agent_settings(conn, name)
        agents[name] = {k: v for k, v in {"team": s["team"], "owner": s["owner"], "risk_tier": s["risk_tier_set"]}.items()
                        if v is not None}
    p = privacy.settings(conn)
    return {
        "format": FORMAT,
        "teams": {t["id"]: t["name"] for t in org.teams(conn) if t["id"] != org.DEFAULT_TEAM},
        "agents": agents,
        "roles": {u["name"]: sorted(f"{b['role']}@{b['scope']}" for b in u["roles"]) for u in auth.users(conn)},
        "independent_approval": sorted(auth.independent_actions(conn)),
        "notifications": [{"name": c["name"], "kind": c["kind"], "target": c["target"], "events": c["events"],
                           "min_severity": c["min_severity"]} for c in notify.channels(conn)],
        "privacy": {"redact": p["redact"], "retention_days": p["retention"]},
    }


def export(conn) -> str:
    return yaml.safe_dump(current(conn), sort_keys=False, allow_unicode=True)


def _parse(text: str) -> dict:
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ValueError(f"Not valid YAML: {e}") from e
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise ValueError(f"The file must start with format: {FORMAT}")
    unknown = set(doc) - {"format", "teams", "agents", "roles", "independent_approval", "notifications", "privacy"}
    if unknown:
        raise ValueError(f"Unknown sections: {', '.join(sorted(unknown))}")
    return doc


def plan(conn, text: str) -> list[dict]:
    """What applying this file would change, one line per change (a human-readable diff)."""
    new, cur = _parse(text), current(conn)
    changes = []

    def diff(section: str, a, b):
        if isinstance(a, dict) or isinstance(b, dict):
            a, b = a or {}, b or {}
            for k in sorted(set(a) | set(b)):
                if a.get(k) != b.get(k):
                    changes.append({"section": section, "key": str(k), "before": a.get(k), "after": b.get(k)})
        elif a != b:
            changes.append({"section": section, "key": "", "before": a, "after": b})
    for section in ("teams", "agents", "roles", "independent_approval", "privacy"):
        if section in new:
            diff(section, cur.get(section), new.get(section))
    if "notifications" in new:
        diff("notifications", {c["name"]: c for c in cur["notifications"]}, {c["name"]: c for c in new["notifications"] or []})
    return changes


def apply(conn, text: str, p: auth.Principal) -> dict:
    """Apply a reviewed file. Each changed section needs its own right; nothing is applied unless all are held."""
    new = _parse(text)
    changes = plan(conn, text)
    changed = {c["section"] for c in changes}
    new = {k: v for k, v in new.items() if k in changed}          # only what differs is applied
    needs = {"teams": "access.manage", "agents": "access.manage", "roles": "access.manage",
             "independent_approval": "policy.independence", "notifications": "settings.manage", "privacy": "privacy.manage"}
    missing = sorted({needs[s] for s in changed if not auth.allowed(p, needs[s])})
    if missing:
        raise auth.Denied(f"Applying this file needs: {', '.join(missing)}.")
    with conn.transaction():
        for tid, name in (new.get("teams") or {}).items():
            if not conn.execute("SELECT 1 FROM org_teams WHERE id = %s", (tid,)).fetchone():
                org.add_team(conn, tid, name, p.name)
            else:
                conn.execute("UPDATE org_teams SET name = %s WHERE id = %s", (name, tid))
        for agent, s in (new.get("agents") or {}).items():
            org.set_agent(conn, agent, p.name, team=s.get("team"), owner=s.get("owner"), risk_tier=s.get("risk_tier"))
        for name, bindings in (new.get("roles") or {}).items():
            if not conn.execute("SELECT 1 FROM auth_users WHERE name = %s", (name,)).fetchone():
                raise ValueError(f"No account called {name}: create accounts in the app first.")
            auth.set_roles(conn, name, [tuple(b.split("@", 1)) if "@" in b else (b, "org") for b in bindings])
        if "independent_approval" in new:
            auth.set_independent(conn, new["independent_approval"], p.name)
        if "notifications" in new:
            have = {c["name"]: c for c in notify.channels(conn)}
            want = {c["name"]: c for c in new["notifications"] or []}
            for name, c in have.items():
                if name not in want or {k: c[k] for k in ("kind", "target")} != {k: want[name].get(k) for k in ("kind", "target")}:
                    notify.remove_channel(conn, c["id"])
            have = {c["name"] for c in notify.channels(conn)}
            for name, c in want.items():
                if name not in have:
                    notify.add_channel(conn, c["kind"], name, c["target"], p.name, c.get("events"), c.get("min_severity", "info"))
        if "privacy" in new:
            pr = new["privacy"] or {}
            privacy.save_settings(conn, pr.get("redact", privacy.DEFAULT_REDACT), pr.get("retention_days") or {}, p.name)
        digest = hashlib.sha256(text.encode()).hexdigest()
        version = conn.execute("INSERT INTO org_config_versions (sha256, body, applied_by, applied_at) VALUES (%s,%s,%s,%s) "
                               "RETURNING version", (digest, text, p.name, time.time())).fetchone()[0]
    activity.record(conn, p.name, "config.applied", object_kind="org_config", object_id=str(version),
                    detail={"sha256": digest, "changes": len(changes)})
    return {"version": version, "sha256": digest, "changes": changes}


def versions(conn) -> list[dict]:
    db.ensure(conn)
    return [{"version": v, "sha256": s, "applied_by": b, "applied_at": a} for v, s, b, a in conn.execute(
        "SELECT version, sha256, applied_by, applied_at FROM org_config_versions ORDER BY version DESC LIMIT 20").fetchall()]
