"""Sign-in, people, roles, teams and delegation (W6; UX §4, §13.3; Arch §14.2).

Personas: everyone (sign in), head of engineering (people, roles, teams), CISO
(which approvals need a second person). Every check happens in evalgo.auth; this
router only translates HTTP to it. Account routes name the person `{user}`, never
`{name}`, which is reserved for agents (team scoping reads it).
"""

import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from evalgo import activity, auth, db, org

router = APIRouter(prefix="/api")

auth.ROUTE_ACTIONS.update({
    ("GET", "/api/auth/me"): auth.PUBLIC,
    ("POST", "/api/auth/login"): auth.PUBLIC,
    ("POST", "/api/auth/logout"): auth.PUBLIC,
    ("POST", "/api/auth/first-admin"): auth.PUBLIC,
    ("PUT", "/api/auth/me/password"): auth.SIGNED,
    ("POST", "/api/auth/me/tokens"): auth.SIGNED,
    ("DELETE", "/api/auth/me/tokens/{token_id}"): auth.SIGNED,
    ("DELETE", "/api/auth/delegations/{delegation_id}"): auth.SIGNED,
    ("POST", "/api/auth/delegations"): auth.SIGNED,
})


class Role(BaseModel):
    id: str
    label: str


class ActionInfo(BaseModel):
    id: str
    label: str
    roles: list[str]
    independent: bool


class Me(BaseModel):
    mode: Literal["local", "accounts"]
    signed_in: bool
    needs_first_admin: bool
    name: str | None
    display: str | None
    roles: list[Role]
    scopes: list[str]
    can: list[str]          # actions this person holds somewhere (the app hides what they can't do)
    personas: list[str]     # the persona homes their roles open (evalgo-ux's View as keys), first is the default


# Role -> the persona home it opens (web/src/lib/persona.ts). Head of product is a domain
# owner for the whole org (PRODUCT_LENS.md: "Is Head of product a new persona? No").
PERSONAS = (("developer", "engineer"), ("domain_owner", "pm"), ("evaluator", "eval"), ("release_owner", "release"),
            ("platform_admin", "head_eng"), ("domain_owner", "head_product"), ("risk", "ciso"), ("auditor", "ciso"))


def _me(p: auth.Principal | None, conn) -> Me:
    needs = auth.MODE == "accounts" and auth.count_users(conn) == 0
    if p is None:
        return Me(mode=auth.MODE, signed_in=False, needs_first_admin=needs, name=None, display=None, roles=[],
                  scopes=[], can=[], personas=[])
    scopes = sorted({s for _, s in p.bindings} | {s for _, s, _ in p.delegated})
    can = sorted(a for a, (_, roles) in auth.ACTIONS.items()
                 if any(r in roles for r, _ in p.bindings) or any(d[0] == a for d in p.delegated))
    org_roles = {r for r, s in p.bindings if s == "org"}
    personas = [key for role, key in PERSONAS if role in p.roles and (key != "head_product" or role in org_roles)]
    return Me(mode=auth.MODE, signed_in=True, needs_first_admin=False, name=p.name, display=p.display,
              roles=[Role(id=r, label=auth.ROLES[r]) for r in p.roles], scopes=scopes, can=can,
              personas=list(dict.fromkeys(personas)))


@router.get("/auth/me")
def me(request: Request) -> Me:
    with db.connect() as conn:
        return _me(request.state.principal, conn)


class LoginIn(BaseModel):
    name: str = Field(max_length=40)
    password: str = Field(max_length=auth.MAX_PASSWORD)


def _set_cookie(response: Response, token: str) -> None:
    # __Host-: Secure, Path=/, no Domain (ASVS 5.0 3.3.1, 3.3.3). Browsers accept Secure on localhost.
    response.set_cookie(auth.COOKIE, token, max_age=auth.ABSOLUTE_S, path="/", secure=True, httponly=True,
                        samesite="strict")


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response) -> Me:
    if auth.MODE == "local":
        raise HTTPException(409, "Sign-in is off: this machine has one local operator.")
    with db.connect() as conn:
        name = body.name.strip().lower()
        try:
            token = auth.PROVIDERS["local"].authenticate(conn, {"name": name, "password": body.password})
        except auth.Denied as e:
            activity.record(conn, name or "anonymous", "auth.sign_in", outcome="denied", actor_kind="anonymous",
                         detail={"why": e.detail}, method="POST", path="/api/auth/login", status=e.status_code)
            raise
        auth.logout(conn, request.cookies.get(auth.COOKIE))     # a new session on every sign-in (ASVS 7.2.4)
        activity.record(conn, name, "auth.sign_in", method="POST", path="/api/auth/login", status=200)
        _set_cookie(response, token)
        return _me(auth.session_principal(conn, token), conn)


@router.post("/auth/logout")
def logout(request: Request, response: Response) -> Me:
    with db.connect() as conn:
        p = request.state.principal
        auth.logout(conn, request.cookies.get(auth.COOKIE))
        if p and p.kind == "account":
            activity.record(conn, p.name, "auth.sign_out")
    response.delete_cookie(auth.COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    with db.connect() as conn:
        return _me(None if auth.MODE == "accounts" else auth.LOCAL, conn)


class FirstAdminIn(BaseModel):
    name: str = Field(max_length=40)
    display: str = Field(max_length=80)
    password: str = Field(max_length=auth.MAX_PASSWORD)


@router.post("/auth/first-admin")
def first_admin(body: FirstAdminIn, response: Response) -> Me:
    """The first account, only while there are none (accounts mode). It gets head of engineering."""
    if auth.MODE != "accounts":
        raise HTTPException(409, "Sign-in is off: this machine has one local operator.")
    with db.connect() as conn:
        with conn.transaction():
            conn.execute("LOCK TABLE auth_users IN EXCLUSIVE MODE")
            if auth.count_users(conn):
                raise HTTPException(409, "An admin account already exists. Sign in.")
            try:
                auth.create_user(conn, body.name.strip().lower(), body.display, [("platform_admin", "org")], "first run",
                                 password=body.password)
            except ValueError as e:
                raise HTTPException(422, str(e)) from e
        activity.record(conn, body.name.strip().lower(), "access.first_admin", object_kind="account",
                     object_id=body.name.strip().lower())
        token = auth.login(conn, body.name.strip().lower(), body.password)
        _set_cookie(response, token)
        return _me(auth.session_principal(conn, token), conn)


class PasswordIn(BaseModel):
    current: str = Field(max_length=auth.MAX_PASSWORD)
    new: str = Field(max_length=auth.MAX_PASSWORD)


@router.put("/auth/me/password")
def change_password(body: PasswordIn, request: Request, response: Response) -> Me:
    p = request.state.principal
    if p.kind != "account":
        raise HTTPException(409, "Only an account has a password.")
    with db.connect() as conn:
        row = conn.execute("SELECT password FROM auth_users WHERE name = %s", (p.name,)).fetchone()
        if not auth.check_password(body.current, row[0] if row else None):
            raise HTTPException(403, "The current password is wrong.")
        try:
            auth.set_password(conn, p.name, body.new)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        token = auth.login(conn, p.name, body.new)
        _set_cookie(response, token)
        return _me(auth.session_principal(conn, token), conn)


# --- people and roles (head of engineering) ---------------------------------------------

class Binding(BaseModel):
    role: str
    scope: str = "org"


class Account(BaseModel):
    name: str
    display: str
    email: str | None
    disabled: bool
    created_at: float
    has_password: bool
    idp: str
    roles: list[Binding]


class AccessView(BaseModel):
    mode: Literal["local", "accounts"]
    accounts: list[Account]
    roles: list[Role]
    actions: list[ActionInfo]
    teams: list[dict]
    independent: list[str]
    independent_choices: list[str]
    delegations: list[dict]


@router.get("/auth/access")
def access(_: auth.Principal = Depends(auth.require("access.manage"))) -> AccessView:
    with db.connect() as conn:
        ind = auth.independent_actions(conn)
        return AccessView(mode=auth.MODE, accounts=[Account(**u) for u in auth.users(conn)],
                          roles=[Role(id=k, label=v) for k, v in auth.ROLES.items()],
                          actions=[ActionInfo(id=k, label=v[0], roles=list(v[1]), independent=k in ind)
                                   for k, v in auth.ACTIONS.items()],
                          teams=org.teams(conn), independent=sorted(ind),
                          independent_choices=sorted(auth.INDEPENDENT_CHOICES), delegations=auth.delegations(conn))


class AccountIn(BaseModel):
    name: str = Field(max_length=40)
    display: str = Field(max_length=80)
    email: str | None = Field(None, max_length=200)
    roles: list[Binding] = Field(default_factory=list, max_length=20)
    password: str | None = Field(None, max_length=auth.MAX_PASSWORD)


@router.post("/auth/accounts")
def add_account(body: AccountIn, p: auth.Principal = Depends(auth.require("access.manage"))) -> Account:
    with db.connect() as conn:
        try:
            auth.create_user(conn, body.name.strip().lower(), body.display, [(b.role, b.scope) for b in body.roles],
                             p.name, password=body.password, email=body.email)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return Account(**next(u for u in auth.users(conn) if u["name"] == body.name.strip().lower()))


class RolesIn(BaseModel):
    roles: list[Binding] = Field(max_length=20)


@router.put("/auth/accounts/{user}/roles")
def set_roles(user: str, body: RolesIn, p: auth.Principal = Depends(auth.require("access.manage"))) -> Account:
    with db.connect() as conn:
        if not conn.execute("SELECT 1 FROM auth_users WHERE name = %s", (user,)).fetchone():
            raise HTTPException(404, "No such account.")
        new = [(b.role, b.scope) for b in body.roles]
        if user == p.name and ("platform_admin", "org") not in new:
            others = conn.execute("SELECT count(*) FROM auth_bindings b JOIN auth_users u USING (name) WHERE b.role = "
                                  "'platform_admin' AND b.scope = 'org' AND NOT u.disabled AND b.name <> %s",
                                  (user,)).fetchone()[0]
            if not others:
                raise HTTPException(409, "You're the only head of engineering; give the role to someone else first.")
        try:
            auth.set_roles(conn, user, new)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return Account(**next(u for u in auth.users(conn) if u["name"] == user))


class DisabledIn(BaseModel):
    disabled: bool


@router.put("/auth/accounts/{user}/disabled")
def set_disabled(user: str, body: DisabledIn, p: auth.Principal = Depends(auth.require("access.manage"))) -> Account:
    if user == p.name and body.disabled:
        raise HTTPException(409, "You can't turn off your own account.")
    with db.connect() as conn:
        if not conn.execute("SELECT 1 FROM auth_users WHERE name = %s", (user,)).fetchone():
            raise HTTPException(404, "No such account.")
        auth.set_disabled(conn, user, body.disabled)
        return Account(**next(u for u in auth.users(conn) if u["name"] == user))


class ResetIn(BaseModel):
    password: str = Field(max_length=auth.MAX_PASSWORD)


@router.put("/auth/accounts/{user}/password")
def reset_password(user: str, body: ResetIn, _: auth.Principal = Depends(auth.require("access.manage"))) -> Account:
    with db.connect() as conn:
        if not conn.execute("SELECT 1 FROM auth_users WHERE name = %s", (user,)).fetchone():
            raise HTTPException(404, "No such account.")
        try:
            auth.set_password(conn, user, body.password)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return Account(**next(u for u in auth.users(conn) if u["name"] == user))


class IndependenceIn(BaseModel):
    actions: list[str] = Field(max_length=20)


@router.put("/auth/independence")
def set_independence(body: IndependenceIn, p: auth.Principal = Depends(auth.require("policy.independence"))) -> list[str]:
    with db.connect() as conn:
        try:
            return sorted(auth.set_independent(conn, body.actions, p.name))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e


# --- delegation (UX §12 "Delegate"; Arch §16 R3 delegated approvals) ---------------------

class DelegationIn(BaseModel):
    to: str = Field(max_length=40)
    action: str = Field(max_length=40)
    scope: str = Field("org", max_length=40)
    reason: str = Field(max_length=300)
    days: float = Field(gt=0, le=30)


@router.get("/auth/delegations")
def my_delegations(request: Request) -> list[dict]:
    with db.connect() as conn:
        p = request.state.principal
        return auth.delegations(conn, None if auth.allowed(p, "access.manage") else p.name)


@router.post("/auth/delegations")
def add_delegation(body: DelegationIn, request: Request) -> list[dict]:
    p = request.state.principal
    with db.connect() as conn:
        try:
            auth.delegate(conn, p, body.to, body.action, body.scope, body.reason, body.days)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return auth.delegations(conn, p.name)


@router.delete("/auth/delegations/{delegation_id}")
def end_delegation(delegation_id: int, request: Request) -> list[dict]:
    p = request.state.principal
    with db.connect() as conn:
        if not auth.revoke_delegation(conn, delegation_id, p):
            raise HTTPException(404, "No such delegation of yours.")
        return auth.delegations(conn, p.name)


# --- read-only API tokens (REST API for scripts, UX §13.4) -------------------------------

class TokenIn(BaseModel):
    label: str = Field(max_length=80)


class NewToken(BaseModel):
    token: str       # shown once
    label: str


@router.get("/auth/me/tokens")
def my_tokens(request: Request) -> list[dict]:
    p = request.state.principal
    with db.connect() as conn:
        rows = conn.execute("SELECT substr(token_hash, 1, 12), label, created_at, last_used, revoked_at FROM auth_tokens "
                            "WHERE name = %s ORDER BY created_at DESC", (p.name,)).fetchall()
    return [{"id": i, "label": lab, "created_at": c, "last_used": u, "revoked_at": r} for i, lab, c, u, r in rows]


@router.post("/auth/me/tokens")
def new_token(body: TokenIn, request: Request) -> NewToken:
    p = request.state.principal
    if p.kind != "account":
        raise HTTPException(409, "API tokens need accounts.")
    with db.connect() as conn:
        return NewToken(token=auth.new_api_token(conn, p.name, body.label), label=body.label)


@router.delete("/auth/me/tokens/{token_id}")
def revoke_token(token_id: str, request: Request) -> list[dict]:
    p = request.state.principal
    with db.connect() as conn:
        conn.execute("UPDATE auth_tokens SET revoked_at = %s WHERE name = %s AND substr(token_hash, 1, 12) = %s "
                     "AND revoked_at IS NULL", (time.time(), p.name, token_id))
    return my_tokens(request)


# --- teams and agent ownership (tenancy, Arch §16 R3) -------------------------------------

class TeamIn(BaseModel):
    id: str = Field(max_length=31)
    name: str = Field(max_length=60)


@router.get("/org/teams")
def list_teams() -> list[dict]:
    with db.connect() as conn:
        return org.teams(conn)


@router.post("/org/teams")
def add_team(body: TeamIn, p: auth.Principal = Depends(auth.require("access.manage"))) -> list[dict]:
    with db.connect() as conn:
        try:
            org.add_team(conn, body.id, body.name, p.name)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return org.teams(conn)


class AgentOrgIn(BaseModel):
    team: str | None = Field(None, max_length=31)
    owner: str | None = Field(None, max_length=40)
    risk_tier: Literal["high", "medium", "low"] | None = None


@router.put("/org/agents/{name}")
def set_agent_org(name: str, body: AgentOrgIn, p: auth.Principal = Depends(auth.require("access.manage"))) -> dict:
    with db.connect() as conn:
        try:
            return org.set_agent(conn, name, p.name, team=body.team, owner=body.owner, risk_tier=body.risk_tier)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
