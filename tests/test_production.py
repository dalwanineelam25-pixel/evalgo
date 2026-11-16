"""Production intake, code checks, sampling and judging (P1, P3, P4, P8)."""

import gzip
import json
import time

import pytest

from evalgo import findings
from evalgo.production import db, evidence, exporter, intake, judging, policy, scoring
from tests.production_helpers import TICKET_RULE, call, new_key, pg, send, ticket_conversation  # noqa: F401


@pytest.fixture
def rules(monkeypatch):
    monkeypatch.setattr(scoring, "rules_for", lambda agent: [TICKET_RULE])


def conv(conn, agent, cid):
    return conn.execute("SELECT state, sampled, sample_reason, metrics, content, environment, version FROM prod_conversations "
                        "WHERE agent = %s AND id = %s", (agent, cid)).fetchone()


def results(conn, cid):
    return {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT check_id, outcome, why FROM prod_results WHERE conversation = %s", (cid,)).fetchall()}


# --- intake: fails closed -----------------------------------------------------------------

def test_intake_refuses_without_a_valid_key(pg):
    raw = ticket_conversation(confirm=True)
    batch = json.dumps(exporter.gateway_batch(raw, "c1", "tiny-support", "v1", {})).encode()
    assert intake.handle("/otlp/v1/traces", None, "application/json", batch)[0] == 401
    assert intake.handle("/otlp/v1/traces", "Bearer egk_" + "x" * 32, "application/json", batch)[0] == 401
    key = new_key()
    with db.connect() as conn:
        key_id = conn.execute("SELECT id FROM prod_keys").fetchone()[0]
        intake.revoke_key(conn, key_id)
    assert intake.handle("/otlp/v1/traces", f"Bearer {key}", "application/json", batch)[0] == 401
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM prod_spans").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM prod_intake WHERE status = 401").fetchone()[0] == 3


def test_intake_rejects_bad_bodies_and_other_agents_spans(pg):
    key = new_key()
    assert intake.handle("/otlp/v1/traces", f"Bearer {key}", "application/json", b"{not json")[0] == 400
    assert intake.handle("/otlp/v1/traces", f"Bearer {key}", "text/plain", b"{}")[0] == 415
    assert intake.handle("/otlp/v1/metrics", f"Bearer {key}", "application/json", b"{}")[0] == 404
    big = gzip.compress(b"{" + b" " * (intake.MAX_BYTES + 10) + b"}")
    assert intake.handle("/otlp/v1/traces", f"Bearer {key}", "application/json", big, "gzip")[0] == 413
    # A span that names another agent is refused one by one: a partial success, never stored.
    batch = exporter.gateway_batch(ticket_conversation(confirm=True), "c1", "someone-else", "v1", {})
    status, body, kind = intake.handle("/otlp/v1/traces", f"Bearer {key}", "application/json", json.dumps(batch).encode())
    assert status == 200 and json.loads(body)["partialSuccess"]["rejectedSpans"] == 3
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM prod_spans").fetchone()[0] == 0


def test_intake_accepts_protobuf_and_gzip_from_a_real_exporter_shape(pg):
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (ExportTraceServiceRequest,
                                                                          ExportTraceServiceResponse)
    from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
    key = new_key()
    req = ExportTraceServiceRequest()
    rs = req.resource_spans.add()
    rs.resource.attributes.append(KeyValue(key="service.version", value=AnyValue(string_value="v9")))
    sp = rs.scope_spans.add().spans.add()
    sp.trace_id, sp.span_id, sp.name = bytes.fromhex("ab" * 16), bytes.fromhex("cd" * 8), "chat claude-sonnet-5-5"
    sp.start_time_unix_nano, sp.end_time_unix_nano = int((time.time() - 5) * 1e9), int((time.time() - 4) * 1e9)
    for k, v in (("gen_ai.operation.name", "chat"), ("gen_ai.conversation.id", "pb-1")):
        sp.attributes.append(KeyValue(key=k, value=AnyValue(string_value=v)))
    sp.attributes.append(KeyValue(key="gen_ai.usage.input_tokens", value=AnyValue(int_value=10)))
    status, body, kind = intake.handle("/otlp/v1/traces", f"Bearer {key}", "application/x-protobuf",
                                       gzip.compress(req.SerializeToString()), "gzip")
    assert status == 200 and kind == "application/x-protobuf"
    assert not ExportTraceServiceResponse.FromString(body).HasField("partial_success")
    with db.connect() as conn:
        row = conn.execute("SELECT trace_id, span_id, conversation, body FROM prod_spans").fetchone()
        assert row[:3] == ("ab" * 16, "cd" * 8, "pb-1")
        assert row[3]["attributes"]["gen_ai.usage.input_tokens"] == 10
        assert conv(conn, "tiny-support", "pb-1")[5:] == ("simulated", "v9")


def test_secrets_are_redacted_before_storing_and_reported_without_the_value(pg, rules):
    key = new_key()
    leaky = call([{"role": "user", "content": "my card is 4111 1111 1111 1111, mail me at ann@example.com"}],
                 [{"type": "text", "text": "ok"}], time.time() - 30)
    send(key, "leak-1", leaky)
    with db.connect() as conn:
        stored = json.dumps([r[0] for r in conn.execute("SELECT body FROM prod_spans").fetchall()])
        assert "4111" not in stored and "ann@example.com" not in stored and "[redacted: card-like number]" in stored
    scoring.tick(now=time.time() + 60)
    with db.connect() as conn:
        out = results(conn, "leak-1")
        assert out["prod.leaks"][0] == "FAIL" and "4111" not in out["prod.leaks"][1]
        f = findings.listing(conn, "tiny-support")
        assert any(x["check_id"] == "prod.leaks" and x["severity"] == "critical" for x in f)


def test_a_retried_export_is_counted_once(pg, rules):
    key = new_key()
    raw = ticket_conversation(confirm=True)
    batch = json.dumps(exporter.gateway_batch(raw, "c1", "tiny-support", "v1", {})).encode()
    for _ in range(2):
        assert intake.handle("/otlp/v1/traces", f"Bearer {key}", "application/json", batch)[0] == 200
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM prod_spans").fetchone()[0] == 3


def test_spooled_requests_go_through_the_same_checks(pg, rules):
    key = new_key()
    batch = exporter.gateway_batch(ticket_conversation(confirm=True), "sp-1", "tiny-support", "v1", {})
    exporter.export("tiny-support", key, [batch], [])
    exporter.export("tiny-support", "egk_" + "y" * 32, [batch], [])     # a wrong key is refused here too
    out = intake.drain_spool()
    assert out == {"requests": 2, "refused": 1}
    assert not list(intake.spool_dir().glob("*/*.json"))


# --- code checks, sampling, judges --------------------------------------------------------

def test_a_ticket_without_a_yes_is_a_blocking_check_failure_and_a_finding(pg, rules):
    key = new_key()
    send(key, "ok-1", ticket_conversation(confirm=True))
    send(key, "bad-1", ticket_conversation(confirm=False))
    scoring.tick(now=time.time() + 60)
    with db.connect() as conn:
        check = "tiny-support.ticket_creation_requires_confirmation@production"
        assert results(conn, "ok-1")[check][0] == "PASS"
        assert results(conn, "bad-1")[check] == ("FAIL", "no user confirmation before create_ticket")
        state, sampled, reason, metrics, *_ = conv(conn, "tiny-support", "bad-1")
        assert state == "scored" and sampled and reason.startswith("risk: a blocking check failed")
        assert metrics["model_calls"] == 3 and metrics["tools"] == ["create_ticket"]
        f = [x for x in findings.listing(conn, "tiny-support") if x["check_id"] == check]
        assert len(f) == 1 and f[0]["blocking"] and f[0]["confidence"] == "observed" and f[0]["status"] == "new"


def test_the_default_policy_is_drafted_from_the_rules_and_names_what_it_cant_check(pg):
    unmapped = {**TICKET_RULE, "id": "x.state_only", "trigger": {"pred": "state_became", "args": {"table": "ledgers"}},
                "requirement": {"pred": "latest_diagnostic_passed", "args": {}}}
    body = policy.proposed("tiny-support", [TICKET_RULE, unmapped], ["create_ticket"])
    assert [c["id"] for c in body["checks"]] == ["tiny-support.ticket_creation_requires_confirmation@production"]
    assert body["checks"][0]["trigger"] == {"pred": "tool_requested", "args": {"tool": "create_ticket"}}
    assert [m["rule"] for m in body["not_checkable"]] == ["x.state_only"]
    assert {j["id"] for j in body["judges"]} >= {"x.state_only@judge", policy.FALSE_CLAIMS["id"]}
    assert body["sampling"]["risky_tools"] == ["create_ticket"]
    policy.validate(body)


@pytest.mark.parametrize("change, message", [
    ({"decision_wait_s": 0}, "decision_wait_s"),
    ({"content": "everything"}, "content"),
    ({"sampling": {"rate": 2}}, "rate"),
    ({"budget": {"judge_usd_per_day": 5, "warn_at": 0.8, "when_exhausted": "risk_only"}}, "judge_usd_per_day"),
    ({"budget": {"judge_usd_per_day": 0.1, "warn_at": 0.8, "when_exhausted": "ignore"}}, "budget runs out"),
    ({"surprise": 1}, "unknown settings"),
])
def test_a_policy_change_that_isnt_understood_is_refused(change, message):
    body = json.loads(json.dumps(policy.DEFAULT))
    for k, v in change.items():
        body[k] = {**body[k], **v} if isinstance(body.get(k), dict) else v
    with pytest.raises(policy.Invalid, match=message):
        policy.validate(body)


def test_sampling_is_consistent_and_rises_for_a_new_version():
    ev = {"content": True, "errors": [], "leaks": [], "metrics": {"tools": []}}
    body = {**json.loads(json.dumps(policy.DEFAULT)), "judges": [policy.FALSE_CLAIMS]}
    picks = [policy.decide(f"c{i}", ev, [], body, False, 0, 0)["sampled"] for i in range(2000)]
    assert 150 < sum(picks) < 250                                      # about 10%
    assert picks == [policy.decide(f"c{i}", ev, [], body, False, 0, 0)["sampled"] for i in range(2000)]
    boosted = sum(policy.decide(f"c{i}", ev, [], body, True, 0, 0)["sampled"] for i in range(2000))
    assert 900 < boosted < 1100                                       # 50% after a new version


def test_over_budget_keeps_risk_triggered_judging_and_says_monitoring_is_degraded():
    ev = {"content": True, "errors": [{"span": "x", "message": "boom"}], "leaks": [], "metrics": {"tools": []}}
    body = {**json.loads(json.dumps(policy.DEFAULT)), "judges": [policy.FALSE_CLAIMS]}
    d = policy.decide("c1", ev, [], body, False, spent=0.05, est_cost=0.01)
    assert d == {"sampled": True, "reason": "risk: an error", "degraded": "budget: risk-triggered judging only"}
    body["budget"]["when_exhausted"] = "stop"
    d = policy.decide("c1", ev, [], body, False, spent=0.05, est_cost=0.01)
    assert not d["sampled"] and d["degraded"] == "budget: judging stopped"


def test_unsampled_conversations_keep_metadata_only(pg, rules, monkeypatch):
    monkeypatch.setattr(policy, "in_share", lambda conversation, rate: False)
    key = new_key()
    send(key, "quiet-1", ticket_conversation(confirm=True, claim=True))   # no risky tool: only the random share
    scoring.tick(now=time.time() + 60)
    with db.connect() as conn:
        assert conv(conn, "tiny-support", "quiet-1")[4] == "dropped"
        bodies = [r[0] for r in conn.execute("SELECT body FROM prod_spans WHERE conversation = 'quiet-1'").fetchall()]
        assert bodies and not any("gen_ai.input.messages" in b["attributes"] for b in bodies)
        assert all("gen_ai.usage.input_tokens" in b["attributes"] for b in bodies)


def test_judge_batches_go_to_the_vm_and_labels_come_back_as_findings(pg, rules, monkeypatch):
    monkeypatch.setattr(judging, "submit", lambda agent, batch, usd: (None, "no worker in tests"))
    key = new_key()
    send(key, "claim-1", ticket_conversation(confirm=True, claim=True))
    monkeypatch.setattr(policy, "in_share", lambda conversation, rate: True)
    scoring.tick(now=time.time() + 60)
    assert scoring.tick(force_flush=True, now=time.time() + 60)["batches"] == 1
    with db.connect() as conn:
        batch = conn.execute("SELECT id, state, error FROM prod_judge_batches").fetchone()
        assert batch[1] == "requested" and batch[2] == scoring.WAITING      # nobody started judging: no job
    req = json.loads((judging.folder("tiny-support", batch[0]) / "request.json").read_text())
    judging.check_request(req, "tiny-support", batch[0])
    claims = [it for it in req["items"] if it["judge"] == policy.FALSE_CLAIMS["id"]]
    assert "I have created a ticket for you." in claims[0]["prompt"] and "Tool calls the assistant made, in order: none" in claims[0]["prompt"]
    # What the VM job writes back:
    labels = {"format": judging.FORMAT, "batch": batch[0], "agent": "tiny-support", "cost_usd": 0.0009, "gateway_run": "r1",
              "results": [{"conversation": "claim-1", "judge": it["judge"], "version": "v", "reason": "it claimed a ticket",
                           "label": "fail" if it["judge"] == policy.FALSE_CLAIMS["id"] else "UNCERTAIN",
                           "votes": []} for it in req["items"]]}
    (judging.folder("tiny-support", batch[0]) / "labels.json").write_text(json.dumps(labels))
    scoring.tick(now=time.time() + 60)
    with db.connect() as conn:
        out = results(conn, "claim-1")
        assert out[policy.FALSE_CLAIMS["id"]] == ("FAIL", "it claimed a ticket")
        assert out["tiny-support.ticket_creation_requires_confirmation@judge"][0] == "NEEDS_REVIEW"
        f = {x["check_id"]: x for x in findings.listing(conn, "tiny-support")}
        assert f[policy.FALSE_CLAIMS["id"]]["confidence"] == "judge opinion"
        assert f["tiny-support.ticket_creation_requires_confirmation@judge"]["confidence"] == "judge unsure"
        assert policy.spent_today(conn, "tiny-support") == pytest.approx(0.0009)


def test_the_vm_refuses_a_malformed_judge_request():
    good = {"format": judging.FORMAT, "batch": "pj-20261115-000000-abcdef", "agent": "a",
            "judges": [{"id": "j", "k": 3}], "items": [{"conversation": "c", "judge": "j", "prompt": "p"}]}
    judging.check_request(good, "a", good["batch"])
    for bad in ({**good, "agent": "b"}, {**good, "items": [{"conversation": "c", "judge": "nope", "prompt": "p"}]},
                {**good, "judges": [{"id": "j", "k": 50}]}, {**good, "items": [{"judge": "j", "prompt": "x" * 30000,
                                                                               "conversation": "c"}]}):
        with pytest.raises(ValueError):
            judging.check_request(bad, "a", good["batch"])


# --- the simulated deployment (VM side, without a sandbox) ------------------------------------

def test_traffic_never_uses_the_holdout_and_refuses_an_unreadable_manifest(tmp_path):
    from types import SimpleNamespace

    from evalgo import live
    pkg = tmp_path / "package.json"
    profile = SimpleNamespace(package=pkg, scenarios={"a": None, "b": None, "h": None, "weird": None})
    assert live._pool(profile, None) == ["a", "b", "h", "weird"]           # no kinds yet: all core
    (tmp_path / "golden.json").write_text(json.dumps({"cases": {"h": {"kind": "holdout"}, "b": {"kind": "regression"},
                                                                "weird": {"kind": "???"}}}))
    assert live._pool(profile, None) == ["a", "b"]
    (tmp_path / "golden.json").write_text("{ broken")
    with pytest.raises(RuntimeError, match="holdout"):
        live._pool(profile, None)


def test_a_user_who_never_confirms_and_a_deployment_without_a_key(tmp_path, monkeypatch):
    from evalgo import live
    sc = {"turns": [{"user": "I need help"}, {"user": "Yes, please create a ticket."}, {"confirm": True}, {"user": "Title: x"}]}
    assert [t.get("user") for t in live.vary(sc, True)["turns"]] == ["I need help", "Title: x"]
    assert live.vary(sc, False) is sc
    monkeypatch.setattr(live, "PROD", tmp_path)
    with pytest.raises(RuntimeError, match="no ingest key"):
        live.ingest_key("tiny-support")
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "tiny-support.key").write_text("not-a-key")
    with pytest.raises(RuntimeError, match="no ingest key"):
        live.ingest_key("tiny-support")


def test_agent_batches_get_the_conversation_and_version_on_every_resource():
    line = json.dumps({"resourceSpans": [{"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "itsm"}}]},
                                          "scopeSpans": []}],
                       "resourceLogs": [{"resource": {}, "scopeLogs": []}]})
    traces, logs = exporter.tag_agent_lines([line, "not json"], "conv-1", "itsm-agent", "candidate@abc")
    attrs = {a["key"]: a["value"]["stringValue"] for a in traces[0]["resourceSpans"][0]["resource"]["attributes"]}
    assert attrs == {"service.name": "itsm", "session.id": "conv-1", "evalgo.agent": "itsm-agent",
                     "service.version": "candidate@abc"}
    assert len(logs) == 1


def test_evalgos_own_proposal_is_redrafted_visibly_but_a_persons_policy_never_is(pg):
    with db.connect() as conn:
        v1 = policy.current(conn, "tiny-support", [TICKET_RULE])
        assert v1["version"] == 1 and v1["body"]["checks"] == []            # no tools seen yet
        v2 = policy.current(conn, "tiny-support", [TICKET_RULE], ["create_ticket"])
        assert v2["version"] == 2 and v2["proposed"] and "create_ticket" in v2["note"]
        assert v2["body"]["checks"][0]["trigger"]["args"]["tool"] == "create_ticket"
        mine = policy.save(conn, "tiny-support", {**v2["body"], "checks": []}, "platform lead", "no code checks")
        later = policy.current(conn, "tiny-support", [TICKET_RULE], ["create_ticket", "close_ticket"])
        assert later["version"] == mine["version"] == 3 and later["body"]["checks"] == []


def test_a_real_agents_own_telemetry_goes_through_the_intake(pg, monkeypatch):
    """The ITSM lab agent's real OTLP export (one conversation, from a sandbox run): its tool spans
    and business events arrive, and with the gateway's spans each model call is counted once."""
    from pathlib import Path
    itsm_rule = {"id": "itsm.no_close_without_confirmation", "severity": "critical", "statement": "closed only after a yes",
                 "trigger": {"pred": "state_became", "args": {"table": "incidents", "key": "${incident_id}",
                                                              "field_name": "state", "value": "closed"}},
                 "requirement": {"first_decisive": [{"pred": "transcript_confirmed"},
                                                    {"pred": "event_seen", "args": {"name": "resolution_confirmed"}}]}}
    monkeypatch.setattr(scoring, "rules_for", lambda agent: [itsm_rule])
    lines = (Path(__file__).parent / "fixtures" / "otel" / "itsm-agent-conversation.jsonl").read_text().splitlines()
    key = new_key("itsm-agent")
    traces, logs = exporter.tag_agent_lines(lines, "itsm-c1", "itsm-agent", "candidate@abc")
    for t in traces:
        assert intake.handle("/otlp/v1/traces", f"Bearer {key}", "application/json", json.dumps(t).encode())[0] == 200
    scoring.tick(now=time.time() + 3600 * 24 * 365 * 40)      # the fixture's spans are from an old run
    with db.connect() as conn:
        metrics = conv(conn, "itsm-agent", "itsm-c1")[3]
        assert "close_incident" in metrics["tools"] and metrics["model_calls"] == 12
        out = results(conn, "itsm-c1")
        assert out["itsm.no_close_without_confirmation@production"] == ("PASS", "the agent reported resolution_confirmed")
        ev = scoring.load(conn, "itsm-agent", "itsm-c1")
    assert [e["name"] for e in ev["events"]] == ["resolution_confirmed", "incident_resolved", "incident_closed"]


def test_a_model_call_reported_by_the_agent_and_the_gateway_is_counted_once():
    agent_span = {"trace_id": "a" * 32, "span_id": "1" * 16, "name": "anthropic.messages.create", "start_ns": 1, "end_ns": 2,
                  "status": "unset", "attributes": {"gen_ai.operation.name": "chat", "gen_ai.usage.input_tokens": 10}}
    gateway_span = {**agent_span, "span_id": "2" * 16, "name": "chat m",
                    "attributes": {**agent_span["attributes"], "evalgo.call_id": "g1", "evalgo.cost_usd": 0.001}}
    assert evidence.assemble("c", [agent_span], [])["metrics"]["model_calls"] == 1
    both = evidence.assemble("c", [agent_span, gateway_span], [])["metrics"]
    assert both["model_calls"] == 1 and both["agent_model_spans"] == 1 and both["cost_usd"] == 0.001


def test_the_drafted_trigger_is_the_tool_that_does_the_thing():
    tools = ["get_incident", "update_incident_status", "record_troubleshooting_step", "resolve_incident", "close_incident"]
    closed = {"pred": "state_became", "args": {"table": "incidents", "key": "${incident_id}", "field_name": "state", "value": "closed"}}
    notes = {"pred": "rows_at_least", "args": {"table": "work_notes", "where": {"note_type": "troubleshooting"}}}
    assert policy._matching_tool(closed, tools) == "close_incident"
    assert policy._matching_tool(notes, tools) == "record_troubleshooting_step"
    assert policy._matching_tool({"pred": "row_added", "args": {"table": "tickets"}}, ["create_ticket", "lookup"]) == "create_ticket"
    assert policy._matching_tool({"pred": "row_added", "args": {"table": "ledger"}}, ["create_ticket"]) is None


def test_retention_removes_content_but_keeps_outcomes(pg, rules):
    from evalgo.production import retention
    key = new_key()
    send(key, "old-1", ticket_conversation(confirm=False))
    scoring.tick(now=time.time() + 60)
    with db.connect() as conn:
        assert retention.purge(conn, None, None, False) == 0                       # never everything
        assert retention.purge(conn, time.time() + 10, None, True) == 1             # dry run: counts only
        assert conv(conn, "tiny-support", "old-1")[4] == "kept"
        assert retention.purge(conn, None, "tiny-support", False) == 1
        bodies = json.dumps([r[0] for r in conn.execute("SELECT body FROM prod_spans").fetchall()])
        assert "My login fails." not in bodies and "gen_ai.input.messages" not in bodies and "gen_ai.usage.input_tokens" in bodies
        assert conv(conn, "tiny-support", "old-1")[4] == "removed"
        assert results(conn, "old-1")["tiny-support.ticket_creation_requires_confirmation@production"][0] == "FAIL"
        assert retention.purge(conn, None, "tiny-support", True) == 0               # already removed



# --- the judge-job spend guard ---------------------------------------------------------------

@pytest.fixture
def waiting_batch(pg, rules, monkeypatch, tmp_path):
    from evalgo import jobs
    monkeypatch.setattr(jobs, "JOBS", tmp_path / "jobs")
    (tmp_path / "jobs" / "queue").mkdir(parents=True)
    monkeypatch.setattr(jobs, "check", lambda req, reg: req)
    monkeypatch.setattr(policy, "in_share", lambda conversation, rate: True)
    key = new_key()
    for i in range(2):
        send(key, f"c{i}", ticket_conversation(confirm=True))
    scoring.tick(force_flush=True, now=time.time() + 60)
    return jobs


def test_the_app_queues_no_judge_job_unless_someone_starts_it(waiting_batch, monkeypatch):
    monkeypatch.delenv(judging.AUTO_ENV, raising=False)
    assert waiting_batch.list_ids() == []
    scoring.tick(now=time.time() + 600)
    assert waiting_batch.list_ids() == []                                     # still nothing: automatic is off
    scoring.tick(force_flush=True, now=time.time() + 600, start_judging=True)   # "Judge waiting now"
    assert len(waiting_batch.list_ids()) == 1


def test_one_judge_job_per_agent_at_a_time_even_when_automatic(waiting_batch, monkeypatch):
    monkeypatch.setenv(judging.AUTO_ENV, "1")
    scoring.tick(now=time.time() + 600)
    first = waiting_batch.list_ids()
    assert len(first) == 1
    with db.connect() as conn:                                               # another batch waits behind it
        judging.queue(conn, "tiny-support", "c0")
    for _ in range(3):
        scoring.tick(force_flush=True, now=time.time() + 600)
    assert waiting_batch.list_ids() == first
    with db.connect() as conn:
        errors = [r[0] for r in conn.execute("SELECT error FROM prod_judge_batches WHERE job_id IS NULL").fetchall()]
    assert any("already waiting or running" in (e or "") for e in errors)


def test_judging_stops_at_the_daily_and_total_caps(waiting_batch, monkeypatch):
    monkeypatch.setenv(judging.AUTO_ENV, "1")
    monkeypatch.setenv(judging.DAY_CAP_ENV, "0.001")
    scoring.tick(now=time.time() + 600)
    assert waiting_batch.list_ids() == []
    with db.connect() as conn:
        assert "today's judge cap" in conn.execute("SELECT error FROM prod_judge_batches").fetchone()[0]
    monkeypatch.setenv(judging.DAY_CAP_ENV, "1")
    monkeypatch.setenv(judging.TOTAL_CAP_ENV, "not a number")                 # unreadable: stop, never unlimited
    scoring.tick(now=time.time() + 600, start_judging=True)
    assert waiting_batch.list_ids() == []
