"""Full suite vs quick check (R2; UX §7.1 "PR / quick check ... explicitly not a substitute").

Trust-critical: a quick check's GO must never pass the release gate.
"""

import json
import time

import pytest

from evalgo import attest, jobs, store
from tests.conftest import DIGEST, make_release
from tests.test_app import client, env  # noqa: F401  (the shared database fixture)

TREE = "1" * 40


def quick(rdir, key, suite="fast"):
    st = json.loads((rdir / "statement.json").read_text())
    st["predicate"]["suite"] = suite
    (rdir / "statement.json").write_text(json.dumps(st))
    attest.sign(rdir / "statement.json", key)
    return rdir


@pytest.mark.parametrize("suite, passes", [("fast", False), ("full", True), (None, True)])
def test_only_a_full_evaluation_can_approve_a_release(tmp_path, test_keys, suite, passes):
    key, pub = test_keys
    rdir = make_release(tmp_path, key, source_tree=TREE)
    if suite:
        quick(rdir, key, suite)
    ok, why = attest.check(rdir / "statement.json", rdir / "statement.bundle", pub, candidate_digest=DIGEST,
                           candidate_tree=TREE)
    assert ok is passes, why
    if not passes:
        assert "quick check can't approve" in why


def test_a_quick_check_is_small_and_only_for_releases():
    base = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "release", "agent": "itsm-agent", "mode": "live",
            "scenarios": ["S1"], "max_cost_usd": 0.01, "requested_by": "t", "requested_at": time.time()}
    known = {"itsm-agent": ["S1"]}
    assert jobs.check({**base, "suite": "fast", "trials": 1}, known)
    with pytest.raises(jobs.Refused, match="at most 3 times"):
        jobs.check({**base, "suite": "fast", "trials": 4}, known)
    with pytest.raises(jobs.Refused, match="full or fast"):
        jobs.check({**base, "suite": "smoke", "trials": 1}, known)
    with pytest.raises(jobs.Refused, match="always uses the real model"):
        jobs.check({**base, "kind": "live", "trials": 2, "scenarios": None, "suite": "fast"}, known)


def test_the_pr_quick_check_answers_for_exact_code_and_never_approves(env, test_keys, monkeypatch):  # noqa: F811
    from evalgo import github_gate
    key, _ = test_keys
    monkeypatch.setattr(github_gate, "current_rules_digest", lambda agent: rules)
    monkeypatch.setattr(github_gate, "current_scenarios", lambda agent: {"S1": "s1"})
    rdir = make_release(env["tmp"] / "releases", key, release_id="20261115-000009-quick1", source_tree=TREE,
                        scenarios={"S1": "s1"})
    rules = json.loads((rdir / "statement.json").read_text())["predicate"]["inputs"]["package_sha256"]
    quick(rdir, key)
    store.ingest_all()
    c = client()
    out = c.get("/api/gate/smoke", params={"agent": "itsm-agent", "tree": TREE}).json()
    assert out["passed"] and out["approves_release"] is False and "still needs the full" in out["reason"]
    gate = c.get("/api/gate/check", params={"agent": "itsm-agent", "tree": TREE}).json()
    assert gate["passed"] is False                                    # the release gate still says no
    other = c.get("/api/gate/smoke", params={"agent": "itsm-agent", "tree": "2" * 40}).json()
    assert other["passed"] is False and "No quick check" in other["reason"]
    monkeypatch.setattr(github_gate, "current_scenarios", lambda agent: {"S1": "edited"})
    assert "golden set changed" in c.get("/api/gate/smoke", params={"agent": "itsm-agent", "tree": TREE}).json()["reason"]


def test_a_deliberately_broken_build_runs_only_as_a_practice_run():
    base = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "release", "agent": "itsm-agent", "trials": 1,
            "scenarios": ["S1"], "requested_by": "t", "requested_at": time.time()}
    known = {"itsm-agent": ["S1"]}
    assert jobs.check({**base, "mode": "sim", "mutant": "close_without_confirmation"}, known)
    for bad in ({"mode": "live", "max_cost_usd": 0.01, "mutant": "close_without_confirmation"},
                {"mode": "sim", "mutant": "../../etc"}):
        with pytest.raises(jobs.Refused, match="only as a practice run"):
            jobs.check({**base, **bad}, known)


def test_a_quick_check_never_shows_as_go_and_its_own_finding_is_separate(env, test_keys, monkeypatch):  # noqa: F811
    """Found by W1's walkthrough: a quick check's signed GO was headlined as "Safe to release"."""
    from evalgo import github_gate
    key, _ = test_keys
    rdir = make_release(env["tmp"] / "releases", key, release_id="20261116-000001-quick2", source_tree=TREE,
                        scenarios={"S1": "s1"})
    st = json.loads((rdir / "statement.json").read_text())
    st["predicate"].update(suite="fast", decision="INCOMPLETE", quick_check="passed")   # as signed since 16 Nov
    (rdir / "statement.json").write_text(json.dumps(st))
    gate = json.loads((rdir / "gate-result.json").read_text())
    (rdir / "gate-result.json").write_text(json.dumps({**gate, "decision": "INCOMPLETE"}))
    attest.sign(rdir / "statement.json", key)
    legacy = make_release(env["tmp"] / "releases", key, release_id="20261116-000002-quick3", source_tree="9" * 40)
    quick(legacy, key)                                                                 # signed GO, before 16 Nov
    store.ingest_all()
    c = client()
    assert c.get(f"/api/releases/{rdir.name}").json()["decision"]["code"] == "INCOMPLETE"
    assert c.get(f"/api/releases/{legacy.name}").json()["decision"]["code"] == "INCOMPLETE"
    monkeypatch.setattr(github_gate, "current_rules_digest", lambda agent: st["predicate"]["inputs"]["package_sha256"])
    monkeypatch.setattr(github_gate, "current_scenarios", lambda agent: {"S1": "s1"})
    assert c.get("/api/gate/smoke", params={"agent": "itsm-agent", "tree": TREE}).json()["passed"] is True


def test_the_zero_failure_bound_is_never_claimed_when_something_failed():
    from gate.decide import aggregate
    rule = [{"id": "r", "severity": "critical"}]
    passing = [{"scenario": "S1", "rule": "r", "severity": "critical", "outcome": "PASS"}] * 12
    ok = aggregate(passing, [], rule, {"critical_trials": 10})["critical_bounds"]["r"]
    assert ok["failing_trials"] == 0 and ok["failure_rate_below_95pct"] < 0.25
    bad = aggregate(passing + [dict(passing[0], scenario="S2", outcome="FAIL")], [], rule,
                    {"critical_trials": 10})["critical_bounds"]["r"]
    assert bad == {"passing_trials": 12, "failing_trials": 1, "failure_rate_below_95pct": 1.0}


def test_evalgo_check_refuses_a_go_that_misses_a_required_standard(tmp_path, test_keys, monkeypatch, capsys):
    """Decision 012 in the CLI that other pipelines run (with --golden-set, as the CI snippet does)."""
    import evalgo.agents
    from evalgo import cli, github_gate
    key, pub = test_keys
    rdir = make_release(tmp_path, key, source_tree=TREE, scenarios={"S1": "s1"})
    monkeypatch.setattr(github_gate, "current_scenarios", lambda agent: {"S1": "s1"})
    monkeypatch.setattr(evalgo.agents, "standards_problem", lambda agent: None)
    assert cli.main(["check", str(rdir), "--candidate-tree", TREE, "--golden-set", "itsm-agent", "--pubkey", str(pub)]) == 0
    monkeypatch.setattr(evalgo.agents, "standards_problem",
                        lambda agent: "This GO isn't clean: the plan doesn't cover required standard X v1.")
    assert cli.main(["check", str(rdir), "--candidate-tree", TREE, "--golden-set", "itsm-agent", "--pubkey", str(pub)]) == 1
    assert "BLOCKED This GO isn't clean" in capsys.readouterr().out

