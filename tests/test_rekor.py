"""The transparency log (G8, opt-in): with EVALGO_REKOR_URL and EVALGO_REKOR_PUBKEY set, every
signature is recorded in the log and every check requires its entry. Runs only when a local Rekor
answers at EVALGO_TEST_REKOR_URL (default http://127.0.0.1:3000); otherwise skipped, and says so."""

import json
import os
import urllib.request

import pytest

from evalgo import attest

URL = os.environ.get("EVALGO_TEST_REKOR_URL", "http://127.0.0.1:3000")


def _rekor_up() -> bool:
    try:
        with urllib.request.urlopen(f"{URL}/api/v1/log", timeout=3) as r:
            return r.status == 200
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not _rekor_up(), reason="no local Rekor running")


def test_with_the_log_on_a_signature_is_logged_and_checks_require_the_entry(tmp_path, test_keys, monkeypatch):
    key, pub = test_keys
    rpub = tmp_path / "rekor.pub"
    rpub.write_bytes(urllib.request.urlopen(f"{URL}/api/v1/log/publicKey", timeout=5).read())
    st = tmp_path / "statement.json"
    st.write_text(json.dumps({"_type": "https://in-toto.io/Statement/v1", "predicate": {"issued_at": 1}}))
    unlogged = tmp_path / "unlogged.json"
    unlogged.write_text(st.read_text())
    attest.sign(unlogged, key)                                              # before the log was on
    monkeypatch.setenv("EVALGO_REKOR_URL", URL)
    monkeypatch.setenv("EVALGO_REKOR_PUBKEY", str(rpub))
    size = json.loads(urllib.request.urlopen(f"{URL}/api/v1/log", timeout=5).read())["treeSize"]
    attest.sign(st, key)
    assert json.loads(urllib.request.urlopen(f"{URL}/api/v1/log", timeout=5).read())["treeSize"] == size + 1
    assert attest.verify_signature(st, st.with_suffix(".bundle"), pub)[0]
    ok, why = attest.verify_signature(unlogged, unlogged.with_suffix(".bundle"), pub)
    assert not ok and "transparency log" in why                             # never logged: refused
    st.write_text(json.dumps({"_type": "https://in-toto.io/Statement/v1", "predicate": {"issued_at": 2}}))
    assert not attest.verify_signature(st, st.with_suffix(".bundle"), pub)[0]  # tampered: refused


def test_the_log_is_off_unless_both_settings_are_given(monkeypatch):
    monkeypatch.setenv("EVALGO_REKOR_URL", URL)
    monkeypatch.delenv("EVALGO_REKOR_PUBKEY", raising=False)
    assert attest.rekor() is None
