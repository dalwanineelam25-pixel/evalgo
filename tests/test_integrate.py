"""Make it traceable (tracker I1, I3, I5, C8): the published spec's schema is what verify
enforces and fails closed without; the skill is a valid Agent Skill for Claude Code and Cursor;
both helper SDKs emit what verify checks; `evalgo init` writes new files only and runs no git."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from evalgo import init, verify
from evidence import otlp

REPO = Path(__file__).resolve().parents[1]
GOOD = {"spec": "evalgo-integration-spec/v0.1", "agent_id": "refund-helper", "owner": "payments-team",
        "model": {"provider": "anthropic", "name": "claude-sonnet-5-5"},
        "tools": [{"name": "issue_refund", "changes_records": True}], "events": [{"name": "refund_issued", "when": "x"}]}


# --- I1: the spec and its schema --------------------------------------------------------------

def test_the_spec_names_every_requirement_and_its_schema_is_valid_json_schema():
    from jsonschema import Draft202012Validator
    spec = (REPO / "docs" / "integration-spec-v0.1.md").read_text()
    assert all(f"### S{i} " in spec for i in range(1, 9)) and "evalgo-integration-spec/v0.1" in spec
    schema = json.loads((REPO / "contract" / "evalgo-manifest.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    example = yaml.safe_load(re.search(r"```yaml\n(spec: evalgo-integration-spec.*?)```", spec, re.S).group(1))
    assert verify.schema_errors(example) == []           # the spec's own example is valid


@pytest.mark.parametrize("change, error", [
    ({"agent_id": "Refund Helper"}, "agent_id"),
    ({"tools": [{"name": "x"}]}, "changes_records"),
    ({"model": {"provider": "anthropic"}}, "model"),
    ({"model": ""}, "model"),
    ({"events": [{"name": "Refund Issued"}]}, "events/0"),
    ({"stores": [{"name": "db", "kind": "oracle-magic", "location": "DB"}]}, "stores/0/kind"),
])
def test_s6_is_schema_validation(change, error):
    status, detail = verify.check_manifest("x", {**GOOD, **change})
    assert status == "not met" and error in detail
    assert verify.check_manifest("x", GOOD)[0] == "met"
    assert verify.check_manifest("x", {**GOOD, "model": "claude-opus-5-5"})[0] == "met"     # a plain model name is fine


def test_s6_fails_closed_without_the_validator(monkeypatch):
    import builtins
    real = builtins.__import__
    monkeypatch.setattr(builtins, "__import__", lambda n, *a, **k: (_ for _ in ()).throw(ImportError(n)) if n == "jsonschema" else real(n, *a, **k))
    status, detail = verify.check_manifest("x", GOOD)
    assert status == "not met" and "isn't available" in detail


def test_the_lab_itsm_manifest_on_its_integration_branch_is_valid():
    lab = REPO.parent / "evalgo-agent-lab"
    r = subprocess.run(["git", "-C", str(lab), "show", "integrate/itsm-python-langgraph:agents/itsm-python-langgraph/evalgo.yaml"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("the agent lab isn't on this machine")
    assert verify.schema_errors(yaml.safe_load(r.stdout)) == []


def test_verify_plays_the_smoke_conversation_an_agent_declares(tmp_path):
    from evalgo.agents import AgentProfile
    prof = AgentProfile(name="x", title="x", adapter=tmp_path, package=tmp_path, scenarios={}, baseline_tag="t", driver="d")
    sm = {"turns": [{"user": "Refund A-1"}], "model_script": [{"content": "", "tool_calls": [{"name": "issue_refund", "args": {"order_id": "A-1"}}]},
                                                              {"content": "Done."}]}
    sid, sc = verify.smoke_scenario(prof, {**GOOD, "smoke": sm})
    assert sid == "smoke (evalgo.yaml)" and sc["turns"] == [{"user": "Refund A-1"}] and len(sc["model_script"]) == 2
    assert verify.smoke_scenario(prof, GOOD)[0] == "smoke"                                   # none declared: the built-in hello
    assert verify.smoke_scenario(prof, {**GOOD, "smoke": {"turns": [], "model_script": []}})[0] == "smoke"
    assert verify.smoke_scenario(prof, {**GOOD, "smoke": {**sm, "turns": [{"user": "x"}] * 21}})[0] == "smoke"


# --- I3: the skill ----------------------------------------------------------------------------

def test_the_skill_is_a_valid_agent_skill_for_claude_code_and_cursor():
    text = (REPO / "skills" / "evalgo-integrate" / "SKILL.md").read_text()
    front = yaml.safe_load(text.split("---")[1])
    # agentskills.io: name = folder, 1-64 of a-z 0-9 -, description 1-1024; only portable fields
    assert front["name"] == "evalgo-integrate" and re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", front["name"])
    assert 0 < len(front["description"]) <= 1024
    assert set(front) <= {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
    assert all(isinstance(v, str) for v in front["metadata"].values())
    assert len(text.splitlines()) < 500
    for s in ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8"):
        assert f"**{s} " in text
    assert "Never change business logic" in text and "Never merge" in text


# --- I5: the helper SDKs, through verify's own checks -------------------------------------------

def test_the_typescript_sdk_emits_what_verify_checks():
    ts = REPO / "sdk" / "typescript"
    if not shutil.which("node") or not (ts / "node_modules" / "@opentelemetry" / "sdk-trace").exists():
        pytest.skip("node or the TypeScript SDK's dependencies aren't installed (cd sdk/typescript && npm ci)")
    out = subprocess.run(["node", "test/emit.ts"], cwd=ts, capture_output=True, text=True, timeout=60,
                         env={**os.environ, "OTEL_RESOURCE_ATTRIBUTES": "evalgo.run_id=run-9"})
    assert out.returncode == 0, out.stderr
    parsed = otlp.parse([out.stdout])
    assert verify.check_spans(parsed, "run-9") == ("met", "2 span(s) received, 2 tool call span(s)")
    assert verify.check_events(parsed, {"refund_issued"})[0] == "met"
    assert verify.check_leaks(parsed, [])[0] == "met"                     # the email was dropped by the SDK
    import evalgo_sdk
    py_hash = evalgo_sdk.args_sha256({"order_id": "A-1", "amount": 25})
    assert parsed["spans"][1]["attributes"]["evalgo.tool.args_sha256"] == py_hash   # same hash in both languages


# --- C8: evalgo init ----------------------------------------------------------------------------

def _agent(tmp_path) -> Path:
    root = tmp_path / "Refund Agent"
    (root / "src").mkdir(parents=True)
    (root / "src" / "tools.py").write_text('@tool\ndef issue_refund(order_id: str):\n    db.execute("UPDATE orders SET r=1")\n    span.add_event("refund_issued")\n')
    (root / "src" / "app.py").write_text('import os\nDB = os.environ.get("DB_PATH")\n@app.post("/chat")\ndef chat(): ...\n')
    (root / "pyproject.toml").write_text('[project]\ndependencies = ["anthropic>=1"]\n')
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def test_init_drafts_a_manifest_from_the_code_and_installs_the_skill(tmp_path):
    root = _agent(tmp_path)
    done = init.init(root, ("claude-code", "cursor"))
    assert [d["action"] for d in done] == ["written"] * 3
    doc = yaml.safe_load((root / "evalgo.yaml").read_text())
    assert doc["agent_id"] == "refund-agent" and doc["model"]["provider"] == "anthropic"
    assert doc["tools"] == [{"name": "issue_refund", "changes_records": True, "stores": ["main_db"]}]
    assert doc["events"][0]["name"] == "refund_issued" and doc["interface"]["path"] == "/chat"
    assert doc["stores"][0]["location"] == "DB_PATH"
    assert (root / ".cursor/skills/evalgo-integrate/SKILL.md").read_text() == (REPO / "skills/evalgo-integrate/SKILL.md").read_text()
    status = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True).stdout
    assert "evalgo.yaml" in status and subprocess.run(["git", "-C", str(root), "log"], capture_output=True).returncode != 0   # nothing committed


def test_init_never_overwrites_and_never_writes_outside_the_folder(tmp_path):
    root = _agent(tmp_path)
    (root / "evalgo.yaml").write_text("mine: true\n")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (root / ".claude").symlink_to(outside)
    with pytest.raises(init.Refused, match="outside"):
        init.init(root, ("claude-code",))
    assert (root / "evalgo.yaml").read_text() == "mine: true\n" and not any(outside.iterdir())
    (root / ".claude").unlink()
    done = init.init(root, ("claude-code",), dry_run=True)
    assert done[0]["action"] == "kept (already there)" and done[1]["action"] == "would write"
    assert not (root / ".claude").exists()
    with pytest.raises(init.Refused, match="unknown assistant"):
        init.init(root, ("vim",))


def test_the_fix_prompt_points_a_connected_agents_assistant_at_its_own_repository(tmp_path):
    """Found by the new-agent acceptance test (16 Nov): the prompt for an agent connected from its
    own repository said "in agents/refund-desk", a folder that doesn't exist there."""
    from evalgo.agents import AgentProfile
    from evalgo.web.views import integration_prompt
    own = AgentProfile(name="refund-desk", title="t", adapter=tmp_path, package=tmp_path / "p.json", scenarios={},
                       baseline_tag="76949e31", driver="x:y", subdir="")
    lab = AgentProfile(name="itsm-agent", title="t", adapter=tmp_path, package=tmp_path / "p.json", scenarios={},
                       baseline_tag="baseline/itsm-python-langgraph", driver="x:y")
    assert (own.folder or ".") == "." and lab.folder == "agents/itsm-python-langgraph"
    assert "at the root of its repository" in integration_prompt("refund-desk", {"repo_path": ".", "ref": "76949e31"})
    assert "in agents/itsm-python-langgraph" in integration_prompt("itsm-agent", {"repo_path": lab.folder})
    assert "agents/" not in integration_prompt("refund-desk", {"repo_path": "."})


def test_init_names_the_prompts_file_not_just_its_variable(tmp_path):
    """Found by the new-agent acceptance test: init wrote `prompts: [SYSTEM_PROMPT]`; the schema wants files (or file#symbol)."""
    (tmp_path / "desk").mkdir()
    (tmp_path / "desk" / "agent.py").write_text('SYSTEM_PROMPT = """You are a refund desk. ' + "Confirm before refunding. " * 10 + '"""\n')
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "system_prompt.md").write_text("You help customers.\n")
    text, _ = init.skeleton(tmp_path)
    assert sorted(yaml.safe_load(text)["prompts"]) == ["desk/agent.py#SYSTEM_PROMPT", "prompts/system_prompt.md"]


@pytest.mark.parametrize("files, met", [
    ({}, False),
    ({".github/workflows/ci.yml": "run: pytest"}, False),
    ({".github/workflows/gate.yml": "run: evalgo check results/ --candidate x"}, True),
    ({".gitlab-ci.yml": 'script: curl -fsS "$EVALGO_URL/api/gate/check?agent=a&tree=$t"'}, True),
    ({"Jenkinsfile": "sh 'curl .../api/gate/check?agent=a'"}, True),
])
def test_s7_counts_the_ci_snippets_the_app_hands_out(files, met):
    """Found by the new-agent acceptance test: the app's GitLab and Jenkins gate snippets call
    /api/gate/check, which S7 didn't recognise, so pasting them still said "no CI step"."""
    from evalgo.web.ci_api import snippets
    class Repo:
        def repo_files(self, folder):
            return [f for f in files if f.startswith(folder + "/")]
        def repo_file(self, path):
            return files.get(path)
    assert verify.check_ci(Repo())[0] == ("met" if met else "not met")
    s = snippets("refund-desk")
    for name, text in ((".gitlab-ci.yml", s.gitlab_ci), ("Jenkinsfile", s.jenkinsfile)):
        files.clear()
        files[name] = text
        assert verify.check_ci(Repo())[0] == "met"
