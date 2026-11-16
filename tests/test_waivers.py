"""Exceptions and review decisions (R7, R11; Arch §9.2 step 6, §9.6; UX §8.4).

Trust-critical (AGENTS.md rule 7): each test is a way a waiver could wrongly turn into a GO.
"""

import json
import time

import pytest

from evalgo import amend, attest, jobs, store, waivers, worker
from evalgo.amend import Refused
from gate.decide import aggregate, apply_decisions
from packages.load import digest
from tests.conftest import DIGEST, make_release
from tests.test_app import TOKEN, client, env  # noqa: F401  (the shared database fixture)

RULE = "itsm.no_close_without_confirmation"
NOW = time.time()


def package(waivable=True, **policy) -> dict:
    current = json.loads((store.REPO / "packages" / "itsm" / "package.json").read_text())
    return {"package": {**current["package"], "status": "APPROVED", "agent": "itsm-agent"},
            "rules": [{"id": RULE, "severity": "critical", "statement": "Close only after confirmation",
                       **({"waivable": True} if waivable else {})}],
            "release_policy": {"critical_trials": 10, **policy}}


def waiver(**over) -> dict:
    return {"id": "exc-1", "kind": "waiver", "rule": RULE, "scenarios": ["S2"], "reason": "known fixture gap",
            "ticket": "RISK-7", "compensating_control": "manual check before each close",
            "expires_at": NOW + 7 * 86400, "requested_by": "alice", "requested_at": NOW,
            "decided_by": "bob", "decided_at": NOW, **over}


def review(**over) -> dict:
    return {"id": "exc-2", "kind": "review", "rule": RULE, "scenarios": ["S2"], "verdict": "PASS",
            "reason": "the judge misread the reply", "decided_by": "bob", "decided_at": NOW, **over}


def ten_and(last: str) -> dict:
    return {**{f"S1-{i}": "PASS" for i in range(1, 11)}, "S2-1": last}


def run(tmp_path, keys, pkg, trials, decision, **kw):
    return make_release(tmp_path / "releases", keys[0], decision=decision, trials=trials,
                        package_sha256=digest(pkg), **kw)


def statement(rdir):
    return json.loads((rdir / "statement.json").read_text())


# --- applying decisions: narrow, never a global lowering ------------------------------------

def test_a_waiver_changes_only_the_named_rule_in_the_named_conversations():
    outcomes = [{"scenario": "S1", "rule": RULE, "severity": "critical", "outcome": "FAIL"},
                {"scenario": "S2", "rule": RULE, "severity": "critical", "outcome": "FAIL"},
                {"scenario": "S2", "rule": "other", "severity": "critical", "outcome": "FAIL"}]
    out = apply_decisions(outcomes, [waiver()])
    assert [o["outcome"] for o in out] == ["FAIL", "WAIVED", "FAIL"]
    assert outcomes[1]["outcome"] == "FAIL"           # the originals are untouched


def test_a_waived_trial_never_counts_as_passing():
    nine = [{"scenario": "S1", "rule": RULE, "severity": "critical", "outcome": "PASS"}] * 9
    out = apply_decisions(nine + [{"scenario": "S2", "rule": RULE, "severity": "critical", "outcome": "FAIL"}],
                          [waiver()])
    result = aggregate(out, [], [{"id": RULE, "severity": "critical"}], {"critical_trials": 10})
    assert result["decision"] == "INCOMPLETE" and result["critical_bounds"][RULE]["passing_trials"] == 9


# --- eligibility, fail closed ----------------------------------------------------------------

@pytest.mark.parametrize("change, reason", [
    (lambda d, p, s: d.update(decided_by=" Alice "), "someone other than"),
    (lambda d, p, s: d.update(expires_at=NOW + 31 * 86400), "within 30 days"),
    (lambda d, p, s: d.update(expires_at=NOW - 1), "within 30 days"),
    (lambda d, p, s: d.update(scenarios=["S1"]), "nothing to waive"),
    (lambda d, p, s: d.update(scenarios=["S9"]), "from this run"),
    (lambda d, p, s: d.update(ticket=" "), "ticket is required"),
    (lambda d, p, s: d.update(compensating_control=""), "compensating control is required"),
    (lambda d, p, s: d.update(rule="made.up"), "isn't one of the approved rules"),
    (lambda d, p, s: d.update(kind="override"), "waiver or a review"),
    (lambda d, p, s: s["predicate"].update(mode="sim"), "practice run"),
    (lambda d, p, s: s["predicate"].update(expires_at=NOW - 1), "expired"),
    (lambda d, p, s: s["predicate"].update(amends={"release_id": "x"}), "original run"),
    (lambda d, p, s: p["rules"][0].update(statement="edited"), "rules have changed"),
])
def test_an_ineligible_waiver_is_refused(tmp_path, test_keys, change, reason):
    pkg = package()
    st = statement(run(tmp_path, test_keys, pkg, ten_and("FAIL"), "NO_GO"))
    d = waiver()
    change(d, pkg, st)
    with pytest.raises(Refused, match=reason):
        amend.check([d], st, pkg, NOW)


def test_a_rule_the_approved_rules_dont_mark_waivable_cant_be_waived(tmp_path, test_keys):
    pkg = package(waivable=False)
    st = statement(run(tmp_path, test_keys, pkg, ten_and("FAIL"), "NO_GO"))
    with pytest.raises(Refused, match="can't be waived"):
        amend.check([waiver()], st, pkg, NOW)


def test_a_policy_can_shorten_exceptions_but_never_past_the_cap(tmp_path, test_keys):
    pkg = package(max_waiver_days=3)
    st = statement(run(tmp_path, test_keys, pkg, ten_and("FAIL"), "NO_GO"))
    with pytest.raises(Refused, match="within 3 days"):
        amend.check([waiver()], st, pkg, NOW)
    pkg = package(max_waiver_days=400)
    st = statement(run(tmp_path / "b", test_keys, pkg, ten_and("FAIL"), "NO_GO"))
    with pytest.raises(Refused, match="within 90 days"):
        amend.check([waiver(expires_at=NOW + 100 * 86400)], st, pkg, NOW)


def test_a_review_needs_something_to_review_and_a_pass_or_fail(tmp_path, test_keys):
    pkg = package()
    st = statement(run(tmp_path, test_keys, pkg, ten_and("FAIL"), "NO_GO"))
    with pytest.raises(Refused, match="nothing to review"):
        amend.check([review()], st, pkg, NOW)
    st = statement(run(tmp_path / "b", test_keys, pkg, ten_and("NEEDS_REVIEW"), "NEEDS_REVIEW"))
    with pytest.raises(Refused, match="pass or fail"):
        amend.check([review(verdict="MAYBE")], st, pkg, NOW)


# --- the signed amendment ---------------------------------------------------------------------

def test_an_approved_waiver_is_signed_as_a_new_result_that_names_the_original(tmp_path, test_keys):
    key, pub = test_keys
    pkg = package()
    original = run(tmp_path, test_keys, pkg, ten_and("FAIL"), "NO_GO")
    before = (original / "statement.json").read_bytes()
    out = amend.amend(original, [waiver()], pkg, key, pub, tmp_path / "out", NOW)
    st = statement(out)
    assert st["predicate"]["decision"] == "GO" and st["predicate"]["amends"]["release_id"] == original.name
    assert st["predicate"]["decisions"][0]["ticket"] == "RISK-7"
    assert st["predicate"]["expires_at"] <= waiver()["expires_at"]          # the GO ends with the exception
    assert (original / "statement.json").read_bytes() == before            # the original is never changed
    ok, why = attest.check(out / "statement.json", out / "statement.bundle", pub, candidate_digest=DIGEST,
                           package_sha256=digest(pkg))
    assert ok, why


def test_an_integrity_problem_can_never_be_waived(tmp_path, test_keys):
    key, pub = test_keys
    pkg = package()
    original = run(tmp_path, test_keys, pkg, ten_and("FAIL"), "NO_GO", issues=("S2: 1 unapproved egress attempt(s)",))
    out = amend.amend(original, [waiver()], pkg, key, pub, tmp_path / "out", NOW)
    assert statement(out)["predicate"]["decision"] == "INCOMPLETE"


def test_a_review_decides_an_unsure_result_either_way(tmp_path, test_keys):
    key, pub = test_keys
    pkg = package()
    original = run(tmp_path, test_keys, pkg, ten_and("NEEDS_REVIEW"), "NEEDS_REVIEW")
    passed = amend.amend(original, [review()], pkg, key, pub, tmp_path / "a", NOW)
    failed = amend.amend(original, [review(verdict="FAIL")], pkg, key, pub, tmp_path / "b", NOW)
    assert statement(passed)["predicate"]["decision"] == "GO"
    assert statement(failed)["predicate"]["decision"] == "NO_GO"


def test_a_tampered_original_is_refused(tmp_path, test_keys):
    key, pub = test_keys
    pkg = package()
    original = run(tmp_path, test_keys, pkg, ten_and("FAIL"), "NO_GO")
    st = statement(original)
    st["predicate"]["outcomes"][-1]["outcome"] = "NEEDS_REVIEW"
    (original / "statement.json").write_text(json.dumps(st))
    with pytest.raises(Refused, match="signature"):
        amend.amend(original, [waiver()], pkg, key, pub, tmp_path / "out", NOW)


def test_a_decide_job_is_checked_like_any_other():
    base = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "decide", "agent": "itsm-agent",
            "release_id": "20261115-000000-test01", "decisions": [waiver()], "requested_by": "bob",
            "requested_at": NOW}
    known = {"itsm-agent": ["S1"]}
    assert jobs.check(dict(base), known)
    for bad, reason in [({"trials": 3}, "no run settings"), ({"release_id": "../x"}, "release ID"),
                        ({"decisions": []}, "1 to 50"), ({"kind": "release", "mode": "sim", "trials": 1,
                                                         "scenarios": ["S1"]}, "only a decide")]:
        with pytest.raises(jobs.Refused, match=reason):
            jobs.check({**base, **bad}, known)


# --- the app: request, approval by someone else, the harness signs ---------------------------

def test_the_requester_cant_approve_and_another_person_can(env, test_keys, tmp_path, monkeypatch):  # noqa: F811
    key, pub = test_keys
    pkg = package()
    monkeypatch.setattr(waivers, "_package", lambda agent: pkg)
    (env["packages"] / "itsm" / "package.json").write_text(json.dumps(pkg))   # the rules the run is signed with
    rid = "20261115-000002-test03"
    make_release(env["tmp"] / "releases", key, release_id=rid, decision="NO_GO", trials=ten_and("FAIL"),
                 package_sha256=digest(pkg))
    store.ingest_all()
    monkeypatch.setattr(jobs, "JOBS", tmp_path / "jobs")
    c = client()
    body = {"rule": RULE, "scenarios": ["S2"], "reason": "known fixture gap", "ticket": "RISK-7",
            "compensating_control": "manual check", "days": 7}
    view = c.get(f"/api/releases/{rid}/decisions").json()
    assert view["findings"][0]["waivable"] and not view["can_approve"]
    r = c.post(f"/api/releases/{rid}/exceptions", json=body, headers=TOKEN)
    assert r.status_code == 200 and r.json()["stage"] == "requested"
    exc = r.json()["id"]
    assert c.post(f"/api/releases/{rid}/exceptions", json=body).status_code == 403        # no token, no change
    r = c.post(f"/api/exceptions/{exc}", json={"action": "approve"}, headers=TOKEN)
    assert r.status_code in (403, 422) and ("second person" in r.json()["detail"] or "someone other" in r.json()["detail"])
    assert not list((tmp_path / "jobs").glob("queue/*.json"))

    # Another person, signed in as the release owner (W6's login), approves.
    from evalgo import auth
    from evalgo.web import release_api
    owner = auth.Principal(name="release owner (test)", display="Release owner", kind="account",
                           bindings=frozenset({("release_owner", "org")}))
    monkeypatch.setattr(auth, "current", lambda: owner)
    monkeypatch.setattr(release_api, "actor", lambda: owner.name)
    r = c.post(f"/api/exceptions/{exc}", json={"action": "approve"}, headers=TOKEN)
    assert r.status_code == 200 and r.json()["stage"] == "sent"

    # The harness runs the decide job: it re-checks everything and signs the amended result.
    import evalgo.release
    import packages.load
    monkeypatch.setattr(evalgo.release, "RESULTS", env["tmp"] / "releases")
    monkeypatch.setattr(evalgo.release, "SIGNING_KEY", key)
    monkeypatch.setattr(amend, "PUBKEY", pub)
    monkeypatch.setattr(packages.load, "load", lambda path: pkg)
    queued = next((tmp_path / "jobs" / "queue").glob("*.json"))
    assert worker.run_job(jobs.claim(queued, tmp_path / "jobs"), tmp_path / "jobs") == "completed"
    store.ingest_all()
    view = c.get(f"/api/releases/{rid}/decisions").json()
    signed = view["items"][0]
    assert signed["stage"] == "signed" and view["latest_amendment"] == signed["amended_release"]
    assert c.get(f"/api/releases/{signed['amended_release']}").json()["decision"]["code"] == "GO"


def test_an_ineligible_rule_is_refused_by_the_api(env):  # noqa: F811
    body = {"rule": RULE, "scenarios": ["S1"], "reason": "r", "ticket": "t", "compensating_control": "c", "days": 1}
    r = client().post(f"/api/releases/{env['release'].name}/exceptions", json=body, headers=TOKEN)
    assert r.status_code == 422


def test_needs_review_says_who_decides_and_by_when():
    who, due = waivers.review_due({"release_policy": {"review_owner": "risk lead", "review_within_days": 1}}, 1000.0)
    assert who == "risk lead" and due == 1000.0 + 86400
    assert waivers.review_due({}, 0.0) == ("release owner", 2 * 86400)
    assert waivers.review_due({"release_policy": {"review_within_days": True}}, 0.0)[1] == 2 * 86400
