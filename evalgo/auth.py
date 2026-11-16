"""Who is acting, and what they may do (UX §4; Arch §14.2). Trust-critical: fails closed.

Two modes, set by EVALGO_AUTH when the app starts (anything else refuses to start):
  local     (default) one local operator on this machine holds every role. No sign-in.
            Existing flows and tests run unchanged. Independent approval still holds:
            the operator can't approve their own request.
  accounts  people sign in with local accounts; every request is checked against
            their roles. An OIDC provider can be added behind IdentityProvider without
            changing any check (no external identity provider is used here).

How a request is checked (one app-wide FastAPI dependency, `enforce`, so a route
can't be forgotten; https://fastapi.tiangolo.com/tutorial/dependencies/global-dependencies/):
  1. Find the principal: the local operator, a session cookie, or a read-only API token.
  2. Every change (POST/PUT/PATCH/DELETE) needs the page token in X-EvalGo-Token
     (a custom header a cross-site page can't send, plus SameSite=Strict cookies).
  3. The route's action is looked up: in ROUTE_ACTIONS here, or declared on the
     route with Depends(auth.require(action)). A change with no action is refused
     in accounts mode (deny by default).
  4. The person needs a role that grants the action, for the agent's team when the
     route names an agent (tenancy), directly or through an active delegation.
  5. The change is written to the activity log before it runs; if that fails, it
     doesn't run (activity.py).

Passwords are hashed with scrypt at the OWASP Password Storage Cheat Sheet's
parameters (N=2^17, r=8, p=1). Session tokens are 256-bit random values; only
their SHA-256 is stored; they expire after 2 hours idle or 12 hours in all.
"""

import base64
import hashlib
import hmac
import os
import secrets
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Protocol

from fastapi import HTTPException, Request

from evalgo import db

MODE = os.environ.get("EVALGO_AUTH", "local")
if MODE not in ("local", "accounts"):
    raise RuntimeError(f"EVALGO_AUTH must be 'local' or 'accounts', not {MODE!r}")

LOCAL_OPERATOR = "local operator (no login yet)"   # the name every workstream has recorded so far
COOKIE = "__Host-evalgo_session"   # Secure, Path=/, no Domain (ASVS 5.0 3.3.1, 3.3.3)
IDLE_S, ABSOLUTE_S = 2 * 3600, 12 * 3600
LOCKOUT_FAILS, LOCKOUT_S = 5, 15 * 60
SCRYPT = {"n": 2 ** 17, "r": 8, "p": 1}
MIN_PASSWORD, MAX_PASSWORD = 12, 128

# UX §4 roles. One person can hold several.
ROLES = {
    "developer": "Engineer",
    "domain_owner": "Product manager",
    "evaluator": "Evaluation owner",
    "release_owner": "Release owner",
    "risk": "CISO / risk",
    "platform_admin": "Head of engineering",
    "auditor": "Auditor",
}

_ALL = tuple(ROLES)
_MAKERS = ("developer", "domain_owner", "evaluator", "release_owner", "risk", "platform_admin")

# Every privilege, separately (UX §4: source read, run untrusted code, approve policy,
# issue waiver, publish judge and operate live control are separate privileges).
ACTIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "agent.read": ("See agents, runs and decisions", _ALL),
    "agent.connect": ("Connect an agent (read its source)", ("developer", "platform_admin")),
    "run.execute": ("Run untrusted agent code in the sandbox", ("developer", "evaluator", "release_owner", "platform_admin")),
    "setup.decide": ("Accept limited coverage or wire the gate later", ("developer", "domain_owner", "release_owner", "platform_admin")),
    "brief.confirm": ("Confirm the agent brief looks right", ("domain_owner", "developer")),
    "policy.approve": ("Approve or reject a drafted rule", ("domain_owner", "risk")),
    "scenario.approve": ("Approve a test conversation", ("domain_owner", "evaluator")),
    "scenario.edit": ("Edit a test conversation", ("domain_owner", "evaluator")),
    "holdout.read": ("See holdout test conversations", ("evaluator", "risk")),
    "judge.label": ("Label a judge result", ("evaluator", "domain_owner")),
    "check.draft": ("Draft a check, a standard or a judge", ("developer", "domain_owner", "evaluator", "risk", "platform_admin")),
    "plan.adopt": ("Adopt a Library standard into an agent's plan, or take out an optional check",
                   ("developer", "domain_owner", "platform_admin")),
    "judge.publish": ("Publish a judge", ("evaluator",)),
    "standard.publish": ("Publish a shared standard", ("evaluator", "domain_owner", "platform_admin", "risk")),
    "exception.approve": ("Approve an exception to an org standard", ("platform_admin", "risk")),
    "release.review": ("Decide what a judge was unsure about", ("release_owner", "evaluator")),
    "waiver.request": ("Ask for a waiver", ("developer", "domain_owner", "release_owner")),
    "waiver.approve": ("Approve a waiver", ("release_owner", "risk")),
    "feedback.give": ("Mark a verdict wrong or add a regression case", ("developer", "domain_owner", "evaluator", "release_owner")),
    "finding.triage": ("Triage production findings", ("developer", "domain_owner", "evaluator", "release_owner", "risk")),
    "live.control": ("Pause, restrict or guard a live agent", ("risk", "platform_admin")),
    "ci.connect": ("Connect or disconnect a CI gate", ("developer", "release_owner", "platform_admin")),
    "inbox.collaborate": ("Comment, assign and set due dates", _MAKERS),
    "evidence.export": ("Export evidence", ("release_owner", "risk", "auditor", "platform_admin")),
    "trace.raw": ("See raw traces, tool arguments and record changes", ("developer", "evaluator", "risk")),
    "audit.read": ("Read the activity log", ("risk", "auditor", "platform_admin")),
    "ops.view": ("See platform operations", ("platform_admin", "risk")),
    "cost.view": ("See cost", ("platform_admin", "release_owner", "domain_owner", "risk")),
    "access.manage": ("Manage people, roles and teams", ("platform_admin",)),
    "settings.manage": ("Manage notifications, connections and plugins", ("platform_admin",)),
    "privacy.manage": ("Manage redaction and retention", ("risk", "platform_admin")),
    "data.delete": ("Delete data", ("risk",)),
    "policy.independence": ("Set which approvals need a second person", ("risk",)),
}

# Approvals where the approver must be a different person from the author (UX §4).
INDEPENDENT_DEFAULT = {"waiver.approve", "exception.approve", "judge.publish", "standard.publish"}
INDEPENDENT_CHOICES = {"waiver.approve", "exception.approve", "judge.publish", "standard.publish",
                       "policy.approve", "release.review", "data.delete"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS auth_users (
  name TEXT PRIMARY KEY, display TEXT NOT NULL, email TEXT, password TEXT,
  disabled BOOLEAN NOT NULL DEFAULT FALSE, created_by TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL,
  idp TEXT NOT NULL DEFAULT 'local', subject TEXT);
CREATE TABLE IF NOT EXISTS auth_bindings (
  name TEXT NOT NULL REFERENCES auth_users(name), role TEXT NOT NULL, scope TEXT NOT NULL DEFAULT 'org',
  PRIMARY KEY (name, role, scope));
CREATE TABLE IF NOT EXISTS auth_sessions (
  token_hash TEXT PRIMARY KEY, name TEXT NOT NULL REFERENCES auth_users(name),
  created_at DOUBLE PRECISION NOT NULL, last_seen DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS auth_attempts (
  name TEXT NOT NULL, ok BOOLEAN NOT NULL, at DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS auth_attempts_name ON auth_attempts (name, at);
CREATE TABLE IF NOT EXISTS auth_tokens (
  token_hash TEXT PRIMARY KEY, name TEXT NOT NULL REFERENCES auth_users(name), label TEXT NOT NULL,
  created_at DOUBLE PRECISION NOT NULL, last_used DOUBLE PRECISION, revoked_at DOUBLE PRECISION);
CREATE TABLE IF NOT EXISTS auth_delegations (
  id SERIAL PRIMARY KEY, from_name TEXT NOT NULL, to_name TEXT NOT NULL REFERENCES auth_users(name),
  action TEXT NOT NULL, scope TEXT NOT NULL, reason TEXT NOT NULL, starts_at DOUBLE PRECISION NOT NULL,
  ends_at DOUBLE PRECISION NOT NULL, revoked_at DOUBLE PRECISION, created_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS auth_policy (
  id INTEGER PRIMARY KEY CHECK (id = 1), independent TEXT[] NOT NULL, updated_by TEXT NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL);
"""
db.register(SCHEMA)


class Denied(HTTPException):
    def __init__(self, detail: str, status: int = 403):
        super().__init__(status, detail)


@dataclass(frozen=True)
class Principal:
    name: str
    display: str
    kind: str                                   # local · account · token
    bindings: frozenset = frozenset()           # {(role, scope)}; scope is "org" or "team:<id>"
    delegated: tuple = ()                       # ((action, scope, from_name), ...) active now
    read_only: bool = False

    @property
    def roles(self) -> list[str]:
        return sorted({r for r, _ in self.bindings})


LOCAL = Principal(name=LOCAL_OPERATOR, display="Local operator", kind="local",
                  bindings=frozenset((r, "org") for r in ROLES))

_current: ContextVar[Principal | None] = ContextVar("evalgo_principal", default=None)
_memo: ContextVar[dict | None] = ContextVar("evalgo_request_memo", default=None)


def request_memo() -> dict | None:
    """Facts read once per request (agent teams); None outside a request."""
    return _memo.get()


def actor() -> str:
    """The name to record as who did something in this request. Use it instead of a fixed string."""
    p = _current.get()
    if p is None:
        if MODE == "local":
            return LOCAL_OPERATOR
        raise Denied("Sign in to do this.", 401)
    return p.name


def current() -> Principal | None:
    return _current.get() or (LOCAL if MODE == "local" else None)


# --- passwords --------------------------------------------------------------------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = SCRYPT["n"], SCRYPT["r"], SCRYPT["p"]
    h = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=256 * 1024 * 1024, dklen=32)
    return f"scrypt${n}${r}${p}${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def check_password(password: str, stored: str | None) -> bool:
    try:
        algo, n, r, p, salt, want = (stored or "").split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             maxmem=256 * 1024 * 1024, dklen=32)
        return hmac.compare_digest(got, base64.b64decode(want))
    except (ValueError, TypeError):
        return False


_DUMMY = None


def _dummy_hash() -> str:
    global _DUMMY
    _DUMMY = _DUMMY or hash_password(secrets.token_urlsafe(16))
    return _DUMMY


def password_problem(password: str, name: str = "") -> str | None:
    if not MIN_PASSWORD <= len(password or "") <= MAX_PASSWORD:
        return f"Use {MIN_PASSWORD} to {MAX_PASSWORD} characters."
    if name and name.lower() in password.lower():
        return "Don't use your account name in the password."
    return None


# --- people -----------------------------------------------------------------------

def _check_scope(scope: str) -> str:
    if scope == "org" or (scope.startswith("team:") and len(scope) > 5):
        return scope
    raise ValueError("a role applies to the whole org or to one team")


def create_user(conn, name: str, display: str, roles: list[tuple[str, str]], by: str, password: str | None = None,
                email: str | None = None) -> None:
    import re
    if not re.fullmatch(r"[a-z][a-z0-9._-]{1,39}", name or ""):
        raise ValueError("An account name is 2 to 40 lowercase letters, digits, dots, dashes or underscores.")
    if password is not None and (problem := password_problem(password, name)):
        raise ValueError(problem)
    if conn.execute("SELECT 1 FROM auth_users WHERE name = %s", (name,)).fetchone():
        raise ValueError("That account name is taken.")
    conn.execute("INSERT INTO auth_users (name, display, email, password, created_by, created_at) VALUES (%s,%s,%s,%s,%s,%s)",
                 (name, display.strip()[:80] or name, email, hash_password(password) if password else None, by, time.time()))
    set_roles(conn, name, roles)


def set_roles(conn, name: str, roles: list[tuple[str, str]]) -> None:
    bad = [r for r, _ in roles if r not in ROLES]
    if bad:
        raise ValueError(f"unknown role: {', '.join(bad)}")
    conn.execute("DELETE FROM auth_bindings WHERE name = %s", (name,))
    for role, scope in roles:
        conn.execute("INSERT INTO auth_bindings VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", (name, role, _check_scope(scope)))


def set_password(conn, name: str, password: str) -> None:
    if problem := password_problem(password, name):
        raise ValueError(problem)
    conn.execute("UPDATE auth_users SET password = %s WHERE name = %s", (hash_password(password), name))
    conn.execute("DELETE FROM auth_sessions WHERE name = %s", (name,))   # every other session ends


def set_disabled(conn, name: str, disabled: bool) -> None:
    conn.execute("UPDATE auth_users SET disabled = %s WHERE name = %s", (disabled, name))
    if disabled:
        conn.execute("DELETE FROM auth_sessions WHERE name = %s", (name,))
        conn.execute("UPDATE auth_tokens SET revoked_at = %s WHERE name = %s AND revoked_at IS NULL", (time.time(), name))


def users(conn) -> list[dict]:
    rows = conn.execute("SELECT name, display, email, disabled, created_at, password IS NOT NULL, idp FROM auth_users "
                        "ORDER BY name").fetchall()
    binds: dict = {}
    for n, role, scope in conn.execute("SELECT name, role, scope FROM auth_bindings ORDER BY role").fetchall():
        binds.setdefault(n, []).append({"role": role, "scope": scope})
    return [{"name": n, "display": d, "email": e, "disabled": dis, "created_at": c, "has_password": pw, "idp": idp,
             "roles": binds.get(n, [])} for n, d, e, dis, c, pw, idp in rows]


def count_users(conn) -> int:
    return conn.execute("SELECT count(*) FROM auth_users").fetchone()[0]


def _principal(conn, name: str, kind: str, read_only: bool = False) -> Principal | None:
    row = conn.execute("SELECT display, disabled FROM auth_users WHERE name = %s", (name,)).fetchone()
    if not row or row[1]:
        return None
    binds = frozenset(conn.execute("SELECT role, scope FROM auth_bindings WHERE name = %s", (name,)).fetchall())
    now = time.time()
    dele = tuple(conn.execute("SELECT action, scope, from_name FROM auth_delegations WHERE to_name = %s AND "
                              "revoked_at IS NULL AND starts_at <= %s AND ends_at > %s", (name, now, now)).fetchall())
    return Principal(name=name, display=row[0], kind=kind, bindings=binds, delegated=dele, read_only=read_only)


# --- sign-in and sessions (OWASP Session Management Cheat Sheet) --------------------

def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def login(conn, name: str, password: str) -> str:
    """A new session token, or Denied. Same message whether the name or the password is wrong."""
    name = (name or "").strip().lower()
    now = time.time()
    fails = conn.execute("SELECT count(*) FROM auth_attempts WHERE name = %s AND NOT ok AND at > %s",
                         (name, now - LOCKOUT_S)).fetchone()[0]
    if fails >= LOCKOUT_FAILS:
        raise Denied("Too many attempts. Try again in 15 minutes.", 429)
    row = conn.execute("SELECT password, disabled FROM auth_users WHERE name = %s AND idp = 'local'", (name,)).fetchone()
    ok = check_password(password or "", row[0] if row else _dummy_hash()) and bool(row) and not row[1]
    conn.execute("INSERT INTO auth_attempts VALUES (%s,%s,%s)", (name, ok, now))
    if not ok:
        raise Denied("Name or password is wrong.", 401)
    token = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO auth_sessions VALUES (%s,%s,%s,%s)", (_h(token), name, now, now))
    return token


def logout(conn, token: str | None) -> None:
    if token:
        conn.execute("DELETE FROM auth_sessions WHERE token_hash = %s", (_h(token),))


def session_principal(conn, token: str | None) -> Principal | None:
    if not token:
        return None
    now = time.time()
    row = conn.execute("SELECT name, created_at, last_seen FROM auth_sessions WHERE token_hash = %s", (_h(token),)).fetchone()
    if not row:
        return None
    name, created, seen = row
    if now - seen > IDLE_S or now - created > ABSOLUTE_S:
        conn.execute("DELETE FROM auth_sessions WHERE token_hash = %s", (_h(token),))
        return None
    if now - seen > 60:
        conn.execute("UPDATE auth_sessions SET last_seen = %s WHERE token_hash = %s", (now, _h(token)))
    return _principal(conn, name, "account")


def new_api_token(conn, name: str, label: str) -> str:
    """A read-only token for scripts (REST API). Shown once; only its hash is kept."""
    token = "evg_" + secrets.token_urlsafe(32)
    conn.execute("INSERT INTO auth_tokens (token_hash, name, label, created_at) VALUES (%s,%s,%s,%s)",
                 (_h(token), name, label.strip()[:80] or "API token", time.time()))
    return token


def token_principal(conn, token: str) -> Principal | None:
    row = conn.execute("SELECT name FROM auth_tokens WHERE token_hash = %s AND revoked_at IS NULL", (_h(token),)).fetchone()
    if not row:
        return None
    conn.execute("UPDATE auth_tokens SET last_used = %s WHERE token_hash = %s", (time.time(), _h(token)))
    return _principal(conn, row[0], "token", read_only=True)


# --- identity providers: local accounts now; OIDC slots in here -------------------

class IdentityProvider(Protocol):
    """Turns proof of identity into an account name. A future OIDC provider verifies the ID
    token (issuer, audience, signature, expiry) and maps (iss, sub) to an account; roles
    still come from EvalGo's own bindings, never from the provider's claims alone."""
    id: str

    def authenticate(self, conn, credentials: dict) -> str: ...


class LocalPasswords:
    id = "local"

    def authenticate(self, conn, credentials: dict) -> str:
        return login(conn, credentials.get("name", ""), credentials.get("password", ""))


PROVIDERS: dict[str, IdentityProvider] = {"local": LocalPasswords()}


def link_external_identity(conn, name: str, idp: str, subject: str) -> None:
    """Bind an account to an external identity (OIDC: issuer + subject). Roles stay EvalGo's."""
    conn.execute("UPDATE auth_users SET idp = %s, subject = %s WHERE name = %s", (idp, subject, name))


# --- permissions ------------------------------------------------------------------

def agent_scope(agent: str | None) -> str | None:
    if not agent:
        return None
    try:
        from evalgo import org
        return f"team:{org.agent_team(agent)}"
    except Exception:  # noqa: BLE001 - unknown team: only org-wide roles apply (fail closed)
        return "team:?"


def _grants(held: str, needed: str) -> bool:
    return held == "org" or held == needed


def allowed(p: Principal | None, action: str, agent: str | None = None) -> bool:
    """Does this principal hold this action, for this agent's team? With no agent, only an
    org-wide role counts. Unknown action: no."""
    if p is None or action not in ACTIONS:
        return False
    need = agent_scope(agent) if agent else "org"
    roles = ACTIONS[action][1]
    if any(r in roles and _grants(s, need) for r, s in p.bindings):
        return True
    return any(a == action and _grants(s, need) for a, s, _ in p.delegated)


def teams_visible(p: Principal | None) -> set[str] | None:
    """The teams whose agents this principal may see; None means every team."""
    if p is None:
        return set()
    if any(s == "org" for _, s in p.bindings):
        return None
    return {s.removeprefix("team:") for _, s in p.bindings} | {s.removeprefix("team:") for _, s, _ in p.delegated}


def can_see_agent(p: Principal | None, agent: str) -> bool:
    vis = teams_visible(p)
    if vis is None:
        return True
    try:
        from evalgo import org
        return org.agent_team(agent) in vis
    except Exception:  # noqa: BLE001
        return False


def independent_actions(conn=None) -> set[str]:
    def read(c):
        row = c.execute("SELECT independent FROM auth_policy WHERE id = 1").fetchone()
        return set(row[0]) if row else set(INDEPENDENT_DEFAULT)
    try:
        if conn is not None:
            return read(conn)
        with db.connect() as c:
            return read(c)
    except Exception:  # noqa: BLE001 - can't read the policy: demand independence everywhere
        return set(INDEPENDENT_CHOICES)


def set_independent(conn, actions: list[str], by: str) -> set[str]:
    bad = set(actions) - INDEPENDENT_CHOICES
    if bad:
        raise ValueError(f"not an approval: {', '.join(sorted(bad))}")
    conn.execute("INSERT INTO auth_policy VALUES (1, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET "
                 "independent = EXCLUDED.independent, updated_by = EXCLUDED.updated_by, updated_at = EXCLUDED.updated_at",
                 (sorted(actions), by, time.time()))
    return set(actions)


def require_independent(p: Principal | None, author: str | None, action: str, conn=None) -> None:
    """Refuse when this approval needs a second person and the approver is the author,
    or the author's delegate for it. Fails closed on a missing author."""
    if action not in independent_actions(conn):
        return
    if p is None:
        raise Denied("Sign in to do this.", 401)
    if not author:
        raise Denied("This needs an independent approver, and who asked for it isn't recorded.")
    if author == p.name or any(a == action and frm == author for a, _, frm in p.delegated):
        raise Denied("This needs a second person: you can't approve your own request.")


def delegate(conn, giver: Principal, to_name: str, action: str, scope: str, reason: str, days: float) -> int:
    """Lend one approval right for a while (UX §12 "Delegate"). Only a right you hold yourself,
    never re-delegated, at most 30 days, with a reason."""
    if giver.kind == "local":
        raise Denied("Delegation needs accounts: there's only one person here.")
    _check_scope(scope)
    if action not in ACTIONS or not any(r in ACTIONS[action][1] and _grants(s, scope) for r, s in giver.bindings):
        raise Denied("You can only delegate a right you hold yourself.")
    if to_name == giver.name:
        raise ValueError("Delegate to someone else.")
    if not reason.strip() or not 0 < days <= 30:
        raise ValueError("Give a reason, and up to 30 days.")
    if not conn.execute("SELECT 1 FROM auth_users WHERE name = %s AND NOT disabled", (to_name,)).fetchone():
        raise ValueError("No such account.")
    now = time.time()
    return conn.execute("INSERT INTO auth_delegations (from_name, to_name, action, scope, reason, starts_at, ends_at, "
                        "created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                        (giver.name, to_name, action, _check_scope(scope), reason.strip()[:300], now, now + days * 86400,
                         now)).fetchone()[0]


def delegations(conn, name: str | None = None) -> list[dict]:
    now = time.time()
    q = ("SELECT id, from_name, to_name, action, scope, reason, starts_at, ends_at, revoked_at FROM auth_delegations")
    rows = conn.execute(q + (" WHERE from_name = %s OR to_name = %s" if name else "") + " ORDER BY id DESC",
                        (name, name) if name else ()).fetchall()
    keys = ("id", "from_name", "to_name", "action", "scope", "reason", "starts_at", "ends_at", "revoked_at")
    return [{**dict(zip(keys, r)), "active": r[8] is None and r[6] <= now < r[7]} for r in rows]


def revoke_delegation(conn, did: int, by: Principal) -> bool:
    row = conn.execute("SELECT from_name, to_name FROM auth_delegations WHERE id = %s", (did,)).fetchone()
    if not row or (by.name not in row and not allowed(by, "access.manage")):
        return False
    conn.execute("UPDATE auth_delegations SET revoked_at = %s WHERE id = %s AND revoked_at IS NULL", (time.time(), did))
    return True


# --- the checks on every request ----------------------------------------------------

SAFE = ("GET", "HEAD", "OPTIONS")
PUBLIC = "public"            # anyone (the sign-in screen needs these)
SIGNED = "signed-in"         # anyone signed in

# Routes other workstreams own, mapped to the action they need. A callable decides from
# the request (an Inbox item's kind decides which approval right it needs).
def _inbox_item_action(request: Request) -> str | None:
    try:
        item_id = int(request.path_params.get("item_id"))
        with db.connect() as conn:
            row = conn.execute("SELECT kind FROM inbox WHERE id = %s", (item_id,)).fetchone()
    except (TypeError, ValueError):
        return None
    if not row:
        return "inbox.collaborate"          # the handler answers 404
    from evalgo import collab
    return collab.action_for(row[0])


ROUTE_ACTIONS = {
    ("GET", "/api/session"): PUBLIC,
    ("POST", "/api/jobs"): "run.execute",
    ("POST", "/api/jobs/{job_id}/cancel"): "run.execute",
    ("PUT", "/api/agents/{name}/ci/github"): "ci.connect",
    ("DELETE", "/api/agents/{name}/ci"): "ci.connect",
    ("POST", "/api/connect"): "agent.connect",
    ("POST", "/api/releases/{release_id}/exceptions"): "waiver.request",
    ("POST", "/api/exceptions/{exc_id}"): "waiver.approve",
    ("POST", "/api/releases/{release_id}/review"): "release.review",
    ("POST", "/api/releases/{release_id}/feedback"): "feedback.give",
    ("PUT", "/api/agents/{name}/scenarios/{scenario_id}"): "scenario.edit",
    ("POST", "/api/inbox/{item_id}"): _inbox_item_action,
    ("POST", "/api/agents/{name}/brief/confirm"): "brief.confirm",
    ("POST", "/api/agents/{name}/setup/{step}/skip"): "setup.decide",
    ("DELETE", "/api/agents/{name}/setup/{step}/skip"): "setup.decide",
    ("GET", "/releases/{release_id}/evidence.zip"): "evidence.export",
    ("GET", "/releases/{release_id}/summary"): SIGNED,
}


def require(action: str):
    """A route dependency: the signed-in principal if they hold `action` (for the route's
    agent, when it names one); 401 or 403 otherwise."""
    if action not in ACTIONS:
        raise RuntimeError(f"unknown action {action!r}")     # a programming mistake, at import

    def dependency(request: Request) -> Principal:
        p = getattr(request.state, "principal", None) or current()
        _check(p, action, _agent_of(request), request.method)
        return p
    dependency.evalgo_action = action
    return dependency


def _agent_of(request: Request) -> str | None:
    """The agent a request is about: named in the path, or the owner of the release or
    Inbox item it names. Looked up once per request."""
    if "agent" in request.state._state:
        return request.state.agent
    pp = request.path_params
    agent = pp.get("name") or pp.get("agent")
    if not agent and request.method not in SAFE and getattr(request, "_body", b""):
        try:
            body = __import__("json").loads(request._body)
            agent = body.get("agent") if isinstance(body, dict) and isinstance(body.get("agent"), str) else None
        except ValueError:
            agent = None
    if not agent and (pp.get("release_id") or pp.get("item_id")):
        with db.connect() as conn:
            if pp.get("release_id"):
                row = conn.execute("SELECT agent FROM releases WHERE release_id = %s", (pp["release_id"],)).fetchone()
            else:
                try:
                    row = conn.execute("SELECT agent FROM inbox WHERE id = %s", (int(pp["item_id"]),)).fetchone()
                except ValueError:
                    row = None
            agent = row[0] if row else None
    request.state.agent = agent
    return agent


def check(action: str, agent: str | None = None) -> Principal:
    """Inside a route, when the right needed depends on the body: the acting principal if
    they hold `action` for `agent`; Denied (401/403) otherwise."""
    if action not in ACTIONS:
        raise RuntimeError(f"unknown action {action!r}")
    p = current()
    _check(p, action, agent, "POST")
    return p


def _check(p: Principal | None, action: str, agent: str | None, method: str) -> None:
    if p is None:
        raise Denied("Sign in to do this.", 401)
    if p.read_only and method not in SAFE:
        raise Denied("An API token can only read.")
    if not allowed(p, action, agent):
        raise Denied(f"You don't have the right to do this ({ACTIONS[action][0].lower()}).")


def _declared(route) -> list[str]:
    dep = getattr(route, "dependant", None)
    return [a for d in (dep.dependencies if dep else []) if (a := getattr(d.call, "evalgo_action", None))]


def resolve(request: Request) -> Principal | None:
    if MODE == "local":
        return LOCAL
    auth_header = request.headers.get("authorization", "")
    with db.connect() as conn:
        if auth_header.lower().startswith("bearer evg_"):
            return token_principal(conn, auth_header.split(None, 1)[1].strip())
        return session_principal(conn, request.cookies.get(COOKIE))


NO_PAGE_TOKEN = {("POST", "/api/notify/sink/{channel}")}   # machine to machine: signed (Standard Webhooks)
UNMAPPED: set[tuple[str, str]] = set()      # changes with no permission set (local mode lets them through)


def _authorize(request: Request, p: Principal | None) -> None:
    route = request.scope.get("route")
    path, method = getattr(route, "path", request.url.path), request.method
    if not path.startswith(("/api/", "/releases/")):
        return                               # the app's screens; their data comes from /api
    rule = ROUTE_ACTIONS.get((method, path))
    if method not in SAFE and (method, path) not in NO_PAGE_TOKEN:
        from evalgo.web.api import TOKEN
        if not secrets.compare_digest(request.headers.get("x-evalgo-token") or "", TOKEN):
            raise Denied("This page has expired. Reload it and try again.")
    if rule != PUBLIC:
        if p is None:
            raise Denied("Sign in to do this.", 401)
        if callable(rule):
            rule = rule(request)
        declared = _declared(route)
        if rule in (None, SIGNED):
            agent = _agent_of(request)
            if agent and not can_see_agent(p, agent):
                raise Denied("This agent belongs to a team you're not in.")
            if method not in SAFE:
                if p.read_only:
                    raise Denied("An API token can only read.")
                if rule is None and not declared:
                    if MODE == "accounts":
                        raise Denied("This change has no permission set, so it's refused.")
                    UNMAPPED.add((method, path))
        else:
            _check(p, rule, _agent_of(request), method)
        request.state.action = rule if isinstance(rule, str) and rule != SIGNED else (declared[0] if declared else None)
    if method not in SAFE:
        from evalgo import activity
        activity.requested(request, p)


def _authorize_logged(request: Request, p: Principal | None) -> None:
    try:
        _authorize(request, p)
    except Denied as e:
        # Failed authorization is logged (ASVS 5.0 16.3.2): every refused change, and any
        # refusal of someone signed in. Anonymous reads (a signed-out page polling) aren't.
        if (request.method not in SAFE or p is not None) and e.status_code in (401, 403):
            from evalgo import activity
            activity.denied(request, p, e.status_code, e.detail)
        raise


async def enforce(request: Request) -> None:
    """The app-wide check. Runs before every route's own dependencies."""
    from starlette.concurrency import run_in_threadpool
    if request.method not in SAFE and "json" in request.headers.get("content-type", ""):
        try:
            await request.body()             # cached, so the activity log can summarize it
        except RuntimeError:
            pass                             # already read by the route's own body parsing
    p = await run_in_threadpool(resolve, request)
    request.state.principal = p
    _current.set(p)
    _memo.set({})
    await run_in_threadpool(_authorize_logged, request, p)
