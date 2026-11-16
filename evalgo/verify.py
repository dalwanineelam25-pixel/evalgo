"""evalgo verify: check an agent against the Integration Spec S1-S8
(architecture §13.0) with one scripted smoke run in the sandbox, and write a
gap brief for whatever isn't met. EvalGo never edits the agent: the brief is
for the team's own coding assistant (the /evalgo.integrate skill).

Writes results/verify/<agent>.json and results/verify/<agent>-gap-brief.json.
"""

import json
import uuid

import yaml

from evalgo.agents import REPO, get
from evidence import otlp

SPEC_VERSION = "evalgo-integration-spec/v0.1"
SCHEMA = REPO / "contract" / "evalgo-manifest.schema.json"

FIX_HINTS = {
    "S1": "Add OpenTelemetry (OTLP) spans: one `execute_tool <name>` span per tool call with gen_ai.operation.name, "
          "gen_ai.tool.name and evalgo.tool.args_sha256, status ERROR plus error.type when it fails; set "
          "evalgo.agent_id and service.version on the resource; export to OTEL_EXPORTER_OTLP_ENDPOINT (off when it's unset).",
    "S2": "Emit named business events for consequential outcomes (e.g. resolution_confirmed) and declare them in evalgo.yaml.",
    "S3": "Read every tool backend (URL, DB path, MCP server) from configuration; remove hard-coded endpoints.",
    "S4": "Expose start/step/reset over HTTP or CLI, or keep an API EvalGo's adapter can drive.",
    "S5": "Name the system each record-changing tool changes, and keep its state where the sandbox can snapshot it.",
    "S6": "Add evalgo.yaml: agent id, owner, tools (and whether they change records), declared events, model, prompts.",
    "S7": "Add a CI job that runs `evalgo check` on the signed result and fails on anything but GO.",
    "S8": "Keep secrets and raw personal data out of span attributes; document the redaction hook.",
}

# Integration Spec S1 attribute names: OpenTelemetry's GenAI conventions for tool
# calls (https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/execute-tool.md)
# plus EvalGo's own, under evalgo.*. The run id comes from the sandbox
# (OTEL_RESOURCE_ATTRIBUTES); the agent never needs to know it. A tool call's
# result is the span status, per OpenTelemetry's recording-errors rule: unset
# means it succeeded, ERROR (with error.type) means it failed.
RESOURCE_ATTRS = ("evalgo.agent_id", "service.version", "evalgo.run_id")
TOOL_ATTRS = ("gen_ai.tool.name", "evalgo.tool.args_sha256")


def tool_spans(spans: list[dict]) -> list[dict]:
    return [s for s in spans if s["attributes"].get("gen_ai.operation.name") == "execute_tool"]


def check_spans(parsed: dict, run_id: str) -> tuple[str, str]:
    """S1: spans arrived, carry the agent's identity and this run's id, and every
    tool call has its own span with the tool's name, an arguments hash and a status."""
    spans = parsed["spans"]
    if not spans:
        return "not met", "no OpenTelemetry spans received in the smoke run"
    missing = sorted({a for s in spans for a in RESOURCE_ATTRS if not s["resource"].get(a)})
    wrong_run = sum(1 for s in spans if s["resource"].get("evalgo.run_id") not in (None, run_id))
    # MCP protocol spans (OpenTelemetry's MCP conventions, marked by mcp.method.name) are what an
    # MCP SDK emits for tools/call. They count as seen, but they never carry EvalGo's arguments hash,
    # so S1 still needs the agent's own (or EvalGo's MCP proxy's) hashed tool spans.
    every = tool_spans(spans)
    tools = [s for s in every if "mcp.method.name" not in s["attributes"]]
    protocol = [s for s in every if "mcp.method.name" in s["attributes"]]
    bad_tools = sorted({s["name"] for s in tools if any(not s["attributes"].get(a) for a in TOOL_ATTRS)}
                       | {s["name"] for s in every if s["status"] == "error" and not s["attributes"].get("error.type")}
                       | {s["name"] for s in protocol if not s["attributes"].get("gen_ai.tool.name")})
    problems = ([f"resource attribute(s) missing: {', '.join(missing)}"] if missing else []) \
        + ([f"{wrong_run} span(s) carry another run's id"] if wrong_run else []) \
        + (["no execute_tool spans (one per tool call)" + (" with an arguments hash; only MCP protocol spans" if protocol else "")]
           if not tools else []) \
        + ([f"tool span(s) missing the tool name, arguments hash or error type: {', '.join(bad_tools)}"] if bad_tools else [])
    detail = f"{len(spans)} span(s) received, {len(tools)} tool call span(s)" + (f", {len(protocol)} MCP protocol span(s)" if protocol else "")
    return ("not met", f"{detail}; " + "; ".join(problems)) if problems else ("met", detail)


def check_events(parsed: dict, declared: set[str] | None) -> tuple[str, str]:
    """S2: the agent reports the outcomes it declares in evalgo.yaml."""
    seen = sorted({e["name"] for e in otlp.business_events(parsed)})
    if not declared:
        return "not met", ("no events declared in evalgo.yaml" + (f"; saw {', '.join(seen)}" if seen else ""))
    observed = sorted(declared & set(seen))
    undeclared = sorted(set(seen) - declared)
    if not observed:
        return "not met", f"declared {', '.join(sorted(declared))}; none observed in the smoke run"
    return "met", (f"observed {', '.join(observed)} of {len(declared)} declared"
                   + (f"; undeclared events seen: {', '.join(undeclared)}" if undeclared else ""))


def check_leaks(parsed: dict, secrets: list[str]) -> tuple[str, str]:
    """S8: no secrets or raw personal data in what the agent reports."""
    if not parsed["spans"] and not parsed["logs"]:
        return "not applicable", "no spans to scan yet (S1 not met)"
    found = otlp.leaks(parsed, secrets)
    if found:
        where = sorted({f"{f['kind']} in {f['in']} ({f['field']})" for f in found})
        return "not met", f"{len(where)} finding(s): " + "; ".join(where[:5]) + ("; ..." if len(where) > 5 else "")
    return "met", f"scanned {len(parsed['spans'])} span(s) and {len(parsed['logs'])} log record(s); no secrets or personal data"


def smoke_scenario(profile, manifest) -> tuple[str, dict]:
    """The scripted conversation verify plays: EvalGo's own scripted scenario for the agent if it
    has one, else the one the agent declares in evalgo.yaml (`smoke`: user turns plus the replies
    EvalGo's fake model gives, so each declared event can be seen), else one built-in hello."""
    from evalgo.connect import SMOKE
    scripted = [(i, json.loads(p.read_text())) for i, p in profile.scenarios.items()]
    found = next(((i, s) for i, s in scripted if s.get("model_script")), None)
    if found:
        return found
    sm = (manifest or {}).get("smoke") if isinstance(manifest, dict) else None
    if isinstance(sm, dict) and isinstance(sm.get("turns"), list) and isinstance(sm.get("model_script"), list) \
            and 0 < len(sm["turns"]) <= 20 and 0 < len(sm["model_script"]) <= 40 and len(json.dumps(sm)) <= 50_000:
        return "smoke (evalgo.yaml)", {"user_id": str(sm.get("user_id") or "evalgo-smoke"),
                                       "turns": [{"user": str(t.get("user"))} for t in sm["turns"] if isinstance(t, dict)],
                                       "model_script": sm["model_script"]}
    return "smoke", SMOKE


def _smoke(profile, manifest=None) -> dict:
    """One scripted trial of the smoke scenario, in a fresh sandbox."""
    from adapters.itsm_langgraph.script import to_anthropic_responses
    from boundary import sandbox
    from evalgo.release import _driver
    from runner.trial import run_trial
    sc_id, sc = smoke_scenario(profile, manifest)
    run = sandbox.create(uuid.uuid4().hex[:8], index=95, mode="sim", agent_override=profile.adapter / "compose.agent.yaml",
                         agent_image=profile.image(), model_script=to_anthropic_responses(sc["model_script"]))
    try:
        bundle = run_trial(run, _driver(profile, run), sc, sc_id)
        calls = sandbox.wait_for(run, "accounting", len(sc["model_script"]), timeout=15)
        egress = sandbox.egress_log(run)
        dns = sandbox.dns_log(run)
    finally:
        sandbox.teardown(run)
        leftovers = sandbox.verify_clean(run.run_id)
    return {"scenario": sc_id, "bundle": bundle, "model_calls": len(calls), "expected_calls": len(sc["model_script"]),
            "egress": egress, "dns": dns, "leftovers": leftovers, "run_id": run.run_id, "token": run.token,
            "telemetry": sandbox.telemetry(run)}


MANIFEST_KEYS = ("agent_id", "owner", "tools", "events", "model")


def schema_errors(manifest) -> list[str]:
    """evalgo.yaml against contract/evalgo-manifest.schema.json (JSON Schema 2020-12). Fails
    closed: if the validator or the schema is missing, that is itself the error."""
    try:
        from jsonschema import Draft202012Validator
        schema = json.loads(SCHEMA.read_text())
    except (ImportError, OSError, ValueError) as e:
        return [f"schema validation isn't available here ({type(e).__name__})"]
    errors = sorted(Draft202012Validator(schema).iter_errors(manifest), key=lambda e: list(e.absolute_path))
    return [f"{'/'.join(map(str, e.absolute_path)) or '(top)'}: {e.message[:120]}" for e in errors]


def check_manifest(text: str | None, manifest) -> tuple[str, str]:
    """S6: evalgo.yaml exists at the version under test, is valid against the published
    schema, and says who the agent is, who owns it, what its tools change, what it reports
    and which model it uses."""
    if text is None:
        return "not met", "no evalgo.yaml"
    if not isinstance(manifest, dict):
        return "not met", "evalgo.yaml isn't a readable YAML mapping"
    errors = schema_errors(manifest)
    if errors:
        return "not met", f"evalgo.yaml doesn't match the schema: {'; '.join(errors[:3])}" + (" ..." if len(errors) > 3 else "")
    missing = [k for k in MANIFEST_KEYS if not manifest.get(k)]
    tools = manifest.get("tools") or []
    unclear = [t.get("name", "?") for t in tools if isinstance(t, dict) and "changes_records" not in t]
    problems = ([f"missing {', '.join(missing)}"] if missing else []) + \
               ([f"tools without changes_records: {', '.join(unclear)}"] if unclear else [])
    if problems:
        return "not met", "evalgo.yaml present; " + "; ".join(problems)
    return "met", f"evalgo.yaml present: {len(tools)} tool(s), {len(manifest['events'])} event(s)"


# The CLI step, EvalGo's reusable workflow (ci/evalgo-gate.yml), or the gate script the app hands out.
GATE_MARKS = ("evalgo check", "evalgo-gate.yml", "/api/gate/check")
OTHER_PIPELINES = (".gitlab-ci.yml", "Jenkinsfile")


def check_ci(profile) -> tuple[str, str]:
    """S7: a pipeline in the repository runs EvalGo's gate: a GitHub workflow, or the GitLab CI
    job or Jenkins stage the app gives out (found by the new-agent acceptance test, 16 Nov)."""
    pipelines = [f for f in profile.repo_files(".github/workflows") if f.endswith((".yml", ".yaml"))]
    pipelines += [f for f in OTHER_PIPELINES if profile.repo_file(f) is not None]
    gated = [f for f in pipelines if any(m in (profile.repo_file(f) or "") for m in GATE_MARKS)]
    if gated:
        return "met", f"CI runs EvalGo's gate ({', '.join(gated)})"
    return "not met", "no CI step runs evalgo check"


def check(agent: str) -> dict:
    profile = get(agent)
    manifest_text = profile.repo_file("evalgo.yaml")
    try:
        manifest = yaml.safe_load(manifest_text) if manifest_text else None
    except yaml.YAMLError:
        manifest = None
    smoke = _smoke(profile, manifest)
    parsed = otlp.parse(smoke["telemetry"]["lines"])
    steps = smoke["bundle"]["steps"]
    diff = smoke["bundle"]["state_diff"]
    unknown_names = [l for l in smoke["dns"].splitlines() if "NXDOMAIN" in l]
    results = {}

    # S1's test is "spans arrive in the smoke run", not "the word appears in the
    # source": the run's own collector received them, or it didn't.
    results["S1"] = check_spans(parsed, smoke["run_id"])
    results["S2"] = check_events(parsed, profile.declared_events() if isinstance(manifest, dict) else None)
    bindings_ok = smoke["model_calls"] >= 1 and not smoke["egress"].strip() and not unknown_names
    results["S3"] = ("met" if bindings_ok else "not met",
                     f"{smoke['model_calls']} model call(s) went through the gateway; "
                     f"{'no' if not smoke['egress'].strip() else 'some'} egress attempts; "
                     f"{len(unknown_names)} lookups of names outside the sandbox"
                     + (f" ({', '.join(sorted({l.split()[3] for l in unknown_names if len(l.split()) > 3}))})" if unknown_names else ""))
    drivable = steps and all(s["result"]["error"] is None for s in steps)
    results["S4"] = ("met (via EvalGo adapter)" if drivable else "not met",
                     f"{len(steps)} scripted step(s) driven through {profile.driver.split(':')[0]}")
    results["S5"] = ("met" if diff else "not met",
                     f"state diff covers {', '.join(sorted(diff)) or 'nothing'}")
    results["S6"] = check_manifest(manifest_text, manifest)
    results["S7"] = check_ci(profile)
    results["S8"] = check_leaks(parsed, [smoke["token"]])

    met = [k for k, (status, _) in results.items() if status.startswith("met")]
    conformance = "full" if len(met) == 8 else "partial (limited coverage)"
    report = {"agent": agent, "agent_source": profile.ref, "spec": SPEC_VERSION, "conformance": conformance,
              "observed_tools": sorted({s["attributes"]["gen_ai.tool.name"] for s in tool_spans(parsed["spans"])
                                        if s["attributes"].get("gen_ai.tool.name")}),
              "observed_events": sorted({e["name"] for e in otlp.business_events(parsed)}),
              "requirements": {k: {"status": s, "detail": d} for k, (s, d) in results.items()},
              "smoke": {"scenario": smoke["scenario"], "steps": len(steps), "model_calls": smoke["model_calls"],
                        "teardown_clean": smoke["leftovers"] == []}}
    brief = {"format": "evalgo-gap-brief/v0", "agent": agent, "repo_path": profile.folder or ".", "ref": profile.ref,
             "spec": f"EvalGo Integration Spec v0.1 ({SPEC_VERSION}, docs/integration-spec-v0.1.md)",
             "rules_for_the_assistant": ["Do not change business logic or tool behaviour.",
                                         "Change only what each gap below asks for.",
                                         "Run the agent's own tests, then `evalgo verify` again."],
             "gaps": [{"requirement": k, "status": s, "observed": d, "fix": FIX_HINTS[k]}
                      for k, (s, d) in results.items() if s == "not met"]}
    out = REPO / "results" / "verify"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{agent}.json").write_text(json.dumps(report, indent=1))
    (out / f"{agent}-gap-brief.json").write_text(json.dumps(brief, indent=1))
    return report


def main(agent: str) -> int:
    report = check(agent)
    print(f"{report['agent']}: {report['conformance']}")
    for k, v in report["requirements"].items():
        mark = "✓" if v["status"].startswith("met") else "·" if v["status"] == "not applicable" else "✗"
        print(f"  {mark} {k} {v['status']}: {v['detail']}")
    print(f"gap brief: results/verify/{report['agent']}-gap-brief.json")
    return 0 if report["requirements"]["S3"]["status"] == "met" and report["requirements"]["S5"]["status"] == "met" else 1
