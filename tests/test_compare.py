"""Comparison with the approved release, regressions and what changed (R8–R10).

Regressions are trust-critical (they can hold a GO): each test is a way one could be missed or invented.
"""

import json
import time

from evalgo import amend, compare
from evalgo.release import approved_baseline
from gate.decide import aggregate, regressions
from packages.load import digest
from tests.conftest import make_release
from tests.test_app import TOKEN, client, env  # noqa: F401  (the shared database fixture)
from tests.test_waivers import RULE, package, review

ALL = lambda rule, sc: True  # noqa: E731


def outcomes(sc: str, results: str) -> list[dict]:
    return [{"scenario": sc, "rule": RULE, "severity": "major", "outcome": r} for r in results]


def test_a_rule_failing_clearly_more_often_than_in_the_approved_release_is_a_regression():
    before = outcomes("S1", "P" * 10)
    assert regressions(outcomes("S1", "F" + "P" * 9), [dict(o, outcome="PASS") for o in before], ALL) == []
    now = [dict(o, outcome="FAIL" if i < 3 else "PASS") for i, o in enumerate(outcomes("S1", "x" * 10))]
    base = [dict(o, outcome="PASS") for o in before]
    found = regressions(now, base, ALL)
    assert found == [{"rule": RULE, "scenario": "S1", "failed": 3, "of": 10, "baseline_failed": 0, "baseline_of": 10}]
    assert regressions(now, base, lambda r, s: False) == []          # a changed rule or conversation isn't compared
    assert regressions(now, base, ALL, tolerance=0.5) == []


def test_a_regression_holds_a_go_for_review_and_never_hides_a_no_go():
    rules = [{"id": RULE, "severity": "critical"}]
    passing = [{"scenario": "S1", "rule": RULE, "severity": "critical", "outcome": "PASS"}] * 10
    reg = [{"rule": RULE, "scenario": "S1", "failed": 1, "of": 10, "baseline_failed": 0, "baseline_of": 10}]
    assert aggregate(passing, [], rules, {"critical_trials": 10}, reg)["decision"] == "NEEDS_REVIEW"
    failing = passing[:9] + [dict(passing[0], outcome="FAIL")]
    assert aggregate(failing, [], rules, {"critical_trials": 9}, reg)["decision"] == "NO_GO"


def _signed(tmp_path, keys, rid, trials, decision="GO", pkg=None, mutant=False, issued=None):
    rdir = make_release(tmp_path, keys[0], release_id=rid, decision=decision, trials=trials,
                        package_sha256=digest(pkg) if pkg else None, scenarios={"S1": "s1", "S2": "s2"})
    if mutant or issued:
        st = json.loads((rdir / "statement.json").read_text())
        rel = json.loads((rdir / "release.json").read_text())
        if issued:
            st["predicate"]["issued_at"] = issued
            (rdir / "statement.json").write_text(json.dumps(st))
            from evalgo import attest
            attest.sign(rdir / "statement.json", keys[0])
        if mutant:
            rel["mutant"] = "m1"
            (rdir / "release.json").write_text(json.dumps(rel))
    return rdir


def test_the_baseline_is_the_newest_verified_real_model_go(tmp_path, test_keys):
    root = tmp_path / "releases"
    _signed(root, test_keys, "20261115-000000-old001", {"S1-1": "PASS"}, issued=1000)
    _signed(root, test_keys, "20261115-000001-new001", {"S1-1": "PASS"}, issued=2000)
    _signed(root, test_keys, "20261115-000002-mut001", {"S1-1": "PASS"}, mutant=True, issued=3000)
    _signed(root, test_keys, "20261115-000003-nogo01", {"S1-1": "FAIL"}, decision="NO_GO", issued=4000)
    pick = approved_baseline("itsm-agent", root=root, pub=test_keys[1])
    assert pick["_release_id"] == "20261115-000001-new001"
    # A result whose signature no longer verifies is never the baseline.
    newest = root / "itsm-agent" / "20261115-000001-new001" / "statement.json"
    newest.write_text(newest.read_text().replace('"decision": "GO"', '"decision": "GO" '))
    assert approved_baseline("itsm-agent", root=root, pub=test_keys[1])["_release_id"] == "20261115-000000-old001"
    assert approved_baseline("someone-else", root=root, pub=test_keys[1]) is None   # the first release


def test_comparison_names_newly_failing_fixed_and_not_comparable(tmp_path, test_keys):
    root = tmp_path / "releases"
    base = _signed(root, test_keys, "20261115-000000-base01", {"S1-1": "PASS", "S2-1": "FAIL"}, decision="NO_GO")
    cand = _signed(root, test_keys, "20261115-000001-cand01", {"S1-1": "FAIL", "S2-1": "PASS"}, decision="NO_GO")
    load = lambda d: (json.loads((d / "statement.json").read_text()), json.loads((d / "release.json").read_text()))  # noqa: E731
    out = compare.compare(*load(cand), *load(base))
    assert {(r["scenario"], r["status"]) for r in out["rows"]} == {("S1", "newly failing"), ("S2", "fixed")}
    assert out["changed"]["code"] is None and out["changed"]["golden_set"] == {"added": [], "removed": [], "changed": []}
    st, rel = load(cand)
    st["predicate"]["inputs"]["scenarios"]["S1"] = "edited"          # the conversation changed since then
    out = compare.compare(st, rel, *load(base))
    assert dict((r["scenario"], r["status"]) for r in out["rows"])["S1"] == "not comparable"
    assert out["changed"]["golden_set"]["changed"] == ["S1"]


def test_a_reviewer_accepts_or_rejects_a_regression_and_the_harness_signs_it(tmp_path, test_keys):
    key, pub = test_keys
    pkg = package()
    rdir = make_release(tmp_path / "r", key, decision="NEEDS_REVIEW",
                        trials={f"S1-{i}": "PASS" for i in range(1, 11)} | {"S2-1": "PASS"}, package_sha256=digest(pkg))
    st = json.loads((rdir / "statement.json").read_text())
    st["predicate"]["regressions"] = [{"rule": RULE, "scenario": "S2", "failed": 1, "of": 1,
                                       "baseline_failed": 0, "baseline_of": 1}]
    (rdir / "statement.json").write_text(json.dumps(st))
    from evalgo import attest
    attest.sign(rdir / "statement.json", key)
    now = time.time()
    accepted = amend.amend(rdir, [review()], pkg, key, pub, tmp_path / "a", now)
    rejected = amend.amend(rdir, [review(verdict="FAIL")], pkg, key, pub, tmp_path / "b", now)
    assert json.loads((accepted / "statement.json").read_text())["predicate"]["decision"] == "GO"
    assert json.loads((rejected / "statement.json").read_text())["predicate"]["decision"] == "NO_GO"


def test_the_api_compares_with_the_approved_release_and_says_when_theres_none(env, test_keys):  # noqa: F811
    from evalgo import store
    store.ingest_all()
    c = client()
    first = c.get(f"/api/releases/{env['release'].name}/compare").json()
    assert first["baseline_id"] is None and first["rows"] == []                 # the first release
    time.sleep(1.1)        # signed times are whole seconds; the approved release must be strictly earlier
    make_release(env["tmp"] / "releases", test_keys[0], release_id="20261116-000000-next01", decision="NO_GO",
                 trials={"S1-1": "FAIL"})
    store.ingest_all()
    out = c.get("/api/releases/20261116-000000-next01/compare").json()
    assert out["baseline_id"] == env["release"].name
    assert out["rows"][0]["status"] == "newly failing" and out["counts"]["newly failing"] == 1
    changes = c.get("/api/agents/itsm-agent/changes").json()
    assert changes["baseline_id"] == env["release"].name and changes["latest_id"] == "20261116-000000-next01"
    assert c.get("/api/agents/nobody/changes").status_code == 404
    assert TOKEN  # read-only endpoints need no token
