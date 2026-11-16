"""Optional OTel fan-out (I10): the collector config sends every signal to EvalGo and the team's
tool, each exporter on its own non-blocking queue, and never contains a secret."""

import pytest
import yaml

from evalgo import fanout


def test_two_exporters_in_every_pipeline_each_with_a_queue_that_never_blocks():
    cfg = fanout.collector_config("langfuse")
    pipes = cfg["service"]["pipelines"]
    assert set(pipes) == {"traces", "logs"}
    assert all(p["exporters"] == ["otlp_http/evalgo", "otlp_http/team"] for p in pipes.values())
    for name, exp in cfg["exporters"].items():
        assert exp["sending_queue"] == {"enabled": True, "queue_size": exp["sending_queue"]["queue_size"], "block_on_overflow": False}
        assert exp["retry_on_failure"]["enabled"]
    assert cfg["exporters"]["otlp_http/team"]["endpoint"] == "https://cloud.langfuse.com/api/public/otel"
    text = fanout.render(cfg, "langfuse")
    assert yaml.safe_load(text) == cfg and "EvalGo never depends" in text


@pytest.mark.parametrize("headers, ok", [
    ({"authorization": "Bearer ${env:TEAM_TOKEN}"}, True),
    ({"x-api-key": "${env:TEAM_KEY}"}, True),
    ({"authorization": "Bearer sk-live-1234567890"}, False),        # a secret, written in: refused
    ({"x-api-key": "${env:lower}"}, False),
    ({"bad header": "${env:X}"}, False),
])
def test_headers_only_reference_environment_variables(headers, ok):
    if ok:
        assert fanout.collector_config("otlp", "https://otel.example.com", headers)["exporters"]["otlp_http/team"]["headers"] == headers
    else:
        with pytest.raises(fanout.Invalid):
            fanout.collector_config("otlp", "https://otel.example.com", headers)


@pytest.mark.parametrize("endpoint", [None, "ftp://x", "https://user:pw@otel.example.com", "https://otel.example.com/?q=1"])
def test_bad_destinations_are_refused(endpoint):
    with pytest.raises(fanout.Invalid):
        fanout.collector_config("otlp", endpoint)


def test_older_collectors_get_the_old_exporter_name():
    cfg = fanout.collector_config("langsmith", exporter_type="otlphttp")
    assert set(cfg["exporters"]) == {"otlphttp/evalgo", "otlphttp/team"}
    with pytest.raises(fanout.Invalid):
        fanout.collector_config("langsmith", exporter_type="zipkin")
