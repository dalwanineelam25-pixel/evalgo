"""W6: notifications and webhooks, privacy and retention, per-field access, org views,
operations and cost, configuration as code, plugins, the playbook registry and
compliance templates.

  uv run pytest tests/test_w6_platform.py
"""

import json
import time

import pytest
from fastapi.testclient import TestClient

from evalgo import activity, auth, compliance, db, notify, ops, org, orgconfig, plugins, privacy, store
from evalgo.web.app import app
from tests.conftest import make_release
from tests.test_app import TOKEN, env  # noqa: F401
from tests.test_w6_access import PW, accounts, signed_in  # noqa: F401


@pytest.fixture
def sinks(env, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(notify, "OUT", tmp_path / "notifications")
    monkeypatch.setattr(activity, "COPY", tmp_path / "activity.jsonl")
    store.ingest_all()
    return tmp_path


# --- notifications and webhooks -------------------------------------------------------------

def test_destinations_off_this_machine_are_refused_when_saved_and_when_sent(sinks):
    for url in ("https://hooks.slack.com/services/x", "http://10.0.0.5/hook", "http://user:pw@localhost/x", "ftp://localhost"):
        with pytest.raises(notify.Refused):
            notify.check_local_url(url)
    assert notify.check_local_url("http://127.0.0.1:8080/api/notify/sink/a")
    assert notify.check_local_url("http://catcher.test/hook")
    with pytest.raises(notify.Refused):
        notify._post("https://example.com/hook", b"{}", {})


def test_events_reach_a_file_destination_and_people_get_one_digest(sinks):
    with db.connect() as conn:
        notify.add_channel(conn, "file", "ops-log", "ops-log", "test", events=["finding.created"])
        for i in range(2):
            notify.emit(notify.Event(type="finding.created", title=f"Finding {i}", link="/agents/x", agent="x",
                                     severity="low", to=("pat",)), conn)
        notify.emit(notify.Event(type="eval_run.completed", title="Run done", link="/", agent="x"), conn)
        r = notify.deliver_pending(conn, now=time.time() + 4000)
    lines = (sinks / "notifications" / "ops-log.jsonl").read_text().splitlines()
    assert [json.loads(x)["title"] for x in lines] == ["Finding 0", "Finding 1"]   # only the subscribed type
    mail = list((sinks / "notifications" / "mail" / "pat").glob("*.eml"))
    assert len(mail) == 1 and "2 updates" in mail[0].read_text()                  # bundled, not spam
    assert r["failed"] == 0


def test_the_same_dedupe_key_sends_once_a_day(sinks):
    with db.connect() as conn:
        a = notify.emit(notify.Event(type="finding.created", title="x", link="/", dedupe_key="k1"), conn)
        b = notify.emit(notify.Event(type="finding.created", title="x", link="/", dedupe_key="k1"), conn)
    assert a["id"] == b["id"] and b.get("duplicate")


def test_secrets_never_reach_a_notification(sinks):
    with db.connect() as conn:
        notify.emit(notify.Event(type="finding.created", title="key sk-abcdefghijklmnopqrstuv leaked for a@b.com",
                                 link="/", data={"card": "4111 1111 1111 1111"}), conn)
        title, data = conn.execute("SELECT title, data FROM notify_events").fetchone()
    assert "sk-abc" not in title and "a@b.com" not in title and "4111" not in json.dumps(data)


def test_webhooks_are_signed_per_standard_webhooks_and_the_local_sink_checks_it(sinks):
    with db.connect() as conn:
        ch = notify.add_channel(conn, "webhook", "catcher", "http://127.0.0.1:8080/api/notify/sink/catcher", "test")
    assert ch["secret"].startswith("whsec_")
    body = json.dumps({"type": "test.ping"}).encode()
    ts = int(time.time())
    headers = {"webhook-id": "msg_1", "webhook-timestamp": str(ts),
               "webhook-signature": notify.sign(ch["secret"], "msg_1", ts, body), "content-type": "application/json"}
    c = TestClient(app)
    assert c.post("/api/notify/sink/catcher", content=body, headers=headers).json() == {"signature_ok": True}
    assert c.post("/api/notify/sink/catcher", content=body + b" ", headers=headers).json() == {"signature_ok": False}
    old = {**headers, "webhook-timestamp": str(ts - 3600)}
    assert c.post("/api/notify/sink/catcher", content=body, headers=old).json() == {"signature_ok": False}


def test_a_broken_destination_is_retried_then_marked_failed(sinks):
    with db.connect() as conn:
        notify.add_channel(conn, "webhook", "dead", "http://127.0.0.1:9/never", "test")
        notify.emit(notify.Event(type="test.ping", title="x", link="/"), conn)
        now = time.time()
        for i in range(len(notify.RETRY_AFTER) + 1):
            notify.deliver_pending(conn, now=now + 10 ** 6 * (i + 1))
        status, attempts = conn.execute("SELECT status, attempts FROM notify_deliveries").fetchone()
    assert status == "failed" and attempts == len(notify.RETRY_AFTER) + 1


# --- privacy and the data lifecycle ------------------------------------------------------------

def test_redaction_keeps_secrets_out_even_if_the_profile_leaves_them_off():
    text = "mail jo@example.com, card 4111-1111-1111-1111, call +1 415 555 0100, key AIza" + "x" * 35
    assert privacy.redact(text, on=[]) .count("removed") == 1                 # secrets are always on
    out = privacy.redact(text, on=["emails", "cards", "phones"])
    assert "jo@example.com" not in out and "4111" not in out and "555 0100" not in out and "AIza" not in out
    assert privacy.redact("order 20261115 at 12:30", on=["cards", "phones"]) == "order 20261115 at 12:30"


def test_retention_keeps_the_latest_decisions_evidence_and_tombstones_older_content(sinks, test_keys):
    make_release(store.RELEASES, test_keys[0], release_id="20261115-000005-new001")
    store.ingest_all()
    with db.connect() as conn:
        conn.execute("UPDATE releases SET created_at = created_at - 40 * 86400 WHERE release_id <> '20261115-000005-new001'")
        privacy.save_settings(conn, privacy.DEFAULT_REDACT, {"test_conversations": 30}, "riley")
        assert privacy.plan(conn)["test_conversations"]["count"] == 1
        done = privacy.apply(conn, "riley", "retention test")
        old = conn.execute("SELECT trial FROM trials WHERE release_id <> '20261115-000005-new001'").fetchone()[0]
        new = conn.execute("SELECT trial FROM trials WHERE release_id = '20261115-000005-new001'").fetchone()[0]
        logged = activity.events(conn, action="data.deleted")
    assert done == {"test_conversations": 1}
    assert "content_removed" in old and old["content_removed"]["original_sha256"] and "steps" not in old
    assert "steps" in new                                                       # today's decision keeps its evidence
    rdir = next(p for p in store.RELEASES.glob("*/*") if p.name != "20261115-000005-new001")
    assert "content_removed" in (rdir / "trials" / "S1-1" / "trial.json").read_text()
    assert logged and logged[0]["actor"] == "riley"


def test_deleting_an_agents_data_needs_the_right_and_typing_its_name(accounts):
    body = {"agent": "itsm-agent", "classes": ["test_conversations"], "reason": "customer request", "confirm": "nope"}
    assert signed_in("hana").post("/api/settings/privacy/delete", json=body, headers=TOKEN).status_code == 403
    riley = signed_in("riley")
    assert riley.post("/api/settings/privacy/delete", json=body, headers=TOKEN).status_code == 422
    assert riley.post("/api/settings/privacy/preview", json=body, headers=TOKEN).json()["test_conversations"]["count"] == 1
    r = riley.post("/api/settings/privacy/delete", json={**body, "confirm": "itsm-agent"}, headers=TOKEN)
    assert r.status_code == 200 and r.json()["removed"] == {"test_conversations": 1}


# --- per-field access ----------------------------------------------------------------------------

def test_a_product_manager_sees_the_story_but_not_raw_evidence(accounts):
    rid = accounts["release"].name
    pm = signed_in("pat").get(f"/api/releases/{rid}/trials/S1-1")
    dev = signed_in("dev").get(f"/api/releases/{rid}/trials/S1-1")
    assert pm.status_code == dev.status_code == 200
    assert pm.json()["evidence"] == {} and "evidence" in pm.json()["restricted"]
    assert pm.json()["transcript"] == dev.json()["transcript"]                 # the conversation is the business story
    assert dev.json()["evidence"] != {} and "restricted" not in dev.json()


def test_an_unreadable_protected_response_is_not_sent():
    from evalgo import fields
    with pytest.raises(Exception):
        fields.restrict("/api/releases/{release_id}/trials/{trial_id}", json.loads(b"not json"), lambda a: False)
    assert fields.protected("/api/releases/r1/trials/t1") and not fields.protected("/api/agents")


# --- org views --------------------------------------------------------------------------------------

def test_the_enforcement_map_and_dashboard_never_give_one_score(sinks, test_keys):
    make_release(store.RELEASES, test_keys[0], release_id="20261115-000006-csm001", agent="csm-agent", decision="NO_GO")
    store.ingest_all()
    with db.connect() as conn:
        m = org.enforcement_map(conn)
        d = org.dashboard(conn)
    assert m["total"] == len(d["agents"]) >= 2 and m["enforced"] == 0
    flat = json.dumps(d).lower()
    assert "score" not in flat
    assert {g["key"] for g in d["groups"]["team"]} == {"default"}
    assert d["totals"]["blocked"] == 1 and d["totals"]["critical_failing"] == 1
    codes = {a["agent"]: a["decision"]["code"] for a in d["agents"]}
    # The shared fixture's GO names no code, so it shows as needing re-evaluation (evalgo.readiness).
    assert codes["itsm-agent"] == "REEVALUATE" and codes["csm-agent"] == "NO_GO"
    # a GO the gate refuses is never counted as cleared (new-agent acceptance test, 16 Nov)
    refused = [a for a in d["agents"] if a["decision"]["code"] == "GO" and a["gate_refuses"]]
    assert d["totals"]["cleared"] == sum(a["decision"]["code"] == "GO" for a in d["agents"]) - len(refused)
    assert org._totals([{**a, "gate_refuses": True} for a in d["agents"]])["cleared"] == 0


def test_practice_runs_never_headline_the_enforcement_map(sinks, test_keys):
    make_release(store.RELEASES, test_keys[0], release_id="20261115-000007-prac01", agent="knowledge-agent", mode="sim")
    store.ingest_all()
    with db.connect() as conn:
        row = next(a for a in org.enforcement_map(conn)["agents"] if a["agent"] == "knowledge-agent")
    assert row["decision"]["code"] is None


# --- operations, cost, service targets -----------------------------------------------------------

def test_operations_say_what_cant_happen_when_the_worker_is_down(sinks, tmp_path):
    root = tmp_path / "jobs"
    (root / "queue").mkdir(parents=True)
    with db.connect() as conn:
        snap = ops.snapshot(conn, root)
        targets = ops.slo(conn, root)
    assert snap["status"] == "degraded" and "worker isn't running" in snap["degraded"][0]
    assert targets["job_completion"]["verdict"] == "not enough data"
    assert targets["attestation_verification"]["sample"] == 1


def test_cost_splits_offline_tests_from_live_judging_and_per_release(sinks):
    with db.connect() as conn:
        c = ops.cost(conn)
    row = next(r for r in c["agents"] if r["agent"] == "itsm-agent")
    assert row["real_runs"] == 1 and row["offline_usd"] == 0.01 and row["per_release_usd"] == 0.01


def test_metrics_are_openmetrics_text(sinks):
    text = TestClient(app).get("/api/ops/metrics").text
    assert "# TYPE evalgo_jobs_queued gauge" in text and text.endswith("# EOF\n")


# --- configuration as code -----------------------------------------------------------------------

def test_org_config_round_trips_shows_a_diff_and_records_each_version(accounts):
    with db.connect() as conn:
        text = orgconfig.export(conn)
        assert "password" not in text and "whsec_" not in text
        changed = text.replace("teams: {}", "teams:\n  itops: IT operations")
        assert orgconfig.plan(conn, changed) == [{"section": "teams", "key": "itops", "before": None, "after": "IT operations"}]
    hana = signed_in("hana")
    r = hana.post("/api/settings/config/apply", json={"yaml": changed}, headers=TOKEN)
    assert r.status_code == 200 and r.json()["version"] == 1
    assert signed_in("pat").post("/api/settings/config/apply", json={"yaml": changed}, headers=TOKEN).status_code == 403
    with db.connect() as conn:
        assert [t["id"] for t in org.teams(conn)] == ["default", "itops"]
        with pytest.raises(ValueError):
            orgconfig.plan(conn, "format: wrong\n")


def test_applying_privacy_from_config_needs_the_privacy_right(accounts):
    with db.connect() as conn:
        text = orgconfig.export(conn).replace("test_conversations: null", "test_conversations: 90")
        hana = auth._principal(conn, "hana", "account")
        with pytest.raises(auth.Denied):
            orgconfig.apply(conn, text, auth.Principal("x", "X", "account", frozenset({("platform_admin", "team:a")})))
        orgconfig.apply(conn, text, hana)                                    # platform_admin holds privacy.manage
        assert privacy.settings(conn)["retention"]["test_conversations"] == 90


# --- plugins and the registry ---------------------------------------------------------------------

def test_built_in_plugins_pass_the_contract_checks_in_a_limited_process(sinks):
    with db.connect() as conn:
        for pid in plugins.BUILT_IN:
            r = plugins.run_checks(conn, pid, "test")
            assert r["passed"], (pid, r["results"])
        listed = plugins.catalog(conn)
    assert all(p["checks"]["passed"] for p in listed if p["origin"] == "built in")


def test_an_evaluator_never_passes_on_missing_inputs():
    r = plugins.RuleEvaluator().evaluate({}, {}, {"rule": {"id": "x"}})
    assert r.verdict in ("UNCERTAIN", "ERROR") and not r.inputs_present


def test_an_unapproved_plugin_is_never_loaded(sinks, monkeypatch):
    monkeypatch.setattr(plugins, "discovered", lambda: [{"id": "acme.judge", "entry": "os:system", "package": "acme",
                                                         "version": "1.0", "digest": "sha256:abc"}])
    with db.connect() as conn:
        with pytest.raises(PermissionError):
            plugins.load_approved(conn, "acme.judge")
        plugins.approve(conn, "acme.judge", "1.0", "sha256:abc", "hana")
        monkeypatch.setattr(plugins, "discovered", lambda: [{"id": "acme.judge", "entry": "os:system", "package": "acme",
                                                             "version": "1.0", "digest": "sha256:changed"}])
        with pytest.raises(PermissionError):
            plugins.load_approved(conn, "acme.judge")                          # new content, new approval


def test_registry_shares_only_published_playbooks_and_refuses_tampered_ones(sinks, tmp_path, monkeypatch):
    from packages import standards
    monkeypatch.setattr(standards, "LIBRARY", tmp_path / "library")
    root = tmp_path / "registry"
    pub = standards.path("baseline", "acme-baseline", "1.0.0")
    pub.parent.mkdir(parents=True, exist_ok=True)
    obj = {"format": standards.FORMAT, "kind": "baseline", "id": "acme-baseline", "version": "1.0.0", "status": "published",
           "title": "Acme baseline", "rules": [{"id": "no-secrets", "statement": "No secrets in logs", "severity": "critical"}]}
    pub.write_text(json.dumps(obj))
    out = plugins.publish_playbook("baseline", "acme-baseline", "1.0.0", "hana", root)
    assert out["sha256"].startswith("sha256:") and plugins.registry(root)[0]["intact"]
    with pytest.raises(PermissionError):
        plugins.publish_playbook("baseline", "acme-baseline", "1.0.0", "hana", root)   # versions never change
    f = root / "acme-baseline" / "1.0.0" / "bundle.json"
    b = json.loads(f.read_text())
    b["object"]["rules"][0]["severity"] = "minor"
    f.write_text(json.dumps(b))
    assert plugins.registry(root)[0]["intact"] is False
    with pytest.raises(PermissionError):
        plugins.install_playbook("acme-baseline", "1.0.0", "pat", root)


# --- compliance evidence templates ---------------------------------------------------------------

def test_compliance_templates_list_evidence_and_never_claim_certification(sinks):
    with db.connect() as conn:
        for tid in compliance.TEMPLATES:
            r = compliance.report(conn, tid, "itsm-agent")
            assert r["notice"] == compliance.NOT_A_CERTIFICATION
            text = json.dumps(r).lower().replace(compliance.NOT_A_CERTIFICATION.lower(), "")
            assert "certified" not in text and "compliant" not in text and "certification" not in text
            assert {i["status"] for i in r["items"]} <= {"present", "partial", "missing"}
    page = TestClient(app).get("/api/compliance/templates/eu-ai-act/agents/itsm-agent/export")
    assert page.status_code == 200 and "not a certification" in page.text


def test_connections_show_only_what_is_connected(sinks):
    c = TestClient(app).get("/api/settings/connections").json()
    assert "sources" in c and all(s["leaves"] for s in c["sources"])
    assert "ci" not in c


def test_new_signed_results_become_webhook_events_after_a_baseline(sinks, test_keys, tmp_path, monkeypatch):
    from evalgo import jobs
    monkeypatch.setattr(jobs, "JOBS", tmp_path / "jobs")
    with db.connect() as conn:
        notify.add_channel(conn, "file", "events", "events", "test")
        assert notify.announce(conn) == 0                       # the baseline: history isn't replayed
    make_release(store.RELEASES, test_keys[0], release_id="20261115-000009-nogo01", decision="NO_GO")
    store.ingest_all()
    with db.connect() as conn:
        assert notify.announce(conn) == 1
        assert notify.announce(conn) == 0                       # once
        notify.deliver_pending(conn)
    types = [json.loads(x)["type"] for x in (sinks / "notifications" / "events.jsonl").read_text().splitlines()]
    assert types == ["release_check.completed", "attestation.issued"]
