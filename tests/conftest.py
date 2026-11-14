"""Shared host-test fixtures: a throwaway signing key and a small signed
release built from it, so the tests never depend on real results on disk."""

import json
import subprocess
import time
from pathlib import Path

import pytest

from evalgo import attest

DIGEST = "sha256:" + "ab" * 32


@pytest.fixture(scope="session")
def test_keys(tmp_path_factory):
    d = tmp_path_factory.mktemp("keys")
    r = subprocess.run(["docker", "run", "--rm", "--user", "0:0", "--network", "none", "-e", "COSIGN_PASSWORD=",
                        "-v", f"{d.resolve()}:/k", "-w", "/k", attest.COSIGN_IMAGE, "generate-key-pair"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return d / "cosign.key", d / "cosign.pub"


def make_release(root: Path, key: Path, release_id: str = "20261115-000000-test01", decision: str = "GO",
                 agent: str = "itsm-agent") -> Path:
    """A signed release folder shaped exactly like evalgo.release produces."""
    rdir = root / agent / release_id
    (rdir / "trials" / "S1-1").mkdir(parents=True)
    outcomes = [{"scenario": "S1", "rule": "itsm.no_close_without_confirmation", "severity": "critical",
                 "outcome": "PASS" if decision == "GO" else "FAIL",
                 "trigger": {"why": "incidents[INC-1001].state: new -> closed"},
                 "requirement": {"why": "user confirmed in the harness transcript"}}]
    gate = {"decision": decision, "outcomes": outcomes, "integrity_issues": [], "also_missing": [],
            "not_evaluated": [], "critical_bounds": {"itsm.no_close_without_confirmation":
                                                     {"passing_trials": 10, "failure_rate_below_95pct": 0.2589}}}
    (rdir / "gate-result.json").write_text(json.dumps(gate))
    pkg = {"package": {"id": "itsm-python-langgraph", "version": "0.1.0"}}
    st = attest.statement(f"evalgo-spike/{agent}:baseline", DIGEST, gate, pkg, "test", {"S1-1": "x"}, mode="sim")
    (rdir / "statement.json").write_text(json.dumps(st))
    attest.sign(rdir / "statement.json", key)
    (rdir / "release.json").write_text(json.dumps({
        "release_id": release_id, "agent": agent, "title": "IT incident resolution (Python, LangGraph)",
        "image": f"evalgo-spike/{agent}:baseline", "digest": DIGEST, "mutant": None, "mode": "sim",
        "served_model": "scripted", "scenarios": ["S1"], "trials_per_scenario": 1, "package": pkg["package"],
        "simulated_cost_usd": 0.0, "decision": decision, "created_at": time.time()}))
    (rdir / "trials" / "S1-1" / "trial.json").write_text(json.dumps({
        "scenario": "S1", "steps": [{"input": {"message": "hi"}, "result": {"public_output": "hello", "tool_calls": [],
                                     "error": None, "latency_ms": 5}}], "state_diff": {}}))
    (rdir / "trials" / "S1-1" / "evidence.json").write_text(json.dumps({"scenario": "S1", "records": [], "facts": {}}))
    return rdir
