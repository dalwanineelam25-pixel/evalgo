"""Key rotation and revocation (G8). Trust-critical: each test is a way an old or bad signature
could wrongly count, or an honest one wrongly stop counting."""

import hashlib
import json
import shutil
import subprocess

import pytest

from evalgo import attest, keyring
from tests.conftest import DIGEST, make_release


@pytest.fixture(scope="module")
def two_keys(tmp_path_factory):
    out = []
    for name in ("a", "b"):
        d = tmp_path_factory.mktemp(f"key-{name}")
        r = subprocess.run(["docker", "run", "--rm", "--user", "0:0", "--network", "none", "-e", "COSIGN_PASSWORD=",
                            "-v", f"{d.resolve()}:/k", "-w", "/k", attest.COSIGN_IMAGE, "generate-key-pair"],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        out.append((d / "cosign.key", d / "cosign.pub"))
    return out


def ring(tmp_path, keys, **k1) -> "Path":  # noqa: F821
    d = tmp_path / "keys"
    d.mkdir(exist_ok=True)
    shutil.copy(keys[0][1], d / "evalgo.pub")
    shutil.copy(keys[1][1], d / "evalgo-k2.pub")
    data = {"keys": [{"id": "k1", "pub": "evalgo.pub", "from": 0, "until": 2000, "revoked_at": None, **k1},
                     {"id": "k2", "pub": "evalgo-k2.pub", "from": 2000, "until": None, "revoked_at": None}],
            "revoked_statements": []}
    (d / "ring.json").write_text(json.dumps(data))
    return d / "ring.json"


def signed(tmp_path, key, issued, rid):
    rdir = make_release(tmp_path / "r", key, release_id=rid)
    st = json.loads((rdir / "statement.json").read_text())
    st["predicate"]["issued_at"] = issued
    (rdir / "statement.json").write_text(json.dumps(st))
    attest.sign(rdir / "statement.json", key)
    return rdir


def ok(rdir, trust):
    return attest.verify(rdir / "statement.json", rdir / "statement.bundle", trust)


def test_after_rotation_old_results_still_count_and_new_ones_need_the_new_key(tmp_path, two_keys):
    trust = ring(tmp_path, two_keys)
    old = signed(tmp_path, two_keys[0][0], 1000, "20261115-000000-old001")
    new = signed(tmp_path, two_keys[1][0], 3000, "20261115-000001-new001")
    late = signed(tmp_path, two_keys[0][0], 3000, "20261115-000002-late01")    # the retired key, after it retired
    assert ok(old, trust) == (True, "signature verified (key k1)")
    assert ok(new, trust) == (True, "signature verified (key k2)")
    assert ok(late, trust)[0] is False and "outside the time it was in use" in ok(late, trust)[1]


def test_a_revoked_key_never_counts_again_whatever_date_it_signed(tmp_path, two_keys):
    trust = ring(tmp_path, two_keys, revoked_at=1500)
    old = signed(tmp_path, two_keys[0][0], 1000, "20261115-000000-old001")
    assert ok(old, trust)[0] is False and "revoked" in ok(old, trust)[1]


def test_a_revoked_result_stops_counting_and_the_gate_refuses_it(tmp_path, two_keys):
    trust = ring(tmp_path, two_keys)
    rdir = signed(tmp_path, two_keys[1][0], 3000, "20261115-000001-new001")
    sha = hashlib.sha256((rdir / "statement.json").read_bytes()).hexdigest()
    keyring.revoke_statement(sha, trust)
    assert ok(rdir, trust) == (False, "this result was revoked")
    passed, why = attest.check(rdir / "statement.json", rdir / "statement.bundle", trust, candidate_digest=DIGEST,
                               now=3001)
    assert passed is False and "revoked" in why


def test_an_unreadable_or_empty_ring_trusts_nothing(tmp_path, two_keys):
    trust = ring(tmp_path, two_keys)
    rdir = signed(tmp_path, two_keys[1][0], 3000, "20261115-000001-new001")
    trust.write_text("{not json")
    assert ok(rdir, trust)[0] is False
    trust.write_text(json.dumps({"keys": []}))
    assert ok(rdir, trust)[0] is False
    trust.write_text(json.dumps({"keys": [{"id": "x", "pub": "../../etc/passwd", "from": 0}]}))
    assert ok(rdir, trust) == (False, "no key EvalGo trusts verifies this signature")


def test_revoking_a_key_and_checking_inputs(tmp_path, two_keys):
    trust = ring(tmp_path, two_keys)
    data = keyring.revoke_key("k2", trust, now=5000)
    assert next(k for k in data["keys"] if k["id"] == "k2")["revoked_at"] == 5000
    with pytest.raises(SystemExit):
        keyring.revoke_key("k9", trust)
    with pytest.raises(SystemExit):
        keyring.revoke_statement("not-a-digest", trust)


def test_rotate_makes_a_new_key_retires_the_old_one_and_both_kinds_of_result_verify(tmp_path, two_keys):
    keys = tmp_path / "keys"
    keys.mkdir()
    shutil.copy(two_keys[0][1], keys / "evalgo.pub")
    trust = keys / "ring.json"
    private = tmp_path / "etc"
    private.mkdir()
    shutil.copy(two_keys[0][0], private / "cosign.key")
    before = signed(tmp_path, private / "cosign.key", 1000, "20261115-000000-old001")
    data = keyring.rotate(trust, private, now=2000)
    assert [k["id"] for k in data["keys"]] == ["k1", "k2"] and data["keys"][0]["until"] == 2000
    assert (private / "retired" / "k1.key").exists() and (keys / "evalgo-k2.pub").exists()
    new_key = private / "cosign.key"
    assert new_key.read_bytes() != (private / "retired" / "k1.key").read_bytes()
    # Sign from a fresh path: the Mac's Docker file sharing can briefly serve a just-replaced file's
    # old bytes (in the VM, rotation and signing share one local disk).
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    shutil.copy(new_key, fresh / "cosign.key")
    after = signed(tmp_path, fresh / "cosign.key", 3000, "20261115-000001-new001")
    assert ok(before, trust) == (True, "signature verified (key k1)")
    assert ok(after, trust) == (True, "signature verified (key k2)")
