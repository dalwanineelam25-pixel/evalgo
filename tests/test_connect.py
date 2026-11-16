"""Connect agent (O24): untrusted input is refused, and what's generated is configuration only."""

import pytest
import yaml

from evalgo import jobs
from evalgo.connect import Invalid, compose, http_config, validate

GOOD = {"name": "my-agent", "title": "Support agent", "source": {"kind": "bundle", "file": "my-agent.bundle", "origin": "my-agent"},
        "port": 8000, "health": "/health", "chat": {"path": "/chat", "message_field": "message", "reply_field": "reply",
                                                     "session_field": "conversation_id"},
        "user_header": None, "state_db": {"env": "DB_PATH", "file": "app.db"}, "env": {"MODEL": "claude-sonnet-5-5"}}


@pytest.mark.parametrize("change, reason", [
    ({"name": "My Agent"}, "name"),
    ({"name": "../etc"}, "name"),
    ({"source": {"kind": "github", "url": "https://evil.example/x/y"}}, "GitHub link"),
    ({"source": {"kind": "bundle", "file": "../../etc/passwd"}}, "bundle"),
    ({"port": 0}, "port"),
    ({"chat": {**GOOD["chat"], "path": "chat; rm -rf /"}}, "chat path"),
    ({"env": {"ANTHROPIC_API_KEY": "x"}}, "set by EvalGo's sandbox"),
    ({"env": {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://elsewhere"}}, "set by EvalGo's sandbox"),
    ({"env": {"X": "$(whoami)"}}, r"no \$"),
    ({"state_db": {"env": "HOME", "file": "app.db"}}, "set by EvalGo's sandbox"),
    ({"extra": 1}, "unknown fields"),
])
def test_untrusted_connect_requests_are_refused(change, reason):
    with pytest.raises(Invalid, match=reason):
        validate({**GOOD, **change})


def test_the_driver_settings_follow_the_agent():
    cfg = http_config(validate(GOOD))
    assert cfg["base_url"] == "http://agent:8000" and cfg["health"] == "/health"
    assert cfg["message"]["body"] == {"message": "{message}", "conversation_id": "{session}"}
    assert cfg["state_dbs"] == ["/state/app.db"] and cfg["headers"] == {}


def test_the_sandbox_settings_are_the_agents_own_image_and_nothing_more():
    doc = yaml.safe_load(compose(validate(GOOD), None, ["python", "/app/app.py"]))
    agent = doc["services"]["agent"]
    assert agent["image"] == "${AGENT_IMAGE}" and agent["command"] == ["python", "/app/app.py"]
    assert agent["environment"]["DB_PATH"] == "/state/app.db" and agent["environment"]["HOST"] == "0.0.0.0"
    assert "networks" not in agent and "runtime" not in agent   # gVisor and the network come from the base template
    assert not any(k in agent["environment"] for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"))
    assert doc["volumes"]["state"]["driver_opts"]["type"] == "tmpfs"


def test_a_connect_job_is_checked_like_any_other():
    req = {"format": jobs.FORMAT, "id": jobs.new_id(), "kind": "connect", "agent": "my-agent", "connect": GOOD,
           "requested_by": "local operator", "requested_at": 1.0}
    assert jobs.check(req, {})["agent"] == "my-agent"
    with pytest.raises(jobs.Refused, match="differ"):
        jobs.check({**req, "agent": "other"}, {})
    with pytest.raises(jobs.Refused, match="name"):
        jobs.check({**req, "connect": {**GOOD, "name": "BAD"}, "agent": "BAD"}, {})
    with pytest.raises(jobs.Refused, match="no run settings"):
        jobs.check({**req, "trials": 3}, {})
    with pytest.raises(jobs.Refused, match="only a connect job"):
        jobs.check({**req, "kind": "verify", "agent": "itsm-agent"}, {"itsm-agent": ["S1"]})



def test_a_github_clone_is_pinned_and_kept_as_a_bundle_the_app_can_read(tmp_path, monkeypatch):
    """C2: fetch() clones read-only, pins one commit, and leaves a bundle of exactly that commit
    in the shared folder (the app reads code only from bundles). A local repository stands in for
    github.com; validate() is what restricts real links to https://github.com/owner/repo."""
    import subprocess
    from evalgo import connect
    origin = tmp_path / "origin"
    origin.mkdir()
    (origin / "app.py").write_text("print('hi')\n")
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(origin), *cmd], check=True, capture_output=True)
    head = subprocess.run(["git", "-C", str(origin), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    monkeypatch.setattr(connect, "SOURCES", tmp_path / "sources")
    monkeypatch.setattr(connect, "BUNDLES", tmp_path / "bundles")
    dest, commit = connect.fetch({**GOOD, "source": {"kind": "github", "url": str(origin)}})
    assert commit == head and (dest / "HEAD").exists()
    bundle = tmp_path / "bundles" / "my-agent.bundle"
    heads = subprocess.run(["git", "bundle", "list-heads", str(bundle)], capture_output=True, text=True).stdout
    assert head in heads


def test_recheck_reads_a_newer_commit_of_the_agents_own_repository(tmp_path, monkeypatch):
    """Found by the new-agent acceptance test (16 Nov): after the team merged the tracing change,
    Re-check verified the commit from connect time again, so it never saw the merge."""
    import subprocess
    from types import SimpleNamespace
    from evalgo.connect import write
    from evalgo.web import connect_api
    home = tmp_path / "home"
    repo = home / "Documents" / "Code" / "desk"
    repo.mkdir(parents=True)
    git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                                    check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q", "-b", "main")
    (repo / "Dockerfile").write_text("FROM scratch\n")
    git("add", "-A")
    git("commit", "-qm", "first")
    first = git("rev-parse", "HEAD")
    spec = validate({**GOOD, "name": "desk", "source": {"kind": "bundle", "file": "desk.bundle", "origin": "/Users/me/Documents/Code/desk"},
                     "chat": {**GOOD["chat"], "session_field": "session_id"}, "user_header": "X-User"})
    monkeypatch.setattr("evalgo.connect.REGISTRY", tmp_path / "registry")
    profile = __import__("json").loads((write(spec, first, None, ["python"]) / "profile.json").read_text())
    monkeypatch.setattr(connect_api, "registry_profiles", lambda: {"desk": SimpleNamespace(extra={"connected": profile})})
    monkeypatch.setattr(connect_api, "HOST", home)
    monkeypatch.setattr(connect_api, "HOST_HOME", "/Users/me")
    monkeypatch.setattr(connect_api, "BUNDLES", tmp_path / "bundles")
    (tmp_path / "bundles").mkdir()

    assert connect_api.recheck_request("desk") is None          # nothing new: a plain verify is enough
    (repo / "evalgo.yaml").write_text("agent_id: desk\n")
    git("add", "-A")
    git("commit", "-qm", "merge the tracing change")
    req = connect_api.recheck_request("desk")
    assert req["kind"] == "connect" and req["agent"] == "desk"
    assert req["connect"] == spec                               # the same settings the agent was connected with
    assert jobs.check(req, {})["kind"] == "connect"
    bundled = subprocess.run(["git", "bundle", "list-heads", str(tmp_path / "bundles" / "desk.bundle")],
                             capture_output=True, text=True).stdout
    assert git("rev-parse", "HEAD") in bundled and first not in bundled
    assert connect_api.recheck_request("lab-agent") is None      # a lab agent: nothing to re-read
