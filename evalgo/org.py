"""The org: teams, who owns each agent, and the views across every agent
(UX §11.3, §16.2; Arch §12.4).

Persona: head of engineering and CISO. Job: "see every agent at once: its latest
decision, whether its gate is really enforced, and where coverage, findings,
reviews and spend stand, by team, risk and capability".

Never one 0–100 score across unrelated agents (decision 002, UX §11.3): every
number here is a count of something you can open, with what it's out of.
The per-agent facts come from the same function the Agents page uses
(api._agent_row), so the two never disagree.
"""

import re
import time

from evalgo import db, store

SCHEMA = """
CREATE TABLE IF NOT EXISTS org_teams (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, created_by TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS org_agents (
  agent TEXT PRIMARY KEY, team TEXT NOT NULL REFERENCES org_teams(id), owner TEXT, risk_tier TEXT,
  updated_by TEXT NOT NULL, updated_at DOUBLE PRECISION NOT NULL);
"""
db.register(SCHEMA)

DEFAULT_TEAM = "default"
RISK_TIERS = ("high", "medium", "low")
STALE_AFTER_S = 7 * 86400


def teams(conn) -> list[dict]:
    rows = conn.execute("SELECT id, name FROM org_teams ORDER BY name").fetchall()
    out = [{"id": i, "name": n} for i, n in rows]
    if not any(t["id"] == DEFAULT_TEAM for t in out):
        out.insert(0, {"id": DEFAULT_TEAM, "name": "Unassigned"})
    return out


def add_team(conn, team_id: str, name: str, by: str) -> None:
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", team_id or ""):
        raise ValueError("A team ID is 2 to 31 lowercase letters, digits or dashes.")
    if conn.execute("SELECT 1 FROM org_teams WHERE id = %s", (team_id,)).fetchone():
        raise ValueError("That team exists.")
    conn.execute("INSERT INTO org_teams VALUES (%s,%s,%s,%s)", (team_id, name.strip()[:60] or team_id, by, time.time()))


def _ensure_default(conn) -> None:
    conn.execute("INSERT INTO org_teams VALUES (%s,'Unassigned','EvalGo',%s) ON CONFLICT DO NOTHING",
                 (DEFAULT_TEAM, time.time()))


def set_agent(conn, agent: str, by: str, team: str | None = None, owner: str | None = None,
              risk_tier: str | None = None) -> dict:
    if not conn.execute("SELECT 1 FROM agents WHERE name = %s", (agent,)).fetchone():
        raise ValueError(f"There's no agent called {agent}.")
    if team and not conn.execute("SELECT 1 FROM org_teams WHERE id = %s", (team,)).fetchone() and team != DEFAULT_TEAM:
        raise ValueError("No such team.")
    if owner and not conn.execute("SELECT 1 FROM auth_users WHERE name = %s", (owner,)).fetchone():
        raise ValueError("The owner must be an account.")
    if risk_tier and risk_tier not in RISK_TIERS:
        raise ValueError("Risk is high, medium or low.")
    _ensure_default(conn)
    cur = agent_settings(conn, agent)
    conn.execute("INSERT INTO org_agents VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (agent) DO UPDATE SET team = EXCLUDED.team, "
                 "owner = EXCLUDED.owner, risk_tier = EXCLUDED.risk_tier, updated_by = EXCLUDED.updated_by, "
                 "updated_at = EXCLUDED.updated_at",
                 (agent, team or cur["team"], owner if owner is not None else cur["owner"],
                  risk_tier if risk_tier is not None else cur["risk_tier_set"], by, time.time()))
    return agent_settings(conn, agent)


def agent_settings(conn, agent: str) -> dict:
    db.ensure(conn)
    row = conn.execute("SELECT team, owner, risk_tier FROM org_agents WHERE agent = %s", (agent,)).fetchone()
    return {"team": row[0] if row else DEFAULT_TEAM, "owner": row[1] if row else None,
            "risk_tier_set": row[2] if row else None}


def agent_team(agent: str, conn=None) -> str:
    """The agent's team. Within one request every agent's team is read once (auth.request_memo),
    so a team change applies from the next request on."""
    from evalgo import auth
    memo = auth.request_memo()
    if memo is not None and "teams" in memo:
        return memo["teams"].get(agent, DEFAULT_TEAM)
    if conn is None:
        with db.connect() as c:
            return agent_team(agent, c)
    db.ensure(conn)
    if memo is not None:
        memo["teams"] = dict(conn.execute("SELECT agent, team FROM org_agents").fetchall())
        return memo["teams"].get(agent, DEFAULT_TEAM)
    return agent_settings(conn, agent)["team"]


def agent_owner(agent: str, conn=None) -> str | None:
    """The account that owns an agent (routes its findings and reviews). With one local
    operator, that operator; with accounts and no owner set, nobody (None: unassigned)."""
    from evalgo import auth
    if auth.MODE == "local":
        return auth.LOCAL_OPERATOR
    if conn is None:
        with db.connect() as c:
            return agent_owner(agent, c)
    return agent_settings(conn, agent)["owner"]


# --- what each agent can do, and how risky that is (Arch §6.1 capability packs) ------

CAPABILITIES = {
    "moves_money": ("Moves money", re.compile(r"(?i)refund|payment|charge|payout|invoice|credit")),
    "sends_messages": ("Sends messages", re.compile(r"(?i)email|message|notify|sms|send|post")),
    "changes_records": ("Changes records", None),
    "reads_data": ("Reads data only", None),
}


def capabilities(conn, agent: str) -> list[str]:
    """From the drafted brief's tools (what the code shows), labelled as inferred by the caller."""
    tools = ((store.drafted_package(conn, agent) or {}).get("agent_profile") or {}).get("tools") or []
    found = set()
    for t in tools:
        if not isinstance(t, dict):
            continue
        text = f"{t.get('name', '')} {t.get('side_effect') or ''}"
        if CAPABILITIES["moves_money"][1].search(text):
            found.add("moves_money")
        elif t.get("changes_records"):
            found.add("changes_records")
        if CAPABILITIES["sends_messages"][1].search(str(t.get("side_effect") or "")):
            found.add("sends_messages")
    return sorted(found) or (["reads_data"] if tools else [])


def risk_tier(conn, agent: str, caps: list[str]) -> tuple[str | None, str]:
    """(tier, how it's known): set by a person, or inferred from capabilities, or unknown."""
    tier = agent_settings(conn, agent)["risk_tier_set"]
    if tier:
        return tier, "set"
    if not caps:
        return None, "unknown"
    if "moves_money" in caps or "changes_records" in caps:
        return "high", "inferred"
    return ("medium" if "sends_messages" in caps else "low"), "inferred"


# --- the views ------------------------------------------------------------------------

def _rows(conn, visible: set[str] | None):
    from evalgo.web import api
    rows = []
    for name, title in conn.execute("SELECT name, title FROM agents ORDER BY name").fetchall():
        team = agent_settings(conn, name)["team"]
        if visible is not None and team not in visible:
            continue
        rows.append((api._agent_row(conn, name, title), team))
    return rows


def enforcement_map(conn, visible: set[str] | None = None) -> dict:
    """UX §16.2: every agent, its latest real-model decision, and whether its gate is
    verified as enforced. Practice runs never headline here."""
    db.ensure(conn)
    names = {t["id"]: t["name"] for t in teams(conn)}
    out = []
    for r, team in _rows(conn, visible):
        out.append({"agent": r.name, "title": r.title, "team": team, "team_name": names.get(team, team),
                    "decision": r.decision.model_dump(), "release_id": r.release_id, "evaluated_at": r.evaluated_at,
                    "gate": r.ci.model_dump(), "limited_coverage": r.limited_coverage})
    enforced = sum(1 for x in out if x["gate"]["enforced"])
    return {"agents": out, "enforced": enforced, "total": len(out)}


def _open_reviews(conn) -> dict[str, dict]:
    now = time.time()
    out: dict = {}
    for agent, due in conn.execute(
            "SELECT i.agent, c.due_at FROM inbox i LEFT JOIN collab_items c ON c.item_id = i.id "
            "WHERE i.status = 'open'").fetchall():
        x = out.setdefault(agent, {"open": 0, "overdue": 0})
        x["open"] += 1
        x["overdue"] += 1 if due and due < now else 0
    return out


def _spend(conn) -> dict[str, dict]:
    out: dict = {}
    for agent, mode, spent in conn.execute(
            "SELECT agent, mode, coalesce((release->>'spent_usd')::float, 0) FROM releases").fetchall():
        x = out.setdefault(agent, {"offline_usd": 0.0, "runs": 0})
        x["offline_usd"] += spent if mode == "live" else 0.0
        x["runs"] += 1
    return out


def _standards_behind() -> dict[str, list[str]] | None:
    """Per agent, the required Library standards it hasn't adopted or isn't on the latest
    version of (W3's catalog). None if the Library can't be read: shown as unknown, not as zero."""
    try:
        from evalgo import library
        out: dict[str, list[str]] = {}
        for obj in library.catalog():
            if obj.get("required"):
                for agent in set(obj.get("not_adopted") or []) | set(obj.get("not_on_latest") or []):
                    out.setdefault(agent, []).append(obj["title"])
        return out
    except Exception:  # noqa: BLE001
        return None


def dashboard(conn, visible: set[str] | None = None) -> dict:
    """Arch §12.4 / UX §11.3: the cross-team view, by team, risk tier and capability."""
    from evalgo import collab  # noqa: F401  (its tables are read below)
    db.ensure(conn)
    reviews, spend, now = _open_reviews(conn), _spend(conn), time.time()
    behind = _standards_behind()
    names = {t["id"]: t["name"] for t in teams(conn)}
    agents = []
    for r, team in _rows(conn, visible):
        caps = capabilities(conn, r.name)
        tier, tier_source = risk_tier(conn, r.name, caps)
        ver = conn.execute("SELECT conformance, report FROM verifications WHERE agent = %s", (r.name,)).fetchone()
        unobserved = sorted(k for k, x in ((ver[1] or {}).get("requirements") or {}).items()
                            if x.get("status") == "not met") if ver else []
        latest = conn.execute("SELECT gate_result FROM releases WHERE agent = %s AND mode = 'live' AND "
                              "release->>'mutant' IS NULL ORDER BY created_at DESC LIMIT 1", (r.name,)).fetchone()
        critical_fails = sorted({o["rule"] for o in (latest[0]["outcomes"] if latest else [])
                                 if o.get("severity") == "critical" and o.get("outcome") == "FAIL"})
        fresh = r.evaluated_at and now - r.evaluated_at < STALE_AFTER_S
        agents.append({
            "agent": r.name, "title": r.title, "team": team, "team_name": names.get(team, team),
            "risk_tier": tier, "risk_source": tier_source, "capabilities": caps,
            "decision": r.decision.model_dump(), "gate": r.ci.model_dump(),
            "conformance": ver[0] if ver else None, "unobserved": unobserved,
            "evaluated_at": r.evaluated_at, "fresh": bool(fresh),
            "evidence": "signed" if r.signed else ("signature problem" if r.signed is False else "none"),
            "expires_at": r.expires_at, "critical_failing": critical_fails,
            "reviews_open": reviews.get(r.name, {}).get("open", 0),
            "reviews_overdue": reviews.get(r.name, {}).get("overdue", 0),
            "offline_usd": round(spend.get(r.name, {}).get("offline_usd", 0.0), 4),
            "rules_must": r.rules_must, "open_rules": r.open_rules, "gate_refuses": bool(r.gate_refuses),
            "standards_behind": None if behind is None else behind.get(r.name, []),
        })
    return {"agents": agents, "groups": {k: _group(agents, k) for k in ("team", "risk_tier", "capability")},
            "totals": _totals(agents), "generated_at": now}


def _totals(agents: list[dict]) -> dict:
    n = len(agents)
    return {"agents": n, "gate_enforced": sum(a["gate"]["enforced"] for a in agents),
            # a GO the gate refuses (decision 012) isn't cleared: the Team overview said 2 while every home said 0
            "cleared": sum(a["decision"]["code"] == "GO" and not a.get("gate_refuses") for a in agents),
            "blocked": sum(a["decision"]["code"] == "NO_GO" for a in agents),
            "no_real_result": sum(a["decision"]["code"] is None for a in agents),
            "full_tracing": sum(a["conformance"] == "full" for a in agents),
            "stale": sum(not a["fresh"] for a in agents),
            "critical_failing": sum(bool(a["critical_failing"]) for a in agents),
            "reviews_open": sum(a["reviews_open"] for a in agents),
            "reviews_overdue": sum(a["reviews_overdue"] for a in agents),
            "signed": sum(a["evidence"] == "signed" for a in agents),
            "standards_behind": sum(bool(a.get("standards_behind")) for a in agents),
            "offline_usd": round(sum(a["offline_usd"] for a in agents), 4)}


def _group(agents: list[dict], by: str) -> list[dict]:
    buckets: dict = {}
    for a in agents:
        keys = a["capabilities"] or ["unknown"] if by == "capability" else [a["team"] if by == "team" else a["risk_tier"] or "unknown"]
        for k in keys:
            buckets.setdefault(k, []).append(a)
    label = {"capability": lambda k: CAPABILITIES.get(k, ("Not known yet",))[0],
             "risk_tier": lambda k: {"high": "High risk", "medium": "Medium risk", "low": "Low risk"}.get(k, "Risk not known"),
             "team": lambda k: next((a["team_name"] for a in agents if a["team"] == k), k)}[by]
    return [{"key": k, "label": label(k), **_totals(v), "members": [a["agent"] for a in v]}
            for k, v in sorted(buckets.items(), key=lambda kv: (kv[0] == "unknown", kv[0]))]


def snapshot(conn, visible: set[str] | None = None) -> dict:
    """What the head of engineering's home needs at a glance (for evalgo-ux's persona home)."""
    dash = dashboard(conn, visible)
    t = dash["totals"]
    return {"totals": t, "attention": [a for a in dash["agents"] if a["critical_failing"] or not a["gate"]["enforced"]
                                       or a["reviews_overdue"]][:10], "generated_at": dash["generated_at"]}


def risk_view(conn, visible: set[str] | None = None) -> dict:
    """What the CISO's home needs: what's actually enforced, where critical rules fail,
    evidence state and the log's integrity (for evalgo-ux's persona home)."""
    from evalgo import activity, auth
    dash = dashboard(conn, visible)
    chain = activity.verify(conn)
    return {"enforcement": enforcement_map(conn, visible),
            "critical_failing": [{"agent": a["agent"], "rules": a["critical_failing"]} for a in dash["agents"]
                                 if a["critical_failing"]],
            "unsigned": [a["agent"] for a in dash["agents"] if a["evidence"] != "signed"],
            "high_risk_unenforced": [a["agent"] for a in dash["agents"]
                                     if a["risk_tier"] == "high" and not a["gate"]["enforced"]],
            "activity_log": {"intact": chain["intact"], "events": chain["events"]},
            "independent_approvals": sorted(auth.independent_actions(conn)),
            "sign_in": auth.MODE}


def store_ready() -> bool:
    try:
        with store.connect():
            return True
    except Exception:  # noqa: BLE001
        return False
