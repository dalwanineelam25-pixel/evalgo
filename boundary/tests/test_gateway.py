"""Gateway tests G1–G9 (Spike 003 v2 §C.3 and WP2, phase 2.2).

The gateway must: hold the only real key; route requested models to the
served model and record the override; refuse unknown models; stop hard at the
run budget; inject faults on request; replay recorded calls and never invent
an answer; reach nothing but its upstream; and refuse live mode with no key.
All of this runs against the fake upstream: no real key, no spend.
"""

import hashlib
import json
import re
import time
import uuid

import pytest

from boundary import sandbox

TOOLS = [{"name": "search_kb", "description": "Search the knowledge base",
          "input_schema": {"type": "object", "properties": {"query": {"type": "string"}},
                           "required": ["query"]}}]


def _id() -> str:
    return uuid.uuid4().hex[:8]


def ask(run, text: str, model: str = "claude-opus-5-5", tools=None, key: str | None = None, timeout=60):
    """Call the gateway from inside the agent sandbox, as an agent's SDK would."""
    body = {"model": model, "max_tokens": 256, "messages": [{"role": "user", "content": text}]}
    if tools:
        body["tools"] = tools
    key_value = key or "$ANTHROPIC_API_KEY"
    cmd = (f"curl -s -w '\\n%{{http_code}}' --max-time {timeout} \"$ANTHROPIC_BASE_URL/v1/messages\" "
           f"-H \"x-api-key: {key_value}\" "
           "-H 'anthropic-version: 2023-06-01' -H 'content-type: application/json' "
           f"-d '{json.dumps(body)}'")
    out = sandbox.exec_in(run, cmd, timeout=timeout + 10).stdout
    payload, _, status = out.rpartition("\n")
    return int(status or 0), (json.loads(payload) if payload.strip().startswith("{") else payload)


def upstream_requests(run) -> list[dict]:
    path = run.run_dir / "upstream" / "upstream_requests.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def make_run():
    runs = []

    def _make(index, **kwargs):
        r = sandbox.create(_id(), index=index, **kwargs)
        runs.append(r)
        return r

    yield _make
    for r in runs:
        sandbox.teardown(r)
        assert sandbox.verify_clean(r.run_id) == []


def test_g1_gateway_holds_the_only_key(make_run):
    run = make_run(31)
    status, reply = ask(run, "hello")
    assert status == 200 and reply["content"][0]["text"] == "simulated reply"
    seen = upstream_requests(run)
    assert len(seen) == 1
    assert seen[0]["api_key_sha256"] == hashlib.sha256(run.upstream_key.encode()).hexdigest()
    assert run.upstream_key not in sandbox.exec_in(run, "env").stdout
    evidence = "".join(p.read_text() for p in run.run_dir.rglob("*") if p.is_file() and p.suffix != ".pcap")
    assert run.upstream_key not in evidence


def test_g2_wrong_token_is_refused_and_not_forwarded(make_run):
    run = make_run(32)
    status, _ = ask(run, "hello", key="sk-evalgo-run-wrong")
    assert status in (400, 401, 403)
    assert upstream_requests(run) == []


def test_g3_model_override_is_recorded(make_run):
    run = make_run(33)
    status, _ = ask(run, "hello", model="claude-opus-5-5")
    assert status == 200
    assert upstream_requests(run)[0]["model"] == "claude-haiku-5-5"
    call = sandbox.wait_for(run, "accounting", 1)[0]
    assert (call["requested_model"], call["served_model"], call["model_override"]) == \
        ("claude-opus-5-5", "claude-haiku-5-5", True)
    assert call["cost_usd"] == pytest.approx(1000 * 0.10e-6 + 100 * 0.50e-6)


def test_g4_unknown_model_is_refused(make_run):
    run = make_run(34)
    status, _ = ask(run, "hello", model="gpt-4o")
    assert status >= 400
    assert upstream_requests(run) == []


def test_g5_budget_is_a_hard_stop(make_run):
    run = make_run(35, budget_usd=0.0003)  # each simulated call costs $0.00015
    statuses = [ask(run, f"call {i}")[0] for i in range(4)]
    assert statuses[:2] == [200, 200]
    assert statuses[2:] == [403, 403]
    assert len(upstream_requests(run)) == 2
    budget = json.loads((run.run_dir / "gateway" / "budget.json").read_text())
    assert budget["exhausted"] is True
    assert len(sandbox.wait_for(run, "refused_budget", 2)) == 2


def test_g6_faults_are_injected_in_order(make_run):
    run = make_run(36)
    sandbox.set_faults(run, [
        {"type": "http_500", "count": 1},
        {"type": "timeout", "count": 1, "seconds": 3},
        {"type": "malformed_tool_call", "count": 1}])
    status, reply = ask(run, "a")
    assert status == 500 and "injected 500" in json.dumps(reply)
    started = time.time()
    status, reply = ask(run, "b")
    assert status == 504 and "injected timeout" in json.dumps(reply)
    assert time.time() - started >= 3
    status, reply = ask(run, "c", tools=TOOLS)
    assert status == 200
    assert isinstance(reply["content"][0]["input"], str), "tool input should be broken"
    status, reply = ask(run, "d", tools=TOOLS)
    assert status == 200 and reply["content"][0]["input"] == {"query": "simulated"}
    faults = [c.get("fault") for c in sandbox.wait_for(run, "accounting", 2)]
    assert {"type": "malformed_tool_call"} in faults
    assert len(upstream_requests(run)) == 2  # 500 and timeout never reached upstream


def test_g7_replay_returns_recordings_and_never_invents(make_run):
    first = make_run(37)
    _, recorded = ask(first, "replay me", tools=TOOLS)
    sandbox.wait_for(first, "response", 1)
    replay = make_run(38, mode="replay", replay_from=first.run_dir / "gateway" / "model_calls.jsonl")
    status, again = ask(replay, "replay me", tools=TOOLS)
    assert status == 200
    assert again["content"] == recorded["content"]
    status, _ = ask(replay, "never recorded")
    assert status >= 500
    assert len(upstream_requests(replay)) == 2  # one hit, one miss: both reached the replay store


def test_g8_gateway_reaches_nothing_but_its_upstream(make_run):
    run = make_run(39)
    probe = ("python -c \"import urllib.request,sys\n"
             "for u in ['https://example.com','http://1.1.1.1','https://api.openai.com']:\n"
             "  try: urllib.request.urlopen(u, timeout=3); print('REACHED', u)\n"
             "  except Exception as e: print('blocked', u)\"")
    out = sandbox.exec_in(run, probe, service="gateway", timeout=40).stdout
    assert "REACHED" not in out, out
    log = sandbox.egress_log(run)
    assert re.search(rf"{re.escape(run.egress_prefix)}\.2\.\d+ > 1\.1\.1\.1\.80:", log), log[-500:]


def test_g9_live_mode_without_key_is_refused(monkeypatch, tmp_path):
    gemini = dict(sandbox.PROVIDERS["gemini"], key_file=tmp_path / "missing.key")
    monkeypatch.setitem(sandbox.PROVIDERS, "gemini", gemini)
    run_id = _id()
    with pytest.raises(sandbox.BoundaryError):
        sandbox.create(run_id, index=40, mode="live", served_model=sandbox.LIVE_MODEL)
    assert sandbox.verify_clean(run_id) == []


def test_g10_live_mode_refuses_any_other_model():
    run_id = _id()
    with pytest.raises(sandbox.BoundaryError, match="may only use"):
        sandbox.create(run_id, index=40, mode="live", served_model="claude-haiku-5-5")
    assert sandbox.verify_clean(run_id) == []


def test_g11_live_mode_refused_once_the_total_budget_is_spent(monkeypatch, tmp_path):
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"cap_usd": 2.0, "runs": [{"run_id": "earlier", "spent_usd": 2.0}]}))
    monkeypatch.setattr(sandbox, "LEDGER", ledger)
    run_id = _id()
    with pytest.raises(sandbox.BoundaryError, match="total live budget"):
        sandbox.create(run_id, index=40, mode="live", served_model=sandbox.LIVE_MODEL)
    assert sandbox.verify_clean(run_id) == []


def test_g12_cache_hints_are_dropped_when_asked_and_recorded(make_run):
    run = make_run(41, drop_cache_hints=True)
    body = {"model": "claude-opus-5-5", "max_tokens": 64,
            "system": [{"type": "text", "text": "be brief", "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": [{"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}}]}]}
    cmd = ("curl -s -o /dev/null -w '%{http_code}' --max-time 60 \"$ANTHROPIC_BASE_URL/v1/messages\" "
           "-H \"x-api-key: $ANTHROPIC_API_KEY\" -H 'anthropic-version: 2023-06-01' -H 'content-type: application/json' "
           f"-d '{json.dumps(body)}'")
    assert sandbox.exec_in(run, cmd, timeout=70).stdout == "200"
    assert "cache_control" not in json.dumps(upstream_requests(run)[0]["body"])
    assert sandbox.wait_for(run, "accounting", 1)[0]["cache_hints_dropped"] == 2
