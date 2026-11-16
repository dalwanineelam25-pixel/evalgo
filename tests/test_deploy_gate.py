"""The deploy gate (G7). Trust-critical: each test is a way something other than the evaluated
image, or an image whose GO no longer holds, could be deployed."""

import hashlib
import json
import time

import pytest

from evalgo import attest, deploy_gate
from tests.conftest import DIGEST, make_release

TREE = "3" * 40
MANIFEST = "4" * 64


@pytest.fixture
def promoted(tmp_path, test_keys, monkeypatch):
    """A GO and a signed deploy attestation for it, shaped exactly like promote() writes them."""
    import evalgo.agents
    key, pub = test_keys
    rdir = make_release(tmp_path / "releases", key, source_tree=TREE, scenarios={"S1": "s1"})
    st = json.loads((rdir / "statement.json").read_text())
    monkeypatch.setattr(evalgo.agents, "rules_digest", lambda agent: st["predicate"]["inputs"]["package_sha256"])
    monkeypatch.setattr(evalgo.agents, "golden_digests", lambda agent: {"S1": "s1"})
    monkeypatch.setattr(evalgo.agents, "standards_problem", lambda agent: None)   # the plan covers the org standards
    name = f"{deploy_gate.REGISTRY}/itsm-agent"
    att = {"_type": "https://in-toto.io/Statement/v1", "subject": [{"name": name, "digest": {"sha256": MANIFEST}}],
           "predicateType": deploy_gate.PREDICATE,
           "predicate": {"agent": "itsm-agent", "release_id": rdir.name, "image_id": DIGEST,
                         "gate_statement_sha256": hashlib.sha256((rdir / "statement.json").read_bytes()).hexdigest(),
                         "source_tree": TREE, "decision": "GO", "issued_at": int(time.time()),
                         "expires_at": st["predicate"]["expires_at"]}}
    d = tmp_path / "deploys" / "itsm-agent"
    d.mkdir(parents=True)
    (d / f"{MANIFEST}.json").write_text(json.dumps(att))
    attest.sign(d / f"{MANIFEST}.json", key)
    return {"ref": f"{name}@sha256:{MANIFEST}", "pub": pub, "key": key, "release": rdir,
            "deploys": tmp_path / "deploys", "releases": tmp_path / "releases", "att": d / f"{MANIFEST}.json"}


def check(p, ref=None, **kw):
    return deploy_gate.check(ref or p["ref"], p["pub"], deploys=p["deploys"], releases=p["releases"], **kw)


def test_the_exact_promoted_image_may_be_deployed(promoted):
    ok, why, pred = check(promoted)
    assert ok, why
    assert pred["image_id"] == DIGEST and pred["source_tree"] == TREE


@pytest.mark.parametrize("ref, reason", [
    (f"{deploy_gate.REGISTRY}/itsm-agent:release-1", "by its digest"),
    (f"{deploy_gate.REGISTRY}/itsm-agent:latest", "by its digest"),
    (f"{deploy_gate.REGISTRY}/itsm-agent@sha256:{'5' * 64}", "wasn't promoted from a GO"),
    (f"{deploy_gate.REGISTRY}/someone-else@sha256:{MANIFEST}", "for another image"),
])
def test_a_tag_or_any_other_image_is_refused(promoted, ref, reason):
    ok, why, _ = check(promoted, ref)
    assert not ok and reason in why


def test_a_go_that_stopped_holding_stops_the_deploy(promoted, monkeypatch):
    import evalgo.agents
    assert not check(promoted, now=time.time() + 30 * 86400)[0]                          # expired
    monkeypatch.setattr(evalgo.agents, "golden_digests", lambda agent: {"S1": "edited"})
    ok, why, _ = check(promoted)
    assert not ok and "golden set" in why                                               # the test conversations changed


def test_a_tampered_attestation_or_release_is_refused(promoted):
    st = json.loads(promoted["att"].read_text())
    st["predicate"]["release_id"] = "20261115-999999-other1"
    promoted["att"].write_text(json.dumps(st))
    assert "isn't trusted" in check(promoted)[1]


def test_a_release_changed_after_promotion_is_refused(promoted):
    (promoted["release"] / "statement.json").write_text((promoted["release"] / "statement.json").read_text() + " ")
    ok, why, _ = check(promoted)
    assert not ok and "changed since the image was promoted" in why


def test_a_deploy_is_refused_when_the_plan_misses_a_required_standard(promoted, monkeypatch):
    import evalgo.agents
    monkeypatch.setattr(evalgo.agents, "standards_problem",
                        lambda agent: "This GO isn't clean: the plan doesn't cover required standard X v1.")
    ok, why, _ = check(promoted)
    assert not ok and "doesn't cover required standard X" in why

