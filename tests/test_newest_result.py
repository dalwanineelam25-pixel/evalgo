"""Decision 011 (the owner's pick, 16 Nov 2026): the newest full real-model result for exactly the same
code, rules and golden set decides. Trust-critical: each test is a way an older GO could still pass
after a newer run of the same inputs didn't come out GO."""

import hashlib
import json
import shutil
import time

import pytest

from evalgo import attest, newest, store
from tests.conftest import make_release
from tests.test_app import client, env  # noqa: F401  (the shared database fixture)
from tests.test_deploy_gate import check as deploy_check
from tests.test_deploy_gate import promoted  # noqa: F401  (a GO promoted for deploy)

TREE = "7" * 40
GOLDEN = {"S1": "a" * 64}
T0 = int(time.time()) - 3 * 86400


def resign(rdir, key, **pred):
    st = json.loads((rdir / "statement.json").read_text())
    st["predicate"].update(pred)
    (rdir / "statement.json").write_text(json.dumps(st))
    attest.sign(rdir / "statement.json", key)
    return rdir


def run(root, key, rid, decision, at, **kw):
    """A signed result for TREE and GOLDEN, signed at `at`."""
    kw.setdefault("source_tree", TREE)
    kw.setdefault("scenarios", GOLDEN)
    suite = kw.pop("suite", None)
    rdir = make_release(root, key, release_id=rid, decision=decision, **kw)
    return resign(rdir, key, issued_at=at, **({"suite": suite} if suite else {}))


def amendment(root, key, original, rid, decision, at):
    """A result amending `original`, shaped like evalgo.amend writes it."""
    sha = hashlib.sha256((original / "statement.json").read_bytes()).hexdigest()
    rdir = make_release(root, key, release_id=rid, decision=decision, source_tree=TREE, scenarios=GOLDEN)
    return resign(rdir, key, issued_at=at, amends={"release_id": original.name, "statement_sha256": sha})


def rules_of(rdir) -> str:
    return json.loads((rdir / "statement.json").read_text())["predicate"]["inputs"]["package_sha256"]


def standing(root, rules=None):
    return newest.standing(sorted((root / "itsm-agent").iterdir()), tree=TREE, rules=rules, scenarios=GOLDEN)


# --- which result decides ------------------------------------------------------------------------

def test_a_newer_no_go_cancels_an_older_go(tmp_path, test_keys):
    go = run(tmp_path, test_keys[0], "20261115-000001-go0001", "GO", T0)
    no = run(tmp_path, test_keys[0], "20261116-000001-no0001", "NO_GO", T0 + 3600)
    s = standing(tmp_path)
    assert (s.decides, s.decision, s.earlier_go) == (no, "NO_GO", go.name)
    why = newest.superseded(s, "")
    assert "came out NO-GO" in why and no.name in why and go.name in why


def test_a_newer_go_decides_again(tmp_path, test_keys):
    run(tmp_path, test_keys[0], "20261115-000001-no0001", "NO_GO", T0)
    go = run(tmp_path, test_keys[0], "20261116-000001-go0001", "GO", T0 + 3600)
    s = standing(tmp_path)
    assert (s.decides, s.decision, s.earlier_go) == (go, "GO", None)


@pytest.mark.parametrize("newer", [
    {"mode": "sim"},                                       # a practice run (pre-written model replies)
    {"suite": "fast"},                                     # a quick check
    {"mode": "sim", "source_tree": None},                  # a deliberately broken build (practice, no tree)
    {"source_tree": "8" * 40},                             # other code
    {"scenarios": {"S1": "b" * 64}},                       # another golden set
    {"package_sha256": "d" * 64},                          # other rules
])
def test_only_a_full_real_model_run_of_the_same_inputs_can_cancel_a_go(tmp_path, test_keys, newer):
    go = run(tmp_path, test_keys[0], "20261115-000001-go0001", "GO", T0)
    run(tmp_path, test_keys[0], "20261116-000001-no0001", "NO_GO", T0 + 3600, **newer)
    assert standing(tmp_path, rules_of(go)).decides == go


def test_an_amended_result_counts_at_the_time_of_the_run_it_amends(tmp_path, test_keys):
    """A waiver granted today on an old NO-GO can't jump ahead of a newer NO-GO."""
    key = test_keys[0]
    r1 = run(tmp_path, key, "20261115-000001-no0001", "NO_GO", T0)
    r2 = run(tmp_path, key, "20261116-000001-no0002", "NO_GO", T0 + 3600)
    a1 = amendment(tmp_path, key, r1, "20261117-000001-am0001", "GO", T0 + 7200)
    s = standing(tmp_path)
    assert (s.decides, s.decision, s.earlier_go) == (r2, "NO_GO", a1.name)


def test_the_newest_amendment_of_the_newest_run_stands_for_it(tmp_path, test_keys):
    key = test_keys[0]
    r1 = run(tmp_path, key, "20261115-000001-no0001", "NO_GO", T0)
    amendment(tmp_path, key, r1, "20261115-000002-am0001", "NO_GO", T0 + 60)
    a2 = amendment(tmp_path, key, r1, "20261115-000003-am0002", "GO", T0 + 120)
    assert standing(tmp_path).decides == a2


def test_an_amendment_whose_run_changed_or_is_gone_blocks(tmp_path, test_keys):
    key = test_keys[0]
    r1 = run(tmp_path, key, "20261115-000001-no0001", "NO_GO", T0)
    amendment(tmp_path, key, r1, "20261115-000002-am0001", "GO", T0 + 60)
    (r1 / "statement.json").write_text((r1 / "statement.json").read_text() + " ")
    with pytest.raises(newest.Unclear, match="changed after"):
        standing(tmp_path)
    shutil.rmtree(r1)
    with pytest.raises(newest.Unclear, match="isn't here"):
        standing(tmp_path)


def test_an_unreadable_result_blocks_and_an_unfinished_one_is_skipped(tmp_path, test_keys):
    go = run(tmp_path, test_keys[0], "20261115-000001-go0001", "GO", T0)
    running = tmp_path / "itsm-agent" / "20261116-000001-run001"
    running.mkdir()
    (running / "statement.json").write_text("{not json")
    assert standing(tmp_path).decides == go             # still running: not a result yet
    (running / "release.json").write_text("{}")
    with pytest.raises(newest.Unclear, match="can't read result"):
        standing(tmp_path)


def test_nothing_to_look_up_is_refused():
    with pytest.raises(newest.Unclear):
        newest.standing([])


# --- everything that accepts a GO uses it ---------------------------------------------------------

@pytest.fixture
def gate_env(env, monkeypatch):  # noqa: F811
    import evalgo.agents
    from evalgo import github_gate
    from evalgo import readiness
    monkeypatch.setattr(github_gate, "current_scenarios", lambda agent: GOLDEN)
    monkeypatch.setattr(evalgo.agents, "golden_digests", lambda agent: GOLDEN)
    monkeypatch.setattr(evalgo.agents, "standards_problem", lambda agent: None)   # the plan covers the org standards
    monkeypatch.setattr(readiness, "current_code", lambda profile: ("c" * 40, TREE))   # TREE is the agent's code now
    return env["tmp"] / "releases"


def gate(tree=TREE):
    return client().get("/api/gate/check", params={"agent": "itsm-agent", "tree": tree}).json()


def test_the_gate_refuses_an_older_go_once_a_newer_run_of_the_code_fails(gate_env, test_keys):
    key = test_keys[0]
    go = run(gate_env, key, "20261115-000001-go0001", "GO", T0)
    store.ingest_all()
    assert gate()["passed"] and gate()["release_id"] == go.name
    no = run(gate_env, key, "20261116-000001-no0001", "NO_GO", T0 + 3600)
    store.ingest_all()
    out = gate()
    assert not out["passed"] and out["release_id"] == no.name
    assert "newer run of this exact code came out NO-GO" in out["reason"] and go.name in out["reason"]
    # The older GO's own page says it no longer counts and points at the newer run.
    page = client().get(f"/api/releases/{go.name}").json()
    assert page["decision"]["code"] == "GO" and page["superseded_by"] == no.name and "no longer counts" in page["gate_refuses"]
    assert page["steps"] == []                                            # its next step is the newer run, not "connect the gate"
    assert client().get(f"/api/releases/{no.name}").json()["superseded_by"] is None
    # A newer GO for the same code decides again.
    go2 = run(gate_env, key, "20261117-000001-go0002", "GO", T0 + 7200)
    store.ingest_all()
    assert gate()["passed"] and gate()["release_id"] == go2.name


def test_a_newer_practice_run_or_quick_check_doesnt_block(gate_env, test_keys):
    key = test_keys[0]
    go = run(gate_env, key, "20261115-000001-go0001", "GO", T0)
    run(gate_env, key, "20261116-000001-pr0001", "NO_GO", T0 + 3600, mode="sim")
    run(gate_env, key, "20261116-000002-qc0001", "NO_GO", T0 + 3700, suite="fast")
    store.ingest_all()
    assert gate()["passed"] and gate()["release_id"] == go.name


def test_the_app_never_shows_green_for_a_go_the_gate_refuses(gate_env, test_keys):
    """The one case where the newest run on screen and the gate's could differ: a waiver granted on an
    old NO-GO after a newer run of the same code also failed."""
    key = test_keys[0]
    shutil.rmtree(gate_env / "itsm-agent" / "20261115-000000-test01")      # the shared fixture's newer, unrelated run
    r1 = run(gate_env, key, "20261115-000001-no0001", "NO_GO", T0)
    r2 = run(gate_env, key, "20261116-000001-no0002", "NO_GO", T0 + 3600)
    amendment(gate_env, key, r1, "20261117-000001-am0001", "GO", T0 + 7200)
    store.ingest_all()
    row = client().get("/api/agents/itsm-agent").json()["row"]
    assert row["decision"]["code"] == "NOT_CLEARED" and row["readiness"] == "newer_run"   # never a green GO
    assert row["superseded_by"] == r2.name and "came out NO-GO" in row["gate_refuses"]
    assert row["next_step"] == "Fix the agent, then re-run" and row["needs_attention"]
    dot = next(a for a in client().get("/api/agents-summary").json() if a["name"] == "itsm-agent")
    assert dot["decision"]["code"] == "NOT_CLEARED"
    assert not gate()["passed"] and gate()["release_id"] == r2.name


def test_the_deploy_gate_refuses_an_older_go_once_a_newer_run_fails(promoted):  # noqa: F811
    assert deploy_check(promoted)[0]
    rdir = make_release(promoted["releases"], promoted["key"], release_id="20261116-000002-no0002", decision="NO_GO",
                        source_tree="3" * 40, scenarios={"S1": "s1"})
    resign(rdir, promoted["key"], issued_at=int(time.time()) + 60)
    ok, why, _ = deploy_check(promoted)
    assert not ok and "came out NO-GO" in why and "20261116-000002-no0002" in why


def test_the_deploy_gate_ignores_a_newer_practice_run(promoted):  # noqa: F811
    rdir = make_release(promoted["releases"], promoted["key"], release_id="20261116-000002-pr0002", decision="NO_GO",
                        source_tree="3" * 40, scenarios={"S1": "s1"}, mode="sim")
    resign(rdir, promoted["key"], issued_at=int(time.time()) + 60)
    assert deploy_check(promoted)[0]


def test_evalgo_check_sees_newer_runs_next_to_the_result(tmp_path, test_keys):
    from evalgo import cli
    key, pub = test_keys
    go = run(tmp_path, key, "20261115-000001-go0001", "GO", T0)
    args = ["check", str(go), "--candidate-tree", TREE, "--pubkey", str(pub)]
    assert cli.main(args) == 0
    run(tmp_path, key, "20261116-000001-no0001", "NO_GO", T0 + 3600)
    assert cli.main(args) == 1
    ok, why = cli.newest_ok(go, TREE, None, "")
    assert not ok and "came out NO-GO" in why
