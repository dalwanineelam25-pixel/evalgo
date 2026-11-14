"""evalgo verify: check an agent against the Integration Spec S1-S8
(architecture §13.0) with one scripted smoke run in the sandbox, and write a
gap brief for whatever isn't met. EvalGo never edits the agent: the brief is
for the team's own coding assistant (the /evalgo.integrate skill).

Writes results/verify/<agent>.json and results/verify/<agent>-gap-brief.json.
"""

import json
import re
import subprocess
import uuid
from pathlib import Path

from evalgo.agents import LAB, REPO, get

FIX_HINTS = {
    "S1": "Add OpenTelemetry (OTLP) spans for every model and tool call with the EvalGo attributes "
          "(agent id, version, run id, tool name, arguments hash, result status); export to OTEL_EXPORTER_OTLP_ENDPOINT.",
    "S2": "Emit named business events for consequential outcomes (e.g. resolution_confirmed) and declare them in evalgo.yaml.",
    "S3": "Read every tool backend (URL, DB path, MCP server) from configuration; remove hard-coded endpoints.",
    "S4": "Expose start/step/reset over HTTP or CLI, or keep an API EvalGo's adapter can drive.",
    "S5": "Name the system each record-changing tool changes, and keep its state where the sandbox can snapshot it.",
    "S6": "Add evalgo.yaml: agent id, owner, tools (and whether they change records), declared events, model, prompts.",
    "S7": "Add a CI job that runs `evalgo check` on the signed result and fails on anything but GO.",
    "S8": "Keep secrets and raw personal data out of span attributes; document the redaction hook.",
}


def _smoke(profile) -> dict:
    """One scripted trial of the first scenario, in a fresh sandbox."""
    from adapters.itsm_langgraph.script import to_anthropic_responses
    from boundary import sandbox
    from evalgo.release import _driver
    from runner.trial import run_trial
    sc_id, sc_path = next(iter(profile.scenarios.items()))
    sc = json.loads(sc_path.read_text())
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
            "egress": egress, "dns": dns, "leftovers": leftovers}


def check(agent: str) -> dict:
    profile = get(agent)
    lab_name = profile.baseline_tag.split("/", 1)[1]
    repo_dir = LAB / "agents" / lab_name
    smoke = _smoke(profile)
    steps = smoke["bundle"]["steps"]
    diff = smoke["bundle"]["state_diff"]
    unknown_names = [l for l in smoke["dns"].splitlines() if "NXDOMAIN" in l]
    results = {}

    # S1's test is "spans arrive in the smoke run", not "the word appears in the
    # source". The slice has no span collector yet, so nothing can arrive.
    spans_received = 0
    results["S1"] = ("met" if spans_received else "not met",
                     "no OpenTelemetry spans received in the smoke run")
    results["S2"] = ("not met", "no business events observed in the smoke run")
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
    has_manifest = (repo_dir / "evalgo.yaml").exists()
    results["S6"] = ("met" if has_manifest else "not met", "evalgo.yaml present" if has_manifest else "no evalgo.yaml")
    ci_files = list(repo_dir.glob(".github/workflows/*")) + list((LAB / ".github" / "workflows").glob("*"))
    has_ci = any("evalgo" in f.read_text(errors="ignore") for f in ci_files if f.is_file())
    results["S7"] = ("met" if has_ci else "not met", "CI runs evalgo check" if has_ci else "no CI step runs evalgo check")
    results["S8"] = ("not applicable", "no spans to scan yet (S1 not met)")

    met = [k for k, (status, _) in results.items() if status.startswith("met")]
    conformance = "full" if len(met) == 8 else "partial (limited coverage)"
    report = {"agent": agent, "agent_source": f"{profile.baseline_tag}", "conformance": conformance,
              "requirements": {k: {"status": s, "detail": d} for k, (s, d) in results.items()},
              "smoke": {"scenario": smoke["scenario"], "steps": len(steps), "model_calls": smoke["model_calls"],
                        "teardown_clean": smoke["leftovers"] == []}}
    brief = {"format": "evalgo-gap-brief/v0", "agent": agent, "repo_path": f"agents/{lab_name}",
             "spec": "EvalGo Integration Spec v0.1 (architecture §13.0)",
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
