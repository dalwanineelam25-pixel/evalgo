"""Shared host-test fixtures: a throwaway signing key and a small signed
release built from it, so the tests never depend on real results on disk."""

import json
import subprocess
import time
from pathlib import Path

import pytest

from evalgo import attest
from packages.load import digest

DIGEST = "sha256:" + "ab" * 32


@pytest.fixture(autouse=True)
def private_activity_copy(tmp_path, monkeypatch):
    """Every test writes its activity log copy to its own folder. Without this, tests appended their
    made-up actions to the app's real results/activity/activity.jsonl (found 16 Nov)."""
    from evalgo import activity
    monkeypatch.setattr(activity, "COPY", tmp_path / "activity" / "activity.jsonl")


@pytest.fixture(scope="session")
def test_keys(tmp_path_factory):
    d = tmp_path_factory.mktemp("keys")
    r = subprocess.run(["docker", "run", "--rm", "--user", "0:0", "--network", "none", "-e", "COSIGN_PASSWORD=",
                        "-v", f"{d.resolve()}:/k", "-w", "/k", attest.COSIGN_IMAGE, "generate-key-pair"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return d / "cosign.key", d / "cosign.pub"


def make_release(root: Path, key: Path, release_id: str = "20261115-000000-test01", decision: str = "GO",
                 agent: str = "itsm-agent", trials: dict[str, str] | None = None, trial_ids: bool = True,
                 issues: tuple[str, ...] = (), mode: str = "live", stopped: dict[str, str] | None = None,
                 package_sha256: str | None = None, source_tree: str | None = None,
                 scenarios: dict | None = None, model: str | None = None) -> Path:
    """A signed release folder shaped exactly like evalgo.release produces.

    trials maps a trial id to its one rule outcome (default: one trial, S1-1).
    trial_ids=False builds the older shape, signed before outcomes named their trial.
    mode="sim" builds a practice run (pre-written model replies).
    stopped maps a trial id to why it stopped early (a harness fact in its evidence)."""
    trials = trials or {"S1-1": "PASS" if decision == "GO" else "FAIL"}
    rdir = root / agent / release_id
    outcomes = [{"scenario": tid.split("-")[0], **({"trial": tid} if trial_ids else {}),
                 "rule": "itsm.no_close_without_confirmation", "severity": "critical", "outcome": outcome,
                 "trigger": {"why": "incidents[INC-1001].state: new -> closed"},
                 "requirement": {"why": "user confirmed in the harness transcript"}} for tid, outcome in trials.items()]
    gate = {"decision": decision, "outcomes": outcomes, "integrity_issues": list(issues), "also_missing": [],
            "not_evaluated": [], "critical_bounds": {"itsm.no_close_without_confirmation":
                                                     {"passing_trials": 10, "failure_rate_below_95pct": 0.2589}}}
    for tid in trials:
        (rdir / "trials" / tid).mkdir(parents=True)
        (rdir / "trials" / tid / "trial.json").write_text(json.dumps({
            "scenario": tid.split("-")[0], "steps": [{"input": {"message": "hi"}, "result": {
                "public_output": "hello", "tool_calls": [], "error": None, "latency_ms": 5}}], "state_diff": {}}))
        facts = {"stopped_early": (stopped or {})[tid]} if tid in (stopped or {}) else {}
        (rdir / "trials" / tid / "evidence.json").write_text(json.dumps(
            {"scenario": tid.split("-")[0], "records": [], "facts": facts}))
    (rdir / "gate-result.json").write_text(json.dumps(gate))
    current = json.loads((Path(__file__).resolve().parents[1] / "packages" / "itsm" / "package.json").read_text())
    pkg = {"package": {"id": "itsm-python-langgraph", "version": current["package"]["version"]}}
    st = attest.statement(f"evalgo-spike/{agent}:baseline", DIGEST, gate, pkg, "test", {t: "x" for t in trials},
                          mode=mode, inputs={"package_sha256": package_sha256 or digest(current),
                                             "model": model or ("gemini-2.5-flash-lite" if mode == "live" else "scripted"),
                                             **({"scenarios": scenarios} if scenarios is not None else {})},
                          source_tree=source_tree)
    (rdir / "statement.json").write_text(json.dumps(st))
    attest.sign(rdir / "statement.json", key)
    (rdir / "release.json").write_text(json.dumps({
        "release_id": release_id, "agent": agent, "title": "IT incident resolution (Python, LangGraph)",
        "image": f"evalgo-spike/{agent}:baseline", "digest": DIGEST, "mutant": None, "mode": mode,
        "served_model": "gemini-2.5-flash-lite" if mode == "live" else "scripted (fixture model decisions)",
        **({"spent_usd": 0.01} if mode == "live" else {}), "scenarios": sorted({t.split("-")[0] for t in trials}),
        "trials_per_scenario": len(trials), "package": pkg["package"],
        "simulated_cost_usd": 0.0, "decision": decision, "created_at": time.time()}))
    return rdir
