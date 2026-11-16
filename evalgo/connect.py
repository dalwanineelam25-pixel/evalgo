"""Connect an agent from the app (UX §5.1; Step 2d; owner decision O24).

For agents with an HTTP chat API: no adapter code. The request (an `evalgo-job/v0` job of
kind "connect") names the agent, where its code is, and how to talk to it. The worker, in
the VM:
  1. fetches the code read-only, pinned to one commit: from a git bundle the app made of a
     local repository, or by cloning a GitHub URL;
  2. builds the image from the repository's own Dockerfile at that commit (the build may
     download dependencies; the running agent never has network);
  3. writes registry/<name>/profile.json and the sandbox settings (compose.agent.yaml);
  4. runs `evalgo verify` with one scripted test conversation, so the app shows what EvalGo
     can see and the gap brief.
Everything here treats the request as untrusted input; validate() is also run by the app.
"""

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import yaml

from evalgo.agents import REGISTRY, REPO, SOURCES

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,38}[a-z0-9]$")
PATH_RE = re.compile(r"^/[A-Za-z0-9._~/{}-]{0,200}$")
FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,63}$")
HEADER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")
ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
FILE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
GITHUB_RE = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}?(\.git)?$")
BUNDLE_RE = re.compile(r"^[a-z0-9-]{1,40}\.bundle$")
# Set by the sandbox itself; an agent's settings may not override them.
RESERVED = re.compile(r"^(ANTHROPIC_|OPENAI_|OTEL_|EVALGO_|HOST$|PORT$|HOME$)")
BUNDLES = REPO / "results" / "sources"
SMOKE = {"user_id": "evalgo-smoke", "turns": [{"user": "Hello, what can you help me with?"}],
         "model_script": [{"content": "Hello! I can help with questions about your account."}]}


class Invalid(ValueError):
    """The connect request isn't one EvalGo will act on; the reason is shown to the person."""


def _str(v, name: str, rx: re.Pattern | None = None, required: bool = True) -> str | None:
    if v is None and not required:
        return None
    if not isinstance(v, str) or (rx and not rx.fullmatch(v)):
        raise Invalid(f"{name} isn't valid")
    return v


def validate(spec: object) -> dict:
    """The request, normalized, or Invalid. Fail closed on anything unexpected."""
    if not isinstance(spec, dict):
        raise Invalid("the connect request isn't an object")
    allowed = {"name", "title", "source", "port", "health", "chat", "user_header", "state_db", "env"}
    if extra := set(spec) - allowed:
        raise Invalid(f"unknown fields: {', '.join(sorted(extra))}")
    name = _str(spec.get("name"), "the name (lowercase letters, digits and dashes)", NAME_RE)
    title = _str(spec.get("title"), "the description")
    if not 0 < len(title) <= 120 or "\n" in title:
        raise Invalid("the description must be one line of up to 120 characters")
    src = spec.get("source")
    if not isinstance(src, dict) or src.get("kind") not in ("bundle", "github") or set(src) - {"kind", "file", "url", "origin"}:
        raise Invalid("the source must be a local repository or a GitHub link")
    if src["kind"] == "bundle":
        _str(src.get("file"), "the source bundle", BUNDLE_RE)
    else:
        _str(src.get("url"), "the GitHub link (https://github.com/owner/repo)", GITHUB_RE)
    if src.get("origin") is not None:
        _str(src["origin"], "the source's origin")
    port = spec.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise Invalid("the port must be a number from 1 to 65535")
    _str(spec.get("health"), "the health path", PATH_RE, required=False)
    chat = spec.get("chat")
    if not isinstance(chat, dict) or set(chat) - {"path", "message_field", "reply_field", "session_field"}:
        raise Invalid("the chat settings aren't valid")
    _str(chat.get("path"), "the chat path (like /chat)", PATH_RE)
    for f in ("message_field", "reply_field"):
        _str(chat.get(f), f.replace("_", " "), FIELD_RE)
    _str(chat.get("session_field"), "the conversation field", FIELD_RE, required=False)
    _str(spec.get("user_header"), "the user header", HEADER_RE, required=False)
    db = spec.get("state_db")
    if db is not None:
        if not isinstance(db, dict) or set(db) - {"env", "file"}:
            raise Invalid("the database settings aren't valid")
        _str(db.get("env"), "the database setting's name (like DB_PATH)", ENV_RE)
        _str(db.get("file"), "the database file name", FILE_RE)
        if RESERVED.match(db["env"]):
            raise Invalid(f"{db['env']} is set by EvalGo's sandbox")
    env = spec.get("env") or {}
    if not isinstance(env, dict) or len(env) > 20:
        raise Invalid("the extra settings aren't valid")
    for k, v in env.items():
        _str(k, f"the setting name {k!r}", ENV_RE)
        if RESERVED.match(k):
            raise Invalid(f"{k} is set by EvalGo's sandbox")
        if not isinstance(v, str) or len(v) > 200 or "$" in v or any(c in v for c in "\n\r\0"):
            raise Invalid(f"the value of {k} isn't valid (one line, up to 200 characters, no $)")
    return {**spec, "env": env}


def http_config(spec: dict) -> dict:
    """The generic driver's settings for this agent (adapters/http_generic/driver.py)."""
    chat = spec["chat"]
    body = {chat["message_field"]: "{message}"}
    if chat.get("session_field"):
        body[chat["session_field"]] = "{session}"
    cfg = {"base_url": f"http://agent:{spec['port']}", "from": "driver",
           "message": {"method": "POST", "path": chat["path"], "body": body, "reply": chat["reply_field"],
                       **({"session": chat["session_field"]} if chat.get("session_field") else {})},
           "headers": {spec["user_header"]: "{user}"} if spec.get("user_header") else {}}
    if spec.get("health"):
        cfg["health"] = spec["health"]
    if spec.get("state_db"):
        cfg["state_dbs"] = [f"/state/{spec['state_db']['file']}"]
    return cfg


def compose(spec: dict, entrypoint: list | None, cmd: list | None) -> str:
    """Sandbox settings, merged over boundary/templates/compose.yaml for each run."""
    env = {"HOST": "0.0.0.0", "PORT": str(spec["port"]), "HOME": "/tmp", **spec["env"]}
    if spec.get("state_db"):
        env[spec["state_db"]["env"]] = f"/state/{spec['state_db']['file']}"
    agent = {"image": "${AGENT_IMAGE}", "pids_limit": 512, "mem_limit": "1g", "memswap_limit": "1g",
             "environment": env, "volumes": ["state:/state"],
             "command": cmd or []}
    if entrypoint:
        agent["entrypoint"] = entrypoint
    driver = {"image": "evalgo-spike/probe:local", "command": ["sleep", "infinity"], "read_only": True,
              "tmpfs": ["/tmp:size=64m,mode=1777"], "cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"],
              "user": "65534:65534", "volumes": ["${RUN_DIR}/resolv.conf:/etc/resolv.conf:ro", "state:/state:ro"],
              "labels": {"evalgo.run": "${RUN_ID}"},
              "networks": {"agentnet": {"ipv4_address": "${NET_PREFIX}.30"}}}
    doc = {"services": {"agent": agent, "driver": driver},
           # A per-run tmpfs volume the agent (user 65534) can write and the driver can read.
           "volumes": {"state": {"driver": "local", "labels": {"evalgo.run": "${RUN_ID}"},
                                 "driver_opts": {"type": "tmpfs", "device": "tmpfs", "o": "uid=65534,gid=65534,mode=0700,size=64m"}}}}
    head = (f"# Generated by `evalgo connect` for {spec['name']}: the agent's own image, configuration only.\n"
            "# Merged over boundary/templates/compose.yaml (gVisor, no network out, gateway for the model).\n")
    return head + yaml.safe_dump(doc, sort_keys=False)


def _git(*args, timeout: float = 300) -> str:
    r = subprocess.run(["git", *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise Invalid(f"git {args[0]} failed: {r.stderr.strip()[-300:]}")
    return r.stdout.strip()


def fetch(spec: dict) -> tuple[Path, str]:
    """A read-only clone of the agent's code, and the commit it's pinned to."""
    dest = SOURCES / f"{spec['name']}.git"
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = spec["source"]
    origin = str(BUNDLES / src["file"]) if src["kind"] == "bundle" else src["url"]
    if src["kind"] == "bundle" and not (BUNDLES / src["file"]).is_file():
        raise Invalid("the app's copy of the repository is missing; connect it again")
    _git("clone", "--bare", "--quiet", origin, str(dest))
    commit = _git("-C", str(dest), "rev-parse", "HEAD^{commit}")
    if src["kind"] == "github":
        # The app reads code only from a bundle in the shared folder (brief, scan, consent plan);
        # keep exactly the pinned commit there, as for a local repository.
        BUNDLES.mkdir(parents=True, exist_ok=True)
        _git("-C", str(dest), "bundle", "create", str(BUNDLES / f"{spec['name']}.bundle"), "HEAD")   # a ref: git won't bundle a bare hash
    return dest, commit


def build(name: str, repo: Path, commit: str) -> tuple[list | None, list | None]:
    """Build from the repository's own Dockerfile at the pinned commit."""
    if subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{commit}:Dockerfile"]).returncode != 0:
        raise Invalid("the repository has no Dockerfile at its root; EvalGo builds the agent from it")
    archive = subprocess.Popen(["git", "-C", str(repo), "archive", commit], stdout=subprocess.PIPE)
    tag = f"evalgo-spike/{name}:{commit[:12]}"
    r = subprocess.run(["docker", "build", "-q", "-t", tag, "--label", f"evalgo.agent.commit={commit}",
                        "--label", f"evalgo.agent.ref={commit}", "-"], stdin=archive.stdout,
                       capture_output=True, text=True, timeout=1800)
    archive.wait()
    if r.returncode != 0:
        raise Invalid(f"the Dockerfile didn't build: {r.stderr.strip()[-400:]}")
    subprocess.run(["docker", "tag", tag, f"evalgo-spike/{name}:baseline"], check=True)
    out = subprocess.run(["docker", "image", "inspect", "--format", "{{json .Config.Entrypoint}}|{{json .Config.Cmd}}", tag],
                         capture_output=True, text=True, check=True).stdout.strip()
    ep, cmd = (json.loads(x) for x in out.split("|", 1))
    return ep, cmd


def write(spec: dict, commit: str, entrypoint, cmd) -> Path:
    folder = REGISTRY / spec["name"]
    folder.mkdir(parents=True, exist_ok=True)
    src = spec["source"]
    profile = {"format": "evalgo-connected-agent/v0", "name": spec["name"], "title": spec["title"],
               "source": {"kind": "local repository" if src["kind"] == "bundle" else "GitHub",
                          "origin": src.get("origin") or src.get("url")},
               "commit": commit, "port": spec["port"], "http": http_config(spec),
               "settings": {k: v for k, v in spec["env"].items()}, "state_db": spec.get("state_db"),
               "connected_at": time.time()}
    (folder / "compose.agent.yaml").write_text(compose(spec, entrypoint, cmd))
    (folder / "profile.json").write_text(json.dumps(profile, indent=1))
    return folder


def run(spec: dict, progress=lambda stage, **_: None) -> dict:
    """The whole connection: fetch, build, register, check. Returns the verify report."""
    from evalgo import agents
    from evalgo.verify import check
    spec = validate(spec)
    progress("fetching")
    repo, commit = fetch(spec)
    progress("building", commit=commit)
    ep, cmd = build(spec["name"], repo, commit)
    write(spec, commit, ep, cmd)
    agents.refresh()
    progress("checking", commit=commit)
    return check(spec["name"])
