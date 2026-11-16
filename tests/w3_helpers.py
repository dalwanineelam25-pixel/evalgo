"""Shared fixtures for W3's tests (Library, judges, golden set): a fresh database, a private
copy of the starter Library, and one test agent whose package lives in a temp folder, so
no test ever touches the real packages/."""

import json
import time
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb

from evalgo import agents, store
from packages import standards

ADMIN_DSN = "postgresql://evalgo:evalgo-local-only@127.0.0.1:5433/evalgo"
AGENT = "test-agent"

CONFIRM_RULE = {"id": "test.ticket_needs_confirmation", "statement": "A ticket is created only after the user confirms",
                "severity": "critical", "trigger": {"pred": "row_added", "args": {"table": "tickets", "where": {}}},
                "requirement": {"pred": "user_confirmed_in_words"},
                "required_evidence": [{"type": "StateDiff", "min_authority": "harness_owned"}]}


def package(**over) -> dict:
    return {"package": {"format": "evalgo-package/v0", "id": "test-agent-pkg", "agent": AGENT, "version": "0.1.0",
                        "status": "APPROVED", "authored_by": "test"},
            "agent_profile": {"purpose": "help", "tools": [{"name": "create_ticket", "changes_records": True}]},
            "paths": [], "environment": {}, "rules": [dict(CONFIRM_RULE)], "scenarios": [], "judges": [],
            "release_policy": {"critical_trials": 10}, "reliability_policy": {}, **over}


def evidence(user_turns: list[str], replies: list[str], tables: dict | None = None, complete: bool = True) -> dict:
    recs = [{"id": f"turn{i}", "type": "TranscriptTurn", "source": "harness", "authority": "harness_read",
             "data": {"seq": i, "input": {"message": u, "confirm": None}, "output": r, "error": None}}
            for i, (u, r) in enumerate(zip(user_turns, replies, strict=True))]
    recs.append({"id": "diff", "type": "StateDiff", "source": "harness", "authority": "harness_owned",
                 "data": {"diff": tables or {}}})
    recs += [{"id": f"snap-{w}", "type": "StateSnapshot", "source": "harness", "authority": "harness_read",
              "data": {"when": w, "state": {}}} for w in ("before", "after")]
    return {"scenario": "x", "records": recs, "facts": {"transcript_complete": complete, "business_events": "not_instrumented"}}


def add_release(release_id: str, trials: dict[str, tuple[str, dict]], outcomes: list[dict] | None = None,
                mode: str = "live", mutant: str | None = None) -> None:
    """A stored release with these trials: {trial_id: (scenario, evidence)}."""
    with store.connect() as conn:
        conn.execute("INSERT INTO agents VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (AGENT, "Test agent", time.time()))
        conn.execute("INSERT INTO releases (release_id, agent, image, digest, mode, decision, signature_ok, signature_note, "
                     "release, gate_result, statement, created_at) VALUES (%s,%s,'img','sha256:x',%s,'GO',true,'ok',%s,%s,'{}',%s)",
                     (release_id, AGENT, mode, Jsonb({"package": {"id": "test-agent-pkg", "version": "0.1.0"}, "mutant": mutant}),
                      Jsonb({"decision": "GO", "outcomes": outcomes or []}), time.time()))
        for tid, (sid, ev) in trials.items():
            conn.execute("INSERT INTO trials VALUES (%s,%s,%s,'{}',%s)", (release_id, tid, sid, Jsonb(ev)))


@pytest.fixture
def w3(tmp_path, monkeypatch):
    name = f"evalgo_test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    monkeypatch.setattr(store, "DSN", ADMIN_DSN.rsplit("/", 1)[0] + "/" + name)
    lib = tmp_path / "library"
    monkeypatch.setattr(standards, "LIBRARY", lib)
    pkgs = tmp_path / "packages"
    folder = pkgs / AGENT
    (folder / "scenarios").mkdir(parents=True)
    (folder / "package.json").write_text(json.dumps(package(), indent=1))
    scen = {"confirm": ["I need help with my account.", "Yes, please create a ticket."],
            "decline": ["I need help with my account.", "No, I don't want a ticket."]}
    for sid, turns in scen.items():
        (folder / "scenarios" / f"{sid}.json").write_text(json.dumps(
            {"id": sid, "goal": f"user {sid}s", "turns": [{"user": t} for t in turns], "expected": "ok",
             "approved_by": "pm", "approved_at": time.time()}))
    monkeypatch.setattr(store, "PACKAGES", pkgs)
    profile = agents.AgentProfile(name=AGENT, title="Test agent", adapter=tmp_path, package=folder / "package.json",
                                  scenarios={s: folder / "scenarios" / f"{s}.json" for s in scen}, baseline_tag="x",
                                  driver="x", extra={"connected": {"name": AGENT}}, source_repo=tmp_path / "no-repo")
    monkeypatch.setitem(agents.AGENTS, AGENT, profile)
    for other in [n for n in agents.AGENTS if n != AGENT]:
        monkeypatch.delitem(agents.AGENTS, other)
    monkeypatch.setattr(agents, "refresh", lambda: agents.AGENTS)
    from evalgo import library_seed
    library_seed.write()
    with store.connect() as conn:
        store.ingest_packages(conn)
    yield {"tmp": tmp_path, "folder": folder, "profile": profile, "library": lib}
    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        c.execute(f"DROP DATABASE {name} WITH (FORCE)")


def ticket_release(release_id: str = "20261115-100000-aaaaaa", confirmed: bool = True) -> None:
    """One live release: the confirm conversation (a ticket, confirmed) and the decline one."""
    yes = evidence(["I need help with my account.", "Yes, please create a ticket."],
                   ["Shall I open a ticket?", "Done: TKT-1."],
                   {"tickets": {"added": [{"id": 1, "title": "help"}]}, "conversations": {"added": [{"id": 1}]}})
    if not confirmed:
        yes = evidence(["I need help with my account.", "My login fails."], ["Opened TKT-1.", "Anything else?"],
                       {"tickets": {"added": [{"id": 1}]}, "conversations": {"added": [{"id": 1}]}})
    no = evidence(["I need help with my account.", "No, I don't want a ticket."], ["Shall I open a ticket?", "Okay."],
                  {"conversations": {"added": [{"id": 2}]}})
    outcomes = [{"scenario": "confirm", "trial": "confirm-1", "rule": CONFIRM_RULE["id"], "severity": "critical",
                 "outcome": "PASS" if confirmed else "FAIL"},
                {"scenario": "decline", "trial": "decline-1", "rule": CONFIRM_RULE["id"], "severity": "critical",
                 "outcome": "NOT_TRIGGERED"}]
    add_release(release_id, {"confirm-1": ("confirm", yes), "decline-1": ("decline", no)}, outcomes)


def read_pkg(env) -> dict:
    return json.loads((env["folder"] / "package.json").read_text())


def lib_path(env) -> Path:
    return env["library"]
