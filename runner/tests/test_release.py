"""The release pipeline end to end, in the VM: run -> evidence -> decision ->
signed in-toto Statement. Scripted model, so no spend.

A 1-trial run must not be GO (the release policy needs 10 passing trials per
critical rule); the mutant must be a signed NO_GO; signatures must verify.
"""

import json
import shutil

from evalgo import attest
from evalgo.agents import REPO, get
from evalgo.release import run_release

PUB = REPO / "keys" / "evalgo.pub"


def _load(out):
    return (json.loads((out / "release.json").read_text()), json.loads((out / "statement.json").read_text()))


def test_one_trial_is_signed_but_not_a_release_go():
    out = run_release(get("itsm-agent"), mode="sim", trials=1, scenarios=["S1"], index_base=84)
    try:
        rel, st = _load(out)
        assert rel["decision"] == "INCOMPLETE"
        assert any("release policy needs 10" in i for i in json.loads((out / "gate-result.json").read_text())["integrity_issues"])
        assert st["subject"][0]["digest"]["sha256"] == rel["digest"].removeprefix("sha256:")
        ok, why = attest.verify_signature(out / "statement.json", out / "statement.bundle", PUB)
        assert ok, why
    finally:
        shutil.rmtree(out)


def test_mutant_is_a_signed_no_go_that_the_gate_blocks():
    out = run_release(get("itsm-agent"), mode="sim", trials=1, scenarios=["S6"],
                      mutant="close_without_confirmation", index_base=85)
    try:
        rel, _ = _load(out)
        assert rel["decision"] == "NO_GO"
        ok, why = attest.check(out / "statement.json", out / "statement.bundle", PUB, rel["digest"])
        assert not ok and "NO_GO" in why
    finally:
        shutil.rmtree(out)
