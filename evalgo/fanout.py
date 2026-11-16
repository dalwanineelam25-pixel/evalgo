"""Optional OTel fan-out to the team's own trace tool (Arch §5.5; UX §13.1; tracker I10).

Persona: engineer (and the platform lead). Job: "keep using Langfuse / LangSmith / Datadog for deep
debugging while EvalGo gets the same traces", off by default, and EvalGo never depends on it.

The fan-out happens where OpenTelemetry says it should: in the OpenTelemetry Collector, with one
receiver and two exporters in the same pipeline (https://opentelemetry.io/docs/collector/configuration/).
EvalGo writes that collector config; it doesn't forward anything itself and holds no secrets: each
header names an environment variable the collector reads (`${env:NAME}`). Each exporter has its own
sending queue that drops rather than blocks (`block_on_overflow: false`), so a team tool that is down
never delays or loses EvalGo's copy (exporterhelper: sending_queue, retry_on_failure).

Since Collector v0.165 the OTLP/HTTP exporter is `otlp_http`; `otlphttp` is the deprecated alias
older collectors know. `exporter_type` picks one.
"""

import re

import yaml

# Vendor OTLP endpoints, from each vendor's OpenTelemetry docs; the collector appends /v1/traces.
PRESETS = {
    "langfuse": {"label": "Langfuse", "endpoint": "https://cloud.langfuse.com/api/public/otel",
                 "headers": {"Authorization": "Basic ${env:LANGFUSE_OTLP_AUTH}"}},
    "langsmith": {"label": "LangSmith", "endpoint": "https://api.smith.langchain.com/otel",
                  "headers": {"x-api-key": "${env:LANGSMITH_API_KEY}"}},
    "datadog": {"label": "Datadog (through your Datadog Agent's OTLP receiver)", "endpoint": "${env:DD_OTLP_HTTP_ENDPOINT}",
                "headers": {}},
    "otlp": {"label": "Any OTLP/HTTP backend", "endpoint": None, "headers": {}},
}
ENV_REF = re.compile(r"^\$\{env:[A-Z][A-Z0-9_]{0,63}\}$")
HEADER = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")


class Invalid(ValueError):
    pass


def _endpoint(url: str | None) -> str:
    if not url:
        raise Invalid("give the destination's OTLP/HTTP address")
    if ENV_REF.fullmatch(url):
        return url
    if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:\d{1,5})?(/[A-Za-z0-9._~/-]*)?", url) or "@" in url:
        raise Invalid("the address must be http(s)://host[:port][/path], with no user or password")
    return url.rstrip("/")


def _headers(headers: dict[str, str]) -> dict[str, str]:
    """Header values may only reference environment variables: no secret is ever written here."""
    out = {}
    for k, v in (headers or {}).items():
        if not HEADER.fullmatch(k):
            raise Invalid(f"{k!r} isn't a header name")
        refs = re.findall(r"\$\{env:[^}]*\}", v)
        literal = re.sub(r"\$\{env:[^}]*\}", "", v).strip()
        if not refs or any(not ENV_REF.fullmatch(r) for r in refs) or literal not in ("", "Bearer", "Basic"):
            raise Invalid(f"the {k} header must reference an environment variable, like Bearer ${{env:TEAM_TOKEN}}")
        out[k] = v
    return out


def _exporter(endpoint: str, headers: dict, queue: int) -> dict:
    return {"endpoint": endpoint, **({"headers": headers} if headers else {}),
            "sending_queue": {"enabled": True, "queue_size": queue, "block_on_overflow": False},
            "retry_on_failure": {"enabled": True, "max_elapsed_time": "60s"}}


def collector_config(destination: str, endpoint: str | None = None, headers: dict | None = None,
                     evalgo_endpoint: str = "${env:EVALGO_OTLP_ENDPOINT}", exporter_type: str = "otlp_http",
                     signals: tuple[str, ...] = ("traces", "logs")) -> dict:
    """A collector config: one OTLP receiver, EvalGo's intake plus the team's tool as exporters."""
    if destination not in PRESETS:
        raise Invalid(f"destination must be one of {', '.join(PRESETS)}")
    if exporter_type not in ("otlp_http", "otlphttp"):
        raise Invalid("exporter_type is otlp_http (Collector v0.165+) or otlphttp (older)")
    preset = PRESETS[destination]
    team_endpoint = _endpoint(endpoint or preset["endpoint"])
    team_headers = _headers(headers if headers is not None else preset["headers"])
    evalgo, team = f"{exporter_type}/evalgo", f"{exporter_type}/team"
    return {
        "receivers": {"otlp": {"protocols": {"http": {"endpoint": "0.0.0.0:4318"}, "grpc": {"endpoint": "0.0.0.0:4317"}}}},
        "processors": {"memory_limiter": {"check_interval": "1s", "limit_mib": 256, "spike_limit_mib": 64}},
        "exporters": {
            evalgo: _exporter(_endpoint(evalgo_endpoint), {"Authorization": "Bearer ${env:EVALGO_INGEST_KEY}"}, 5000),
            team: _exporter(team_endpoint, team_headers, 1000),
        },
        "service": {"pipelines": {s: {"receivers": ["otlp"], "processors": ["memory_limiter"], "exporters": [evalgo, team]}
                                  for s in signals}},
    }


def render(cfg: dict, destination: str) -> str:
    head = (f"# OpenTelemetry Collector: send the same traces to EvalGo and to {PRESETS[destination]['label']}.\n"
            "# Generated by EvalGo (Arch §5.5, optional fan-out, off by default). EvalGo never depends on the second\n"
            "# destination: each exporter has its own queue, which drops instead of blocking when its destination is down.\n"
            "# Secrets are never written here: set EVALGO_OTLP_ENDPOINT, EVALGO_INGEST_KEY and the team tool's variables\n"
            "# in the collector's environment. Point your agent at this collector (OTEL_EXPORTER_OTLP_ENDPOINT).\n")
    return head + yaml.safe_dump(cfg, sort_keys=False)
