"""Connect CI for GitHub, and its status (UX §8.3; decisions 008 and 008a).

Persona: platform lead and release owner. Job: "make sure no version of this agent can
ship without a GO, and show me the proof." The app stores which repository and App an
agent uses (nothing secret); the gate service, which alone holds the App's key, reads
GitHub and records what it found. Every step's state here comes from those findings.
"""

import time
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from evalgo import store
from evalgo.github_gate import CHECK
from evalgo.web import views as v
from evalgo.web.api import CiGate, check_token

router = APIRouter(prefix="/api")

# What the owner ticks when creating the App (008a §2). Nothing else is writable.
APP_PERMISSIONS = ["Checks: Read and write", "Contents: Read-only", "Pull requests: Read-only",
                   "Administration: Read-only (to read who may bypass the branch rule)"]


class GithubConnectionIn(BaseModel):
    repo: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", max_length=200)
    branch: str = Field(default="main", min_length=1, max_length=200, pattern=r"^[^\s~^:?*\[\\]+$")
    app_id: int = Field(gt=0)


class Connection(BaseModel):
    repo: str
    branch: str
    app_id: int


class Proof(BaseModel):
    pr: int
    at: float


class GatePost(BaseModel):
    pr: int
    conclusion: Literal["success", "failure"]
    reason: str
    head_sha: str
    at: float


class CiStep(BaseModel):
    n: int
    title: str
    status: Literal["done", "todo"]
    detail: str


class CiView(BaseModel):
    agent: str
    check_name: str
    connection: Connection | None
    gate: CiGate
    checked_at: float | None
    problems: list[str]
    proof: Proof | None
    posts: list[GatePost]
    steps: list[CiStep]
    app_permissions: list[str]


def _steps(link, gs, posts: list) -> list[CiStep]:
    d = gs[1] if gs else {}
    reached = bool(gs) and gs[0] != "Can't check"
    rule_issues = d.get("rule_issues")
    rows = [
        ("Create EvalGo's GitHub App and install it on the agent's repository", bool(link) and reached,
         "In GitHub: Settings → Developer settings → GitHub Apps → New. Untick the webhook. Permissions: "
         + "; ".join(APP_PERMISSIONS) + ". Install it on this one repository."),
        ("Give EvalGo its key, the repository and the App ID", bool(link) and reached,
         "Save the App's private key as deploy/secrets/github-app.pem (it never enters the app or the database), "
         "then fill in the form." + (f" EvalGo can't reach GitHub yet: {d.get('plain')}" if link and not reached and d else "")),
        ("Open a pull request so EvalGo posts its first check", bool(posts),
         f"EvalGo checks open pull requests every minute and posts “{CHECK}”."),
        ("Require EvalGo's check on the branch", reached and rule_issues == [],
         f"Add a branch rule (ruleset) that requires “{CHECK}” with EvalGo's App as its source, and requires branches "
         "to be up to date." + (f" Still missing: {'; '.join(rule_issues)}." if rule_issues else "")),
        ("Prove it blocks", bool(d.get("proof")),
         "Open a pull request EvalGo hasn't approved (any small change). EvalGo records the proof when GitHub shows it as "
         "blocked. Close it without merging."),
    ]
    return [CiStep(n=i + 1, title=t, status="done" if ok else "todo", detail=det) for i, (t, ok, det) in enumerate(rows)]


@router.get("/agents/{name}/ci")
def ci_view(name: str) -> CiView:
    with store.connect() as conn:
        if not conn.execute("SELECT 1 FROM agents WHERE name = %s", (name,)).fetchone():
            raise HTTPException(404, f"There's no agent called “{name}”.")
        link = conn.execute("SELECT repo, branch, app_id FROM ci_connections WHERE agent = %s", (name,)).fetchone()
        gs = conn.execute("SELECT status, detail, checked_at FROM gate_status WHERE agent = %s", (name,)).fetchone()
        posts = conn.execute("SELECT pr, conclusion, reason, head_sha, posted_at FROM gate_posts WHERE agent = %s "
                             "ORDER BY posted_at DESC LIMIT 10", (name,)).fetchall()
        gate = v.ci_gate(conn, name)
    d = gs[1] if gs else {}
    return CiView(
        agent=name, check_name=CHECK,
        connection=Connection(repo=link[0], branch=link[1], app_id=link[2]) if link else None,
        gate=CiGate(**gate), checked_at=gs[2] if gs else None, problems=d.get("problems") or [],
        proof=Proof(**d["proof"]) if d.get("proof") else None,
        posts=[GatePost(pr=p, conclusion=c, reason=r, head_sha=h, at=at) for p, c, r, h, at in posts],
        steps=_steps(link, gs, posts), app_permissions=APP_PERMISSIONS)


@router.put("/agents/{name}/ci/github")
def connect_github(name: str, body: GithubConnectionIn, x_evalgo_token: str = Header(default="")) -> CiView:
    """Save which repository and App this agent's gate uses. Nothing secret is sent or stored."""
    check_token(x_evalgo_token)
    with store.connect() as conn:
        if not conn.execute("SELECT 1 FROM agents WHERE name = %s", (name,)).fetchone():
            raise HTTPException(404, f"There's no agent called “{name}”.")
        conn.execute("INSERT INTO ci_connections VALUES (%s, 'github', %s, %s, %s, %s) ON CONFLICT (agent) DO UPDATE "
                     "SET repo = EXCLUDED.repo, branch = EXCLUDED.branch, app_id = EXCLUDED.app_id",
                     (name, body.repo, body.branch, body.app_id, time.time()))
        conn.execute("DELETE FROM gate_status WHERE agent = %s", (name,))   # old findings were for another setup
    return ci_view(name)


@router.delete("/agents/{name}/ci")
def disconnect(name: str, x_evalgo_token: str = Header(default="")) -> CiView:
    """Stop checking this agent's repository. The App stays on GitHub until the owner removes it."""
    check_token(x_evalgo_token)
    with store.connect() as conn:
        conn.execute("DELETE FROM ci_connections WHERE agent = %s", (name,))
        conn.execute("DELETE FROM gate_status WHERE agent = %s", (name,))
    return ci_view(name)
