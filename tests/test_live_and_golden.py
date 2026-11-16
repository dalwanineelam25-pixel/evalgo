"""The golden set, simulated live traffic and the go/no-go check from any script (Step 2d)."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from evalgo import discover, jobs, store
from evalgo.web import live_api
from evalgo.web.app import app
from tests.conftest import make_release
from tests.test_app import env  # noqa: F401  (the shared database fixture)

TREE = "8b5cc4b88defc39b5d62d013b26f5725b3f2c861"


def test_an_approved_test_conversation_becomes_a_runnable_scenario(tmp_path, monkeypatch):
    monkeypatch.setattr(discover, "REPO", tmp_path)
    sc = {"id": "Confirm ticket!", "goal": "A ticket only after a yes", "user_turns": ["I need help", "Yes, open one"],
          "expected": "ticket created"}
    out = discover.record_scenario_decision("my-agent", sc, "approved", "a person")
    data = json.loads(out.read_text())
    assert out.name == "confirm-ticket.json" and data["turns"] == [{"user": "I need help"}, {"user": "Yes, open one"}]
    assert "model_script" not in data   # the real model only: practice runs aren't offered for it
    assert discover.record_scenario_decision("my-agent", sc, "rejected", "a person") is None
    assert discover.record_scenario_decision("my-agent", {**sc, "user_turns": []}, "approved", "x") is None


def test_live_traffic_jobs_are_checked():
    base = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "live", "agent": "a", "trials": 5, "max_cost_usd": 0.05,
            "requested_by": "x", "requested_at": 1.0}
    assert jobs.check(base, {"a": ["s1"]})
    with pytest.raises(jobs.Refused, match="golden set"):
        jobs.check(base, {"a": []})
    with pytest.raises(jobs.Refused, match="cost ceiling"):
        jobs.check({**base, "max_cost_usd": None}, {"a": ["s1"]})
    with pytest.raises(jobs.Refused, match="real model"):
        jobs.check({**base, "mode": "sim"}, {"a": ["s1"]})


def test_the_live_view_reads_sessions_and_is_always_labelled_simulated(tmp_path, monkeypatch):
    monkeypatch.setattr(live_api, "LIVE", tmp_path)
    folder = tmp_path / "my-agent" / "20261115-130000-abcdef"
    conv = folder / "conversations" / "c001-s1"
    conv.mkdir(parents=True)
    (folder / "session.json").write_text(json.dumps({
        "session": folder.name, "agent": "my-agent", "started_at": time.time(), "finished_at": time.time(), "planned": 2,
        "conversations": [{"id": "c001-s1", "scenario": "s1", "cost_usd": 0.001, "latency_ms": 1200, "failed": ["r1"],
                           "incomplete": [], "integrity": [], "at": time.time()}],
        "stopped": "canceled", "spent_usd": 0.001, "package": {"id": "p", "version": "0.1.0"},
        "by_rule": {"r1": {"FAIL": 1}}}))
    (conv / "trial.json").write_text(json.dumps({"scenario": "s1", "steps": [{"input": {"message": "hi"},
                                     "result": {"public_output": "hello", "tool_calls": [], "error": None, "latency_ms": 5}}]}))
    (conv / "evidence.json").write_text(json.dumps({"facts": {}, "records": []}))
    (conv / "outcomes.json").write_text(json.dumps([{"rule": "r1", "outcome": "FAIL", "scenario": "s1"}]))
    c = TestClient(app)
    d = c.get("/api/agents/my-agent/live").json()
    assert d["simulated"] and d["conversations"] == 1 and d["failed"] == 1
    assert d["sessions"][0]["planned"] == 2 and d["sessions"][0]["stopped"] == "canceled"
    assert d["rules"][0]["failed"] == 1
    one = c.get(f"/api/live/my-agent/{folder.name}/c001-s1").json()
    assert one["simulated"] and one["outcomes"][0]["rule_id"] == "r1" and one["transcript"][0]["text"] == "hi"
    assert c.get("/api/live/my-agent/../c001-s1").status_code == 404


def test_the_go_no_go_check_from_any_script(env, test_keys, monkeypatch):  # noqa: F811
    import evalgo.agents
    from evalgo import github_gate
    monkeypatch.setattr(github_gate, "current_scenarios", lambda agent: {"S1": "a" * 64})
    monkeypatch.setattr(evalgo.agents, "standards_problem", lambda agent: None)   # the plan covers the org standards
    make_release(env["tmp"] / "releases", test_keys[0], release_id="20261115-000005-tree05", source_tree=TREE,
                 scenarios={"S1": "a" * 64})
    store.ingest_all()
    c = TestClient(app)
    ok = c.get("/api/gate/check", params={"agent": "itsm-agent", "tree": TREE}).json()
    assert ok["passed"] and ok["release_id"] == "20261115-000005-tree05"
    no = c.get("/api/gate/check", params={"agent": "itsm-agent", "tree": "f" * 40}).json()
    assert not no["passed"] and "no signed result for this exact code" in no["reason"]
    assert c.get("/api/gate/check", params={"agent": "itsm-agent", "tree": "x; rm -rf /"}).status_code == 422
    hook = c.get("/api/agents/itsm-agent/gate-snippets").json()["pre_push"]
    assert "agent=itsm-agent" in hook and "fail closed" in hook and "refs/heads/main" in hook
