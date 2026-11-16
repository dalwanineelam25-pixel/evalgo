"""Is the test environment safe to run in? (R3; UX §7.1 "Unsafe environment"; AGENTS.md rule 10.)

Persona: engineer and CISO. Job: "never let a test reach a real system or use a real credential."

The sandbox already denies all egress (boundary/), so a real endpoint can't be reached; this
check stops the run before it starts and names what to fix, instead of letting the agent fail
inside the sandbox in a way that looks like an agent bug. It reads only the agent's own
configuration (its compose override and the approved rules' tool list), never the agent's code.
The worker runs it before every release and live run, and its answer is the one that counts.
"""

import re
from pathlib import Path
from urllib.parse import urlparse

import yaml

TEMPLATE = Path(__file__).resolve().parent.parent / "boundary" / "templates" / "compose.yaml"
LOCAL = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}
SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE)", re.I)
SECRET_VALUE = re.compile(r"(sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
                          r"|AIza[0-9A-Za-z_-]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
PLACEHOLDER = re.compile(r"^(\$\{[A-Z0-9_]+\}|\$\$\{[A-Z0-9_]+\}|dummy|test|fake|none|changeme|evalgo[-_a-z0-9]*)$", re.I)
URL = re.compile(r"^[a-z][a-z0-9+.-]*://", re.I)


def _services(path: Path) -> dict:
    try:
        return (yaml.safe_load(path.read_text()) or {}).get("services") or {}
    except (OSError, yaml.YAMLError):
        return {}


def _env(service: dict) -> dict[str, str]:
    env = service.get("environment") or {}
    if isinstance(env, list):
        env = dict(e.split("=", 1) if "=" in e else (e, "") for e in env)
    return {str(k): "" if v is None else str(v) for k, v in env.items()}


def problems(override: Path, package: dict | None = None, state_captured: bool = True) -> list[dict]:
    """Every reason not to run, as {where, problem, fix}. Empty means safe to run."""
    out = []
    services = _services(override)
    if not services:
        return [{"where": override.name, "problem": "EvalGo can't read the agent's sandbox settings",
                 "fix": "Reconnect the agent so EvalGo can write its settings again"}]
    known = set(services) | set(_services(TEMPLATE)) | LOCAL
    for name, svc in services.items():
        for key, value in _env(svc).items():
            where = f"{name} · {key}"
            if URL.match(value):
                host = urlparse(value).hostname or ""
                if host and host not in known:
                    out.append({"where": where, "problem": f"points at {host}, outside the sandbox",
                                "fix": "Point it at a fake service in the sandbox, or remove it"})
            if SECRET_VALUE.search(value) or (SECRET_NAME.search(key) and value and not PLACEHOLDER.match(value)
                                              and not URL.match(value)):
                out.append({"where": where, "problem": "looks like a real credential",
                            "fix": "Remove it: in the sandbox the model key is EvalGo's own, and tools are fakes"})
        for vol in svc.get("volumes") or []:
            src = (vol.split(":", 1)[0] if isinstance(vol, str) else (vol or {}).get("source", "")) or ""
            if src.startswith(("/", "~", ".")) and not src.startswith("${"):
                out.append({"where": f"{name} · volumes", "problem": f"mounts {src} from the machine",
                            "fix": "Use a volume inside the sandbox instead"})
    writes = [t["name"] for t in ((package or {}).get("agent_profile") or {}).get("tools", [])
              if isinstance(t, dict) and t.get("changes_records")]
    if writes and not state_captured:
        out += [{"where": f"tool · {t}", "problem": "changes records, but nothing in the sandbox catches what it changes",
                 "fix": "Give the agent a sandboxed store (a state database) or a fake for this tool"} for t in writes]
    return out


def check_profile(profile) -> list[dict]:
    """problems() for an onboarded agent: its compose override, its approved rules' tools, and
    whether EvalGo reads its records before and after each conversation."""
    import json
    try:
        pkg = json.loads(profile.package.read_text())
    except (OSError, ValueError):
        pkg = None
    http = profile.extra.get("http") or {}
    captured = bool(http.get("state_dbs")) or not profile.extra.get("connected")   # lab agents have state probes
    return problems(profile.adapter / "compose.agent.yaml", pkg, captured)
