"""A GO from older rules, older test conversations, another model or older code must never show as a
current green GO, and must never pass the gate (the owner, 16 Nov 2026; evalgo.readiness).

Trust-critical. Each change below gets the same answer everywhere:
- the agent's page (header and Overview);
- the agents list;
- the sidebar;
- the release owner's home;
- the gate check (the same judgement as the GitHub check and the pre-push hook);
- the old release's own page, whose signed GO is never rewritten.
"""

import hashlib
import shutil

import pytest

from evalgo import readiness, store
from tests.conftest import make_release
from tests.test_app import client, env  # noqa: F401  (the shared database fixture)

TREE = "5" * 40
COMMIT = "c" * 40
GOLDEN = {"S1": "a" * 64}
RID = "20261116-200000-cur001"


@pytest.fixture
def current_go(env, test_keys, monkeypatch):  # noqa: F811
    """itsm-agent with one signed real-model GO for exactly its code, rules, test conversations and model now."""
    import evalgo.agents
    monkeypatch.setattr(evalgo.agents, "standards_problem", lambda agent: None)   # the plan covers the org standards
    monkeypatch.setattr(evalgo.agents, "golden_digests", lambda agent: GOLDEN)
    monkeypatch.setattr(readiness, "current_code", lambda profile: (COMMIT, TREE))
    shutil.rmtree(env["release"])                     # the shared fixture's GO names no code; not this test's
    rdir = make_release(env["tmp"] / "releases", test_keys[0], release_id=RID, source_tree=TREE, scenarios=GOLDEN)
    store.ingest_all()
    return rdir


def everywhere(tree=TREE) -> dict:
    c = client()
    row = c.get("/api/agents/itsm-agent").json()["row"]
    listed = next(a for a in c.get("/api/agents").json()["agents"] if a["name"] == "itsm-agent")
    dot = next(a for a in c.get("/api/agents-summary").json() if a["name"] == "itsm-agent")
    work = [w for w in c.get("/api/home", params={"as": "release"}).json()["work"] if w["agent"] == "itsm-agent"]
    gate = c.get("/api/gate/check", params={"agent": "itsm-agent", "tree": tree}).json()
    page = c.get(f"/api/releases/{RID}").json()
    return {"row": row, "listed": listed["decision"]["code"], "dot": dot["decision"]["code"], "work": work,
            "gate": gate, "page": page}


def test_a_genuinely_current_passing_go_still_shows_go_and_passes_the_gate(current_go):
    e = everywhere()
    assert e["row"]["decision"]["code"] == e["listed"] == e["dot"] == "GO"
    assert e["row"]["readiness"] is None and e["row"]["gate_refuses"] is None
    assert e["gate"]["passed"] and e["gate"]["release_id"] == RID
    assert e["page"]["decision"]["code"] == "GO" and e["page"]["gate_refuses"] is None


@pytest.mark.parametrize("change, why, words, gate_words", [
    ("rules", "rules", "Previous GO used older rules. Run evaluation again.", "other rules"),
    ("golden", "golden", "Previous GO used older test conversations. Run evaluation again.", "other test conversations"),
    ("model", "model", "Previous GO used another model (gemini-2.5-flash-lite). Run evaluation again.", "another model"),
    ("code", "code", "Previous GO was for older code. Run evaluation again.", "no signed result for this exact code"),
])
def test_a_change_since_the_go_requires_re_evaluation_everywhere(current_go, monkeypatch, change, why, words, gate_words):
    import evalgo.agents
    signed = hashlib.sha256((current_go / "statement.json").read_bytes()).hexdigest()
    tree = TREE
    if change == "rules":
        monkeypatch.setattr(evalgo.agents, "rules_digest", lambda agent: "d" * 64)
    elif change == "golden":
        monkeypatch.setattr(evalgo.agents, "golden_digests", lambda agent: {"S1": "b" * 64})
    elif change == "model":
        monkeypatch.setattr(readiness, "LIVE_MODEL", "gemini-9-pro")
    else:
        tree = "6" * 40
        monkeypatch.setattr(readiness, "current_code", lambda profile: ("e" * 40, tree))
    e = everywhere(tree)
    # The agent's page, the list and the sidebar: never a green GO, the reason in words.
    assert e["row"]["decision"]["code"] == e["listed"] == e["dot"] == "REEVALUATE"
    assert e["row"]["decision"]["label"] == "RE-EVALUATION REQUIRED" and e["row"]["decision"]["tone"] != "go"
    assert e["row"]["readiness"] == why and e["row"]["reason"] == words and e["row"]["needs_attention"]
    assert e["row"]["next_step"] == readiness.NEXT_STEP[why]
    # The release owner's home lists it as work, never as cleared.
    assert [w["title"] for w in e["work"]] == ["Re-evaluation required"] and e["work"][0]["detail"] == words
    # The gate refuses the code as it is now.
    assert not e["gate"]["passed"] and gate_words in e["gate"]["reason"]
    # The old GO stays exactly as signed; its page says it no longer clears a release.
    assert hashlib.sha256((current_go / "statement.json").read_bytes()).hexdigest() == signed
    assert e["page"]["decision"]["code"] == "GO" and e["page"]["gate_refuses"] == words and e["page"]["steps"] == []


def test_a_go_that_doesnt_name_its_code_requires_re_evaluation(env, test_keys, monkeypatch):  # noqa: F811
    import evalgo.agents
    monkeypatch.setattr(evalgo.agents, "standards_problem", lambda agent: None)
    monkeypatch.setattr(readiness, "current_code", lambda profile: (COMMIT, TREE))
    store.ingest_all()                                # the shared fixture's GO: signed before GOs named their code
    row = client().get("/api/agents/itsm-agent").json()["row"]
    assert row["decision"]["code"] == "REEVALUATE" and row["readiness"] == "no_code"
    assert row["reason"] == "Previous GO doesn't name the code it approved. Run evaluation again."


def test_unadopted_company_standards_show_not_cleared(current_go, monkeypatch):
    import evalgo.agents
    problem = "This GO isn't clean: the plan doesn't cover required standard Enterprise baseline v1.1.0."
    monkeypatch.setattr(evalgo.agents, "standards_problem", lambda agent: problem)
    e = everywhere()
    assert e["row"]["decision"]["code"] == e["listed"] == e["dot"] == "NOT_CLEARED"
    assert e["row"]["decision"]["sentence"] == "Not cleared for release" and e["row"]["reason"] == problem
    assert e["row"]["next_step"] == "Adopt the required standards, then re-run"
    assert [w["title"] for w in e["work"]] == ["Not cleared for release"]
    assert not e["gate"]["passed"] and e["gate"]["reason"] == problem


def test_code_evalgo_cant_read_fails_closed(current_go, monkeypatch):
    monkeypatch.setattr(readiness, "current_code", lambda profile: (None, None))
    row = client().get("/api/agents/itsm-agent").json()["row"]
    assert row["decision"]["code"] == "REEVALUATE" and row["readiness"] == "unknown"


def test_a_connected_agent_is_compared_by_commit():
    """An agent connected from the app: its repository isn't in the app, so its commit decides."""
    from evalgo.agents import AGENTS
    profile = AGENTS["itsm-agent"]
    connected = type(profile)(**{**profile.__dict__, "extra": {**profile.extra, "connected": {"name": "x"}},
                                 "source_ref": COMMIT})
    assert readiness.current_code(connected) == (COMMIT, None)


def test_the_gate_itself_refuses_a_go_from_another_model(tmp_path, test_keys):
    from evalgo import attest
    key, pub = test_keys
    rdir = make_release(tmp_path, key, source_tree=TREE, scenarios=GOLDEN)
    args = (rdir / "statement.json", rdir / "statement.bundle", pub)
    assert attest.check(*args, candidate_tree=TREE, model="gemini-2.5-flash-lite")[0]
    ok, why = attest.check(*args, candidate_tree=TREE, model="gemini-9-pro")
    assert not ok and "another model" in why


def test_a_connected_agent_with_a_newer_commit_requires_re_evaluation(current_go, monkeypatch):
    """Found by the new-agent acceptance test (16 Nov): after a fix was merged and re-checked, the agent's
    page still said GO for the commit before it."""
    from psycopg.types.json import Jsonb
    with store.connect() as conn:
        conn.execute("UPDATE releases SET release = release || %s WHERE release_id = %s",
                     (Jsonb({"source_commit": COMMIT}), RID))
    monkeypatch.setattr(readiness, "current_code", lambda profile: (COMMIT, None))     # same commit: still GO
    assert client().get("/api/agents/itsm-agent").json()["row"]["decision"]["code"] == "GO"
    monkeypatch.setattr(readiness, "current_code", lambda profile: ("d" * 40, None))   # re-checked: a newer commit
    row = client().get("/api/agents/itsm-agent").json()["row"]
    assert row["decision"]["code"] == "REEVALUATE" and row["readiness"] == "code"


def test_the_app_and_the_sandbox_agree_on_the_model():
    """The app and gate service don't have the sandbox installed, so they keep their own copy of the
    model setting. It must be the sandbox's (the gate service crashed on importing it, 16 Nov)."""
    from boundary import sandbox
    assert readiness.LIVE_MODEL == sandbox.LIVE_MODEL


def test_the_readiness_check_and_the_gate_import_nothing_the_app_image_lacks():
    """The app image has evalgo, evaluators, evidence, gate and packages; not boundary or gateway."""
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for module in ("evalgo/readiness.py", "evalgo/github_gate.py", "evalgo/newest.py", "evalgo/attest.py"):
        tree = ast.parse((root / module).read_text())
        names = {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        names |= {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        assert not names & {"boundary", "gateway"}, module
