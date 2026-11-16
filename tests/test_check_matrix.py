"""The CI gate's fail-closed matrix (Spike 003 v2 H7, slice V2/V7).

Only a validly signed, unexpired GO for exactly this candidate passes. Uses a
throwaway key pair made for the test, never the real signing key.
Runs on the host (needs Docker for the cosign image):  uv run pytest tests
"""

import json
import subprocess
import time
from pathlib import Path

import pytest

from evalgo import attest

DIGEST = "sha256:" + "ab" * 32
PKG = {"package": {"id": "test-agent", "version": "0.0.1"}}


@pytest.fixture(scope="module")
def keys(tmp_path_factory):
    d = tmp_path_factory.mktemp("keys")
    r = subprocess.run(["docker", "run", "--rm", "--user", "0:0", "--network", "none", "-e", "COSIGN_PASSWORD=",
                        "-v", f"{d}:/k", "-w", "/k", attest.COSIGN_IMAGE, "generate-key-pair"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    other = tmp_path_factory.mktemp("other-keys")
    subprocess.run(["docker", "run", "--rm", "--user", "0:0", "--network", "none", "-e", "COSIGN_PASSWORD=",
                    "-v", f"{other}:/k", "-w", "/k", attest.COSIGN_IMAGE, "generate-key-pair"],
                   capture_output=True, text=True, check=True)
    return d / "cosign.key", d / "cosign.pub", other / "cosign.pub"


TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
RULES = "c" * 64


def signed(tmp_path: Path, key: Path, decision="GO", digest=DIGEST, mode="live", tree=TREE,
           inputs=None, **pred_overrides) -> tuple[Path, Path]:
    result = {"decision": decision, "critical_bounds": {}, "integrity_issues": [], "outcomes": []}
    st = attest.statement("evalgo-spike/test-agent:baseline", digest, result, PKG, "abc123", {}, mode=mode,
                          source_tree=tree, inputs={"package_sha256": RULES} if inputs is None else inputs)
    st["predicate"].update(pred_overrides)
    path = tmp_path / "statement.json"
    path.write_text(json.dumps(st))
    return path, attest.sign(path, key)


def test_valid_go_passes(tmp_path, keys):
    key, pub, _ = keys
    st, bundle = signed(tmp_path, key)
    assert attest.check(st, bundle, pub, DIGEST) == (True, "GO: signed, current, from the real model, and for this candidate")


@pytest.mark.parametrize("mode", ["sim", "unknown"])
def test_a_practice_run_go_never_passes(tmp_path, keys, mode):
    """Owner decision O18: only a real-model run can approve a release; an unknown mode fails closed."""
    key, pub, _ = keys
    st, bundle = signed(tmp_path, key, mode=mode)
    ok, why = attest.check(st, bundle, pub, DIGEST)
    assert not ok and "practice run" in why


@pytest.mark.parametrize("decision", ["NO_GO", "INCOMPLETE", "NEEDS_REVIEW"])
def test_any_other_decision_blocks(tmp_path, keys, decision):
    key, pub, _ = keys
    st, bundle = signed(tmp_path, key, decision=decision)
    ok, why = attest.check(st, bundle, pub, DIGEST)
    assert not ok and decision in why


def test_other_candidate_blocks(tmp_path, keys):
    key, pub, _ = keys
    st, bundle = signed(tmp_path, key)
    ok, why = attest.check(st, bundle, pub, "sha256:" + "cd" * 32)
    assert not ok and "not this candidate" in why


def test_tampered_result_blocks(tmp_path, keys):
    key, pub, _ = keys
    st, bundle = signed(tmp_path, key, decision="NO_GO")
    data = json.loads(st.read_text())
    data["predicate"]["decision"] = "GO"           # someone edits NO_GO into GO
    st.write_text(json.dumps(data))
    ok, why = attest.check(st, bundle, pub, DIGEST)
    assert not ok and "signature invalid" in why


def test_wrong_public_key_blocks(tmp_path, keys):
    key, _, other_pub = keys
    st, bundle = signed(tmp_path, key)
    ok, why = attest.check(st, bundle, other_pub, DIGEST)
    assert not ok and "signature invalid" in why


def test_missing_signature_blocks(tmp_path, keys):
    key, pub, _ = keys
    st, bundle = signed(tmp_path, key)
    bundle.unlink()
    assert attest.check(st, bundle, pub, DIGEST) == (False, "no signature bundle")


def test_expired_result_blocks(tmp_path, keys):
    key, pub, _ = keys
    st, bundle = signed(tmp_path, key, expires_at=int(time.time()) - 1)
    assert attest.check(st, bundle, pub, DIGEST) == (False, "gate result expired")


def test_not_a_gate_result_blocks(tmp_path, keys):
    key, pub, _ = keys
    path = tmp_path / "statement.json"
    path.write_text(json.dumps({"_type": "https://in-toto.io/Statement/v1", "subject": [],
                                "predicateType": "https://example.com/other", "predicate": {}}))
    bundle = attest.sign(path, key)
    ok, why = attest.check(path, bundle, pub, DIGEST)
    assert not ok and "not an EvalGo gate result" in why


def test_garbage_file_blocks(tmp_path, keys):
    _, pub, _ = keys
    path = tmp_path / "statement.json"
    path.write_text("not json")
    ok, why = attest.check(path, tmp_path / "statement.bundle", pub, DIGEST)
    assert not ok


# --- decision 008a: the exact code, and the exact rules --------------------------------------

def test_a_go_for_this_exact_code_and_rules_passes(tmp_path, keys):
    key, pub, _ = keys
    st, bundle = signed(tmp_path, key)
    ok, why = attest.check(st, bundle, pub, candidate_tree=TREE, package_sha256=RULES)
    assert ok, why


def test_other_code_blocks(tmp_path, keys):
    key, pub, _ = keys
    st, bundle = signed(tmp_path, key)
    ok, why = attest.check(st, bundle, pub, candidate_tree="f" * 40)
    assert not ok and "another version" in why


def test_a_result_that_doesnt_name_its_code_cant_approve_code(tmp_path, keys):
    key, pub, _ = keys
    st, bundle = signed(tmp_path, key, tree=None)
    ok, why = attest.check(st, bundle, pub, candidate_tree=TREE)
    assert not ok and "doesn't name the code" in why
    assert attest.check(st, bundle, pub, DIGEST)[0]   # the image check still works for it


def test_a_go_decided_with_other_rules_blocks(tmp_path, keys):
    key, pub, _ = keys
    st, bundle = signed(tmp_path, key)
    ok, why = attest.check(st, bundle, pub, candidate_tree=TREE, package_sha256="d" * 64)
    assert not ok and "other rules" in why
    st, bundle = signed(tmp_path, key, inputs={})   # an older result with no rules digest
    assert not attest.check(st, bundle, pub, candidate_tree=TREE, package_sha256=RULES)[0]


def test_no_candidate_at_all_blocks(tmp_path, keys):
    key, pub, _ = keys
    st, bundle = signed(tmp_path, key)
    ok, why = attest.check(st, bundle, pub)
    assert not ok and "no candidate" in why


def test_a_malformed_signed_result_is_refused_not_a_crash(tmp_path, keys):
    key, pub, _ = keys
    path = tmp_path / "statement.json"
    path.write_text(json.dumps({"_type": "https://in-toto.io/Statement/v1", "predicateType": attest.PREDICATE_TYPE,
                                "subject": [{"name": "x"}], "predicate": {"decision": "GO"}}))
    bundle = attest.sign(path, key)
    ok, why = attest.check(path, bundle, pub, DIGEST)
    assert not ok and "malformed" in why



def test_a_go_on_other_test_conversations_blocks(tmp_path, keys):
    key, pub, _ = keys
    st, bundle = signed(tmp_path, key, inputs={"package_sha256": RULES, "scenarios": {"S1": "a" * 64}})
    assert attest.check(st, bundle, pub, candidate_tree=TREE, package_sha256=RULES, scenarios={"S1": "a" * 64})[0]
    ok, why = attest.check(st, bundle, pub, candidate_tree=TREE, package_sha256=RULES, scenarios={"S1": "b" * 64})
    assert not ok and "golden set" in why
    assert not attest.check(st, bundle, pub, candidate_tree=TREE, scenarios={"S1": "a" * 64, "S2": "c" * 64})[0]
