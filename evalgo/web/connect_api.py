"""Connect agent, the app's side (UX §5.1; Step 2d; O24).

Persona: developer. Job: "connect my agent so EvalGo can evaluate it, without writing
EvalGo code." The developer gives the repository's path (suggestions come from
~/Documents/Code). The app sees the home folder read-only with secret folders masked, packs
the repository's last commit into a git bundle in the shared folder (only committed files
are read), and queues a "connect" job. The harness does the rest (evalgo/connect.py).
A GitHub link skips the bundle: the harness clones it.
"""

import os
import subprocess
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from evalgo import jobs
from evalgo.connect import BUNDLES, Invalid, validate
from evalgo.web.api import OPERATOR, check_token
from evalgo.web.jobs_api import JobOut, _out, registry

router = APIRouter(prefix="/api")
HOST = Path(os.environ.get("EVALGO_HOST_ROOT", "/host"))            # the home folder, read-only
HOST_HOME = os.environ.get("EVALGO_HOST_HOME", str(Path.home()))      # its real path on this machine
SUGGEST = os.environ.get("EVALGO_SUGGEST", "Documents/Code")          # where to look for repositories
MASKED = (".ssh", ".config", ".docker", ".claude", "Library", "Documents/Code/Credentials")
GIT = ["git", "-c", "safe.directory=*"]


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([*GIT, "-C", str(repo), *args], capture_output=True, text=True, timeout=60)


def to_container(path: str) -> Path:
    """A path on this machine, as the app sees it. Only inside the home folder, never a secret folder."""
    home = HOST_HOME.rstrip("/")
    raw = (path or "").strip()
    if raw.startswith("~/"):
        raw = home + raw[1:]
    if not raw.startswith(home + "/") or ".." in Path(raw).parts or "\0" in raw:
        raise HTTPException(422, f"give the full path of a folder inside {home}")
    rel = raw[len(home) + 1:].rstrip("/")
    if any(rel == m or rel.startswith(m + "/") for m in MASKED):
        raise HTTPException(422, "EvalGo doesn't read that folder: it can hold secrets")
    return HOST / rel


class LocalRepo(BaseModel):
    path: str
    folder: str
    last_commit: str | None
    committed_at: float | None
    has_dockerfile: bool
    uncommitted_changes: bool
    connected_as: str | None


class SourcesOut(BaseModel):
    home: str
    suggestions: list[LocalRepo]


def _describe(repo: Path, host_path: str, connected: dict) -> LocalRepo:
    log = _git(repo, "log", "-1", "--format=%s|%ct")
    subject, _, at = log.stdout.strip().rpartition("|") if log.returncode == 0 else ("", "", "")
    return LocalRepo(path=host_path, folder=repo.name, last_commit=subject or None,
                     committed_at=float(at) if at else None,
                     has_dockerfile=_git(repo, "cat-file", "-e", "HEAD:Dockerfile").returncode == 0,
                     uncommitted_changes=bool(_git(repo, "status", "--porcelain").stdout.strip()),
                     connected_as=connected.get(host_path))


def _connected() -> dict:
    return {(a.extra.get("connected") or {}).get("source", {}).get("origin"): n for n, a in registry_profiles().items()}


@router.get("/connect/sources")
def sources() -> SourcesOut:
    """Git repositories in ~/Documents/Code, as suggestions; any other path can be typed."""
    base, connected, out = HOST / SUGGEST, _connected(), []
    for d in sorted(base.iterdir()) if base.is_dir() else []:
        rel = d.relative_to(HOST).as_posix()
        if (d / ".git").exists() and not any(rel == m or rel.startswith(m + "/") for m in MASKED):
            out.append(_describe(d, f"{HOST_HOME.rstrip('/')}/{rel}", connected))
    return SourcesOut(home=HOST_HOME, suggestions=out[:100])


class RepoCheck(BaseModel):
    ok: bool
    reason: str | None
    repo: LocalRepo | None


@router.get("/connect/path")
def check_path(path: str) -> RepoCheck:
    """What EvalGo sees at a path someone typed: is it a repository it can connect?"""
    try:
        repo = to_container(path)
    except HTTPException as e:
        return RepoCheck(ok=False, reason=e.detail, repo=None)
    if not repo.is_dir():
        return RepoCheck(ok=False, reason="there's no folder at that path", repo=None)
    if not (repo / ".git").exists():
        return RepoCheck(ok=False, reason="that folder isn't a git repository (EvalGo connects its last commit)", repo=None)
    info = _describe(repo, path.strip().rstrip("/"), _connected())
    return RepoCheck(ok=info.last_commit is not None, reason=None if info.last_commit else "the repository has no commits yet", repo=info)


def registry_profiles():
    from evalgo.agents import refresh
    return {n: a for n, a in refresh().items() if a.extra.get("connected")}


class Chat(BaseModel):
    path: str = "/chat"
    message_field: str = "message"
    reply_field: str = "reply"
    session_field: str | None = "conversation_id"


class StateDb(BaseModel):
    env: str = "DB_PATH"
    file: str = "app.db"


class ConnectIn(BaseModel):
    name: str = Field(description="lowercase letters, digits and dashes")
    title: str
    source: Literal["local", "github"]
    path: str | None = None            # the repository's full path on this machine (local)
    url: str | None = None             # https://github.com/owner/repo (github)
    port: int = 8000
    health: str | None = "/health"
    chat: Chat = Chat()
    user_header: str | None = None
    state_db: StateDb | None = StateDb()
    env: dict[str, str] = {}


def spec_from_profile(p: dict, source: dict) -> dict:
    """The settings an agent was connected with, read back from its registry profile."""
    http, msg = p["http"], p["http"]["message"]
    return {"name": p["name"], "title": p["title"], "source": source, "port": p["port"], "health": http.get("health"),
            "chat": {"path": msg["path"], "message_field": next(k for k, x in msg["body"].items() if x == "{message}"),
                     "reply_field": msg["reply"], "session_field": msg.get("session")},
            "user_header": next((k for k, x in (http.get("headers") or {}).items() if x == "{user}"), None),
            "state_db": p.get("state_db"), "env": p.get("settings") or {}}


def recheck_request(name: str) -> dict | None:
    """Re-check after the team merged a change (journey steps 3 and 5). For an agent connected from
    its own repository, a connect job that reads the newer commit, rebuilds and checks it; None when
    the local repository's last commit is the one already checked (a plain verify is enough).
    Found by the new-agent acceptance test (16 Nov): Re-check kept verifying the commit from connect time."""
    agent = registry_profiles().get(name)
    p = agent.extra["connected"] if agent else {}
    src = p.get("source") or {}
    if src.get("kind") == "GitHub" and src.get("origin"):
        source = {"kind": "github", "url": src["origin"]}          # the harness clones it again
    elif src.get("kind") == "local repository" and src.get("origin"):
        repo = to_container(src["origin"])
        head = _git(repo, "rev-parse", "HEAD^{commit}")
        if head.returncode != 0 or head.stdout.strip() == p.get("commit"):
            return None
        bundle = BUNDLES / f"{name}.bundle"
        made = _git(repo, "bundle", "create", str(bundle), "HEAD")
        if made.returncode != 0:
            raise HTTPException(422, f"couldn't read the repository's last commit: {made.stderr.strip()[-200:]}")
        source = {"kind": "bundle", "file": bundle.name, "origin": src["origin"]}
    else:
        return None
    try:
        spec = validate(spec_from_profile(p, source))
    except Invalid as e:
        raise HTTPException(422, str(e)) from e
    return {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "connect", "agent": name, "connect": spec,
            "requested_by": OPERATOR, "requested_at": time.time()}


@router.post("/connect")
def connect(body: ConnectIn, x_evalgo_token: str | None = Header(None)) -> JobOut:
    """Queue the connection. Nothing in the repository is changed."""
    check_token(x_evalgo_token)
    if body.name in registry() and body.name not in registry_profiles():
        raise HTTPException(422, f"“{body.name}” is already an agent EvalGo runs; choose another name")
    if body.source == "local":
        repo = to_container(body.path or "")
        if not (repo / ".git").exists():
            raise HTTPException(422, "that path isn't a git repository")
        BUNDLES.mkdir(parents=True, exist_ok=True)
        bundle = BUNDLES / f"{body.name}.bundle"
        made = _git(repo, "bundle", "create", str(bundle), "HEAD")
        if made.returncode != 0:
            raise HTTPException(422, f"couldn't read the repository's last commit: {made.stderr.strip()[-200:]}")
        source = {"kind": "bundle", "file": bundle.name, "origin": (body.path or "").strip().rstrip("/")}
    else:
        source = {"kind": "github", "url": body.url or ""}
    spec = {"name": body.name, "title": body.title, "source": source, "port": body.port, "health": body.health,
            "chat": body.chat.model_dump(), "user_header": body.user_header,
            "state_db": body.state_db.model_dump() if body.state_db else None, "env": body.env}
    try:
        spec = validate(spec)
    except Invalid as e:
        raise HTTPException(422, str(e)) from e
    req = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "connect", "agent": body.name, "connect": spec,
           "requested_by": OPERATOR, "requested_at": time.time()}
    try:
        jobs.check(req, registry())
    except jobs.Refused as e:
        raise HTTPException(422, str(e)) from e
    jobs.enqueue(req)
    return _out(jobs.read(req["id"]))
