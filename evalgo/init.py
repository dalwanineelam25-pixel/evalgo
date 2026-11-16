"""evalgo init: the local-first start (UX §5 "Local-first path"; Arch §13.0 step 1; tracker C8).

Persona: engineer. Job: "start integrating my agent from my own checkout, with my own coding
assistant, without an account".

Run by the developer, in their own checkout. It writes two kinds of file, both new and both
for the developer to review and commit themselves:
  evalgo.yaml                                   a skeleton drafted from the code (static scan)
  .claude/skills/evalgo-integrate/SKILL.md      the skill, for Claude Code and/or
  .cursor/skills/evalgo-integrate/SKILL.md      Cursor (both read Agent Skills folders)

It never overwrites a file, never follows a symlink out of the folder, and never runs git:
nothing is staged, committed or pushed (AGENTS.md rule 9; decision 008a).
"""

import re
from pathlib import Path

import yaml

from evalgo.scan import scan

REPO = Path(__file__).resolve().parent.parent
SKILL = REPO / "skills" / "evalgo-integrate" / "SKILL.md"
TARGETS = {"claude-code": ".claude/skills/evalgo-integrate/SKILL.md", "cursor": ".cursor/skills/evalgo-integrate/SKILL.md"}
PROVIDERS = {"Anthropic": "anthropic", "OpenAI": "openai", "Google": "google", "Azure AI": "azure", "AWS (Bedrock?)": "aws-bedrock"}


class Refused(ValueError):
    pass


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    s = re.sub(r"-{2,}", "-", s)
    return (s if re.match(r"^[a-z]", s) else f"agent-{s}")[:63].rstrip("-") or "my-agent"


def _prompt_ref(p: dict) -> str:
    """A prompt as the schema names it: its file, or file#symbol for a prompt kept in a constant."""
    return p["name"] if p["name"] == p["at"]["file"] else f"{p['at']['file']}#{p['name']}"


def skeleton(root: Path) -> tuple[str, dict]:
    """evalgo.yaml drafted from a static scan of root, as text with review comments, and the
    scan it came from. Every value is a guess from code: the developer checks each line."""
    g = scan(root)
    provider = next((PROVIDERS.get(m["provider"], m["provider"].lower()) for m in g["model_clients"]), "TODO")
    chat = next((e for e in g["entry_points"] if e["method"] in ("POST", "ANY") and re.search(r"chat|message|conversation", e["path"])), None)
    health = next((e["path"] for e in g["entry_points"] if "health" in e["path"]), None)
    db_settings = [c["name"] for c in g["config"] if re.search(r"(DB|DATABASE|DSN|SQLITE)", c["name"])]
    tools = []
    for t in g["tools"]:
        entry = {"name": t["name"], "changes_records": t["changes_records"] if t["changes_records"] is not None else True}
        if t["changes_records"] and db_settings:
            entry["stores"] = ["main_db"]
        tools.append(entry)
    doc = {
        "spec": "evalgo-integration-spec/v0.1",
        "agent_id": _slug(root.resolve().name),
        "owner": "TODO",
        "model": {"provider": provider, "name": "TODO"},
        "prompts": [_prompt_ref(p) for p in g["prompts"]][:5],
        "interface": {"kind": "http-chat", "health": health or "/health", "path": chat["path"] if chat else "/chat",
                      "message_field": "message", "reply_field": "reply", "session_field": "conversation_id"},
        "stores": [{"name": "main_db", "kind": "sqlite", "location": db_settings[0], "tables": [s["table"] for s in g["stores"]][:20]}]
                  if db_settings else [],
        "tools": tools or [{"name": "TODO", "changes_records": False}],
        "events": [{"name": e["name"], "when": "TODO"} for e in g["events"]],
        "telemetry": {"traces": "OTLP over HTTP to OTEL_EXPORTER_OTLP_ENDPOINT; off when unset",
                      "redaction": "TODO: what is hashed or left out of spans"},
    }
    notes = [f"# {t['name']}: changes_records is a guess ({t['changes_records_why']})" for t in g["tools"]
             if t["changes_records"] is None or "name starts" in t["changes_records_why"]]
    head = ("# EvalGo agent manifest (Integration Spec v0.1, S6), drafted by `evalgo init` from the code.\n"
            "# Every value is a guess: check each line, fill in each TODO, then run /evalgo-integrate in your\n"
            "# coding assistant and `evalgo verify`. EvalGo reads this file; your agent never needs to.\n")
    if not g["events"]:
        notes.append("# events: none found in the code. Add one per business outcome (S2), e.g. refund_issued.")
    return head + ("\n".join(notes) + "\n" if notes else "") + yaml.safe_dump(doc, sort_keys=False, width=110), g


def _inside(root: Path, rel: str) -> Path:
    """The target path, refusing anything that would resolve outside root (symlinks, ..)."""
    target = root / rel
    real_root = root.resolve()
    probe = target
    while not probe.exists() and probe != root:
        probe = probe.parent
    if not probe.resolve().is_relative_to(real_root):
        raise Refused(f"{rel} would be written outside {root} (a symlink?); nothing was written")
    return target


def init(root: Path, assistants: tuple[str, ...] = ("claude-code",), dry_run: bool = False) -> list[dict]:
    """What init wrote or kept, file by file. Nothing that exists is changed."""
    root = Path(root)
    if not root.is_dir():
        raise Refused(f"{root} isn't a folder")
    if unknown := set(assistants) - set(TARGETS):
        raise Refused(f"unknown assistant: {', '.join(sorted(unknown))} (use claude-code or cursor)")
    plan = [("evalgo.yaml", lambda: skeleton(root)[0])]
    skill = SKILL.read_text()
    plan += [(TARGETS[a], lambda: skill) for a in assistants]
    targets = [(rel, _inside(root, rel), make) for rel, make in plan]   # check every path before writing any
    out = []
    for rel, target, make in targets:
        if target.exists() or target.is_symlink():
            out.append({"file": rel, "action": "kept (already there)"})
            continue
        if not dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("x") as f:          # exclusive create: never replaces a file
                f.write(make())
        out.append({"file": rel, "action": "would write" if dry_run else "written"})
    return out


def main(path: str, assistant: str = "claude-code", dry_run: bool = False) -> int:
    assistants = ("claude-code", "cursor") if assistant == "both" else (assistant,)
    try:
        done = init(Path(path), assistants, dry_run)
    except Refused as e:
        print(f"evalgo init: {e}")
        return 2
    for d in done:
        print(f"  {d['action']:22} {d['file']}")
    print("Next: check evalgo.yaml, run /evalgo-integrate in your coding assistant, then `evalgo verify`.\n"
          "Nothing was committed: review the files and commit them yourself.")
    return 0
