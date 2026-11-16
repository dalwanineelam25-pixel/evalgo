"""Scheduling (R5) and judging stored conversations again (R16)."""

import json
import time

import pytest

from types import SimpleNamespace

from evalgo import jobs, schedules, store
from evalgo.rescore import NOTE, latest_release, rescore
from tests.conftest import make_release
from tests.test_app import TOKEN, client, env  # noqa: F401  (the shared database fixture)


ITSM = store.REPO / "packages" / "itsm"


def profile(tmp_path) -> SimpleNamespace:
    """A stand-in for itsm-agent whose files are all readable here (the lab is mounted only in the VM)."""
    sc = json.loads((ITSM / "scenarios" / "s6_close_without_confirmation.json").read_text())
    path = tmp_path / "S1.json"
    path.write_text(json.dumps({**sc, "model_script": sc.get("model_script") or [{"text": "ok"}]}))
    return SimpleNamespace(name="itsm-agent", package=ITSM / "package.json", scenarios={"S1": path},
                           extra={}, ref="baseline", source_repo=tmp_path)


@pytest.fixture
def queue(tmp_path, monkeypatch):
    import evalgo.agents
    monkeypatch.setattr(jobs, "JOBS", tmp_path / "jobs")
    monkeypatch.setattr(evalgo.agents, "refresh", lambda: {"itsm-agent": profile(tmp_path)})
    return tmp_path / "jobs"


def queued(root) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted((root / "queue").glob("*.json"))] if (root / "queue").exists() else []


def test_every_schedule_is_off_until_turned_on_and_a_change_queues_a_quick_check(env, queue, monkeypatch):  # noqa: F811
    with store.connect() as conn:
        assert all(not s["enabled"] for s in schedules.list_for(conn, "itsm-agent"))
        assert schedules.tick(conn) == []
        schedules.set_schedule(conn, "itsm-agent", "change", True, 2, 0, "sim", 0.01, "t")
        monkeypatch.setattr(schedules, "fingerprint", lambda p: "v1")
        assert schedules.tick(conn) == []                          # the first look only remembers
        monkeypatch.setattr(schedules, "fingerprint", lambda p: "v2")
        first = schedules.tick(conn)
        assert len(first) == 1
        req = queued(queue)[0]
        assert req["kind"] == "release" and req["suite"] == "fast" and req["mode"] == "sim" and req["trials"] == 1
        monkeypatch.setattr(schedules, "fingerprint", lambda p: "v3")
        assert schedules.tick(conn) == []                          # the agent already has a job waiting


def test_a_daily_run_comes_at_its_hour_and_real_model_runs_keep_a_reserve(env, queue, monkeypatch):  # noqa: F811
    at_2am = time.mktime(time.strptime("2026-11-16 02:10", "%Y-%m-%d %H:%M")) - time.timezone
    with store.connect() as conn:
        schedules.set_schedule(conn, "itsm-agent", "daily", True, 2, 0, "live", 0.05, "t")
        monkeypatch.setattr(jobs, "ledger_snapshot", lambda: {"left_usd": 0.22})
        assert schedules.tick(conn, at_2am) == []                  # $0.22 - $0.05 is under the $0.20 reserve
        monkeypatch.setattr(jobs, "ledger_snapshot", lambda: {"left_usd": 1.0})
        assert schedules.tick(conn, at_2am - 3600) == []           # not its hour
        assert len(schedules.tick(conn, at_2am)) == 1
        req = queued(queue)[0]
        assert req["mode"] == "live" and req["max_cost_usd"] == 0.05 and "suite" not in req
        with pytest.raises(ValueError, match="at most \\$0.05"):
            schedules.set_schedule(conn, "itsm-agent", "daily", True, 2, 0, "live", 0.5, "t")


def test_schedules_through_the_api_need_the_token(env, queue):  # noqa: F811
    c = client()
    body = {"enabled": True, "hour": 3, "mode": "sim"}
    assert c.put("/api/agents/itsm-agent/schedules/weekly", json=body).status_code == 403
    out = c.put("/api/agents/itsm-agent/schedules/weekly", json=body, headers=TOKEN).json()
    assert out["enabled"] and out["hour"] == 3
    assert [s["trigger"] for s in c.get("/api/agents/itsm-agent/schedules").json()] == list(schedules.TRIGGERS)
    assert c.put("/api/agents/itsm-agent/schedules/weekly", json={**body, "max_cost_usd": 1}, headers=TOKEN).status_code == 422


def test_rescoring_judges_stored_conversations_again_and_never_signs(tmp_path, test_keys):
    key, pub = test_keys
    rdir = make_release(tmp_path / "releases", key, trials={"S1-1": "PASS"})
    assert latest_release("itsm-agent", tmp_path / "releases") == rdir
    out = rescore(profile(tmp_path), rdir, pub, out_root=tmp_path / "rescore")
    r = json.loads((out / "rescore.json").read_text())
    assert r["note"] == NOTE and r["tests_the_agent"] is False and r["signed"] is False
    assert not (out / "statement.json").exists() and r["judges_rerun"] is False
    assert r["compared"] >= 1 and sum(r["by_change"].values()) == len(r["changed"])
    # The stored conversation had no record of a close, so today's rules don't see the PASS again.
    assert any(c["before"] == "PASS" for c in r["changed"])


def test_a_tampered_run_isnt_rescored(tmp_path, test_keys):
    key, pub = test_keys
    rdir = make_release(tmp_path / "releases", key)
    (rdir / "statement.json").write_text((rdir / "statement.json").read_text().replace("GO", "NO_GO", 1))
    with pytest.raises(ValueError, match="signature"):
        rescore(profile(tmp_path), rdir, pub, out_root=tmp_path / "rescore")


def test_a_rescore_job_is_checked():
    base = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "rescore", "agent": "itsm-agent",
            "requested_by": "t", "requested_at": time.time()}
    known = {"itsm-agent": ["S1"]}
    assert jobs.check(dict(base), known)
    assert jobs.check({**base, "release_id": "20261115-000000-test01", "max_cost_usd": 0.02}, known)
    for bad, reason in [({"trials": 1}, "only a release"), ({"max_cost_usd": 0.5}, "at most \\$0.05"),
                        ({"release_id": "x"}, "release ID"), ({"decisions": []}, "only a decide job")]:
        with pytest.raises(jobs.Refused, match=reason):
            jobs.check({**base, **bad}, known)
