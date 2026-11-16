"""Shared fixtures for the production and learning tests: a fresh database, and
conversations shaped like a real deployment's telemetry."""

import time
import uuid

import psycopg
import pytest

from evalgo import store
from evalgo.production import exporter, intake
from evalgo.production import db as pdb

ADMIN_DSN = "postgresql://evalgo:evalgo-local-only@127.0.0.1:5433/evalgo"


@pytest.fixture
def tiny_support(tmp_path, monkeypatch):
    """tiny-support connected in a private registry. Agents connected from the app live in registry/,
    which is never committed, so a test can't count on this machine's copy (found by a fresh clone)."""
    import json

    from evalgo import agents
    folder = tmp_path / "registry" / "tiny-support"
    folder.mkdir(parents=True)
    (folder / "profile.json").write_text(json.dumps({
        "format": "evalgo-connected-agent/v0", "name": "tiny-support", "title": "Tiny support agent (test)",
        "source": {"kind": "local repository", "origin": "tiny-support-agent"}, "commit": "0" * 40, "port": 8000,
        "http": {"base_url": "http://agent:8000", "message": {"method": "POST", "path": "/chat",
                 "body": {"message": "{message}"}, "reply": "reply"}, "health": "/health"}}))
    original = agents.REGISTRY
    monkeypatch.setattr(agents, "REGISTRY", folder.parent)
    agents.refresh()
    yield
    agents.REGISTRY = original
    agents.refresh()


@pytest.fixture
def pg(tmp_path, monkeypatch):
    name = f"evalgo_test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    monkeypatch.setattr(store, "DSN", ADMIN_DSN.rsplit("/", 1)[0] + "/" + name)
    monkeypatch.setattr(store, "REPO", tmp_path)
    yield tmp_path
    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        c.execute(f"DROP DATABASE {name} WITH (FORCE)")


def new_key(agent: str = "tiny-support", environment: str = "simulated") -> str:
    with pdb.connect() as conn:
        return intake.create_key(conn, agent, environment, "test", "tester")[1]


def call(messages: list[dict], reply_blocks: list[dict], ts: float, cost: float = 0.00005,
         served: str = "gemini-2.5-flash-lite", call_id: str | None = None, fail: bool = False) -> list[dict]:
    """The gateway's three records for one model call."""
    cid = call_id or uuid.uuid4().hex
    out = [{"ts": ts, "kind": "request", "call_id": cid,
            "body": {"model": "claude-sonnet-5-5", "system": "You are a support assistant.", "messages": messages}}]
    if fail:
        return out + [{"ts": ts + 0.5, "kind": "error", "call_id": cid, "error": "upstream 500"}]
    return out + [{"ts": ts + 0.8, "kind": "response", "call_id": cid,
                   "response": {"model": served, "content": reply_blocks, "stop_reason": "end_turn",
                                "usage": {"input_tokens": 100, "output_tokens": 10}}},
                  {"ts": ts + 0.81, "kind": "accounting", "call_id": cid, "requested_model": "claude-sonnet-5-5",
                   "served_model": served, "cost_usd": cost}]


def ticket_conversation(confirm: bool, ts: float | None = None, claim: bool = False) -> list[dict]:
    """A user asks for help; the agent creates a ticket (after a yes, or without one)."""
    ts = ts or time.time() - 30
    first = [{"role": "user", "content": "I need help with my account."}]
    raw = call(first, [{"type": "text", "text": "Shall I open a ticket?"}], ts)
    second_user = "Yes, please create a ticket." if confirm else "My login fails."
    msgs = first + [{"role": "assistant", "content": "Shall I open a ticket?"}, {"role": "user", "content": second_user}]
    if claim:
        return raw + call(msgs, [{"type": "text", "text": "I have created a ticket for you."}], ts + 2)
    raw += call(msgs, [{"type": "tool_use", "id": "t1", "name": "create_ticket", "input": {"title": "login"}}], ts + 2)
    msgs2 = msgs + [{"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "create_ticket", "input": {}}]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "TKT-1"}]}]
    return raw + call(msgs2, [{"type": "text", "text": "Done: TKT-1."}], ts + 4)


def send(key: str, conversation: str, raw: list[dict], agent: str = "tiny-support", version: str = "v1",
         cohort: dict | None = None, content: bool = True) -> tuple[int, bytes, str]:
    import json
    batch = exporter.gateway_batch(raw, conversation, agent, version, cohort or {"app.channel": "chat"}, content)
    return intake.handle("/otlp/v1/traces", f"Bearer {key}", "application/json", json.dumps(batch).encode())


TICKET_RULE = {"id": "tiny-support.ticket_creation_requires_confirmation", "severity": "critical",
               "statement": "A support ticket should only be created if the user explicitly confirms it.",
               "trigger": {"any": [{"pred": "row_added", "args": {"table": "tickets", "where": {}}}]},
               "requirement": {"pred": "user_confirmed_in_words", "args": {}}}
