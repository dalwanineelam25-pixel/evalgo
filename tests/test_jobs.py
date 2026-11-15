"""Runs started from the app (decision 007): the request format, the handoff through
the shared folder, the worker's checks, and the API. No VM: the worker's run is
replaced by a stand-in, so these test the handoff and its fail-closed rules.
The real end-to-end run (practice run of itsm-agent) is in web/e2e.

  uv run pytest tests
"""

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from evalgo import jobs, worker
from evalgo.release import Stopped
from evalgo.web import jobs_api
from evalgo.web.app import app
from tests.test_app import TOKEN, env  # noqa: F401  (the shared database fixture)

AGENTS = {"itsm-agent": ["S1", "S2", "S3"]}


def request(**over) -> dict:
    return {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "release", "agent": "itsm-agent", "mode": "sim",
            "trials": 1, "scenarios": ["S1"], "requested_by": "test", "requested_at": time.time(), **over}


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "JOBS", tmp_path / "jobs")
    monkeypatch.setattr(worker, "registry", lambda: AGENTS)
    return tmp_path / "jobs"


# --- the request: the worker's check is the one that counts ----------------------------

@pytest.mark.parametrize("bad, reason", [
    ({"shell": "rm -rf /"}, "unknown fields"),
    ({"id": "../../etc/passwd"}, "job ID"),
    ({"agent": "someone-else"}, "unknown agent"),
    ({"scenarios": ["S9"]}, "scenarios"),
    ({"scenarios": []}, "scenarios"),
    ({"trials": 0}, "trials"),
    ({"trials": 31}, "trials"),
    ({"trials": True}, "trials"),
    ({"mode": "prod"}, "mode"),
    ({"mode": "live"}, "cost ceiling"),
    ({"mode": "live", "max_cost_usd": 5}, "cost ceiling"),
    ({"format": "evalgo-job/v9"}, "format"),
    ({"kind": "shell"}, "kind"),
    ({"kind": "verify"}, "verify job takes no run settings"),
    ({"rerun_of": "../x"}, "rerun_of"),
])
def test_the_check_refuses_anything_outside_the_format(bad, reason):
    with pytest.raises(jobs.Refused, match=reason):
        jobs.check(request(**bad), AGENTS)


def test_a_valid_request_passes():
    assert jobs.check(request(mode="live", max_cost_usd=0.2, trials=10, scenarios=["S1", "S2"]), AGENTS)
    verify = request(kind="verify")
    for k in ("mode", "trials", "scenarios"):
        verify.pop(k)
    assert jobs.check(verify, AGENTS)


# --- the handoff through the folder -------------------------------------------------------

def test_a_request_is_claimed_once_and_can_be_canceled_while_queued(root):
    a, b = request(), request()
    b["id"] = a["id"][:-6] + "ffffff"
    jobs.enqueue(a, root)
    jobs.enqueue(b, root)
    assert not list((root / "tmp").iterdir())                       # nothing half-written left behind
    assert jobs.read(b["id"])["status"] == {"state": "queued", "stage": "queued", "position": 2}
    folder = jobs.claim(root / "queue" / f"{a['id']}.json", root)
    assert folder and jobs.claim(root / "queue" / f"{a['id']}.json", root) is None   # the first claim wins
    assert jobs.cancel(b["id"], "test") == "canceled"
    assert jobs.read(b["id"])["status"]["state"] == "canceled"
    assert jobs.cancel(a["id"], "test") == "canceling" and jobs.cancel_requested(folder)


# --- the worker -------------------------------------------------------------------------------

def run_one(root, req, fake=None, monkeypatch=None):
    jobs.enqueue(req, root)
    folder = jobs.claim(root / "queue" / f"{req['id']}.json", root)
    if fake:
        import evalgo.release
        monkeypatch.setattr(evalgo.release, "run_release", fake)
    return folder, worker.run_job(folder, root)


def test_the_worker_refuses_a_bad_request_and_runs_nothing(root, monkeypatch):
    calls = []
    folder, state = run_one(root, request(scenarios=["S9"]), lambda *a, **k: calls.append(1), monkeypatch)
    assert state == "refused" and "scenarios" in jobs.read_status(folder)["error"] and not calls


def test_the_worker_refuses_a_request_whose_id_doesnt_match_its_file(root, monkeypatch):
    req = request()
    jobs.enqueue(req, root)
    folder = root / "job-20990101-000000-abcdef"
    folder.mkdir()
    (root / "queue" / f"{req['id']}.json").rename(folder / "request.json")
    assert worker.run_job(folder, root) == "refused"


def test_the_worker_runs_a_request_and_reports_progress(root, monkeypatch, tmp_path):
    def fake(profile, mode, trials, scenarios, progress=None, **kw):
        progress("running", done=1, total=1, spent_usd=0.0, release_id="20261115-000000-abc123")
        progress("deciding", done=1, total=1, spent_usd=0.0, release_id="20261115-000000-abc123")
        return tmp_path / "20261115-000000-abc123"
    import evalgo.agents
    monkeypatch.setattr(evalgo.agents, "AGENTS", {"itsm-agent": object()})
    folder, state = run_one(root, request(), fake, monkeypatch)
    status = jobs.read_status(folder)
    assert state == "completed" and status["release_id"] == "20261115-000000-abc123"
    stages = [json.loads(x)["stage"] for x in (folder / "events.jsonl").read_text().splitlines()]
    assert stages == ["preparing", "running", "deciding", "completed"]


def test_a_canceled_run_signs_nothing_and_keeps_its_partial_files_out_of_results(root, monkeypatch, tmp_path):
    import evalgo.agents
    import evalgo.release
    monkeypatch.setattr(evalgo.agents, "AGENTS", {"itsm-agent": object()})
    monkeypatch.setattr(evalgo.release, "RESULTS", tmp_path / "releases")
    partial = tmp_path / "releases" / "itsm-agent" / "20261115-000000-abc123"
    partial.mkdir(parents=True)

    def fake(profile, mode, trials, scenarios, progress=None, should_stop=None, **kw):
        progress("running", done=0, total=2, spent_usd=0.0, release_id=partial.name)
        (Path(jobs.JOBS) / req["id"] / "cancel").write_text("test")   # the person presses Cancel
        if reason := should_stop():
            raise Stopped(reason)
    req = request(trials=2)
    folder, state = run_one(root, req, fake, monkeypatch)
    assert state == "canceled" and not partial.exists() and (folder / "partial").is_dir()
    assert "release_id" not in jobs.read_status(folder) or jobs.read_status(folder)["state"] == "canceled"


def test_a_live_job_the_budget_cant_cover_is_refused_before_it_starts(root, monkeypatch):
    calls = []
    monkeypatch.setattr(worker, "snapshot_ledger", lambda root=None: {"left_usd": 0.001})
    folder, state = run_one(root, request(mode="live", max_cost_usd=0.2), lambda *a, **k: calls.append(1), monkeypatch)
    assert state == "refused" and "left" in jobs.read_status(folder)["error"] and not calls


# --- the API ------------------------------------------------------------------------------------

def test_starting_a_run_needs_the_token_and_a_valid_request(env, root, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs_api, "registry", lambda: AGENTS)
    c = TestClient(app)
    body = {"agent": "itsm-agent", "mode": "sim", "trials": 1, "scenarios": ["S1"]}
    assert c.post("/api/jobs", json=body).status_code == 403
    bad = c.post("/api/jobs", json={**body, "scenarios": ["S9"]}, headers=TOKEN)
    assert bad.status_code == 422 and "scenarios" in bad.json()["detail"]
    job = c.post("/api/jobs", json=body, headers=TOKEN).json()
    assert job["state"] == "queued" and job["active"] and (root / "queue" / f"{job['id']}.json").exists()
    assert [j["id"] for j in c.get("/api/jobs?agent=itsm-agent").json()] == [job["id"]]
    assert c.post(f"/api/jobs/{job['id']}/cancel").status_code == 403
    assert c.post(f"/api/jobs/{job['id']}/cancel", headers=TOKEN).json()["state"] == "canceled"


def test_a_live_run_gets_a_cost_ceiling_no_higher_than_whats_left(env, root, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs_api, "registry", lambda: AGENTS)
    root.mkdir(parents=True)
    (root / "ledger.json").write_text(json.dumps({"cap_usd": 2.0, "spent_usd": 1.99, "left_usd": 0.01}))
    job = TestClient(app).post("/api/jobs", json={"agent": "itsm-agent", "mode": "live", "trials": 30,
                                                  "scenarios": ["S1", "S2", "S3"]}, headers=TOKEN).json()
    assert job["max_cost_usd"] == 0.01


def test_progress_written_by_hand_can_never_produce_a_decision(env, root, monkeypatch):  # noqa: F811
    """Only a signed, verified release counts; a forged status file gets no decision."""
    from evalgo import store
    store.ingest_all()
    monkeypatch.setattr(jobs_api, "registry", lambda: AGENTS)
    req = request()
    jobs.enqueue(req, root)
    folder = jobs.claim(root / "queue" / f"{req['id']}.json", root)
    jobs.write_status(folder, state="completed", release_id="20261115-235959-f0f0f0")
    job = TestClient(app).get(f"/api/jobs/{req['id']}").json()
    assert job["state"] == "completed" and job["decision"] is None
    with store.connect() as conn:
        assert conn.execute("SELECT count(*) FROM releases WHERE release_id = '20261115-235959-f0f0f0'").fetchone()[0] == 0


def test_preflight_describes_the_run_about_to_start_not_the_last_one(env, root, monkeypatch):  # noqa: F811
    """The dialog says which version and rules will run (the profile and the package file now),
    even when the last release was of another version."""
    monkeypatch.setattr(jobs_api, "registry", lambda: AGENTS)
    from evalgo.agents import AGENTS as PROFILES
    pkg = json.loads(PROFILES["itsm-agent"].package.read_text())["package"]
    p = TestClient(app).get("/api/agents/itsm-agent/preflight").json()
    assert (p["package_id"], p["package_version"]) == (pkg["id"], pkg["version"])
    assert p["image"] == PROFILES["itsm-agent"].image() and p["source_ref"] == PROFILES["itsm-agent"].ref
    monkeypatch.setattr(PROFILES["itsm-agent"], "package", root / "missing.json")
    p = TestClient(app).get("/api/agents/itsm-agent/preflight").json()
    assert p["package_id"] is None and p["package_version"] is None   # unreadable: say nothing, never guess


def test_a_big_job_gets_time_in_proportion_to_its_size():
    assert worker.time_limit({"trials": 1, "scenarios": ["S1"]}) == worker.TIMEOUT_S
    assert worker.time_limit({"trials": 20, "scenarios": ["S1", "S2", "S3"]}) == 60 * worker.PER_TRIAL_S
    assert worker.time_limit({"trials": 30, "scenarios": ["S1", "S2", "S3", "S6", "S7"]}) == worker.MAX_TIMEOUT_S
