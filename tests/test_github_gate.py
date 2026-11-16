"""EvalGo's own GitHub check (decision 008a), against GitHub-shaped responses.

The fake GitHub answers like the REST API documents and records every call, so the
tests can also prove EvalGo's only writes are its check run and an installation token.
"""

import json
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from evalgo import github_gate as gg
from evalgo import store
from tests.conftest import make_release
from tests.test_app import env  # noqa: F401  (the shared database fixture)

APP, OTHER_APP, ACTIONS_APP = 4242, 9999, 15368
REPO, BRANCH = "owner/itsm-agent", "main"
GOOD, OTHER = "8b5cc4b88defc39b5d62d013b26f5725b3f2c861", "618998f54fd557b649f79ac449c3bbc9e55fc0d5"


@pytest.fixture(scope="module")
def app_key() -> str:
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                           serialization.NoEncryption()).decode()


class FakeGitHub:
    """Pull requests map to merge trees; the rule and the branch's commits are settable."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.prs = {}          # number -> {"head": sha, "tree": tree, "state": mergeable_state}
        self.rule = {"context": gg.CHECK, "integration_id": APP, "strict": True}
        self.commits = []      # trees that reached the branch
        self.down = False

    def __call__(self, method, url, headers, body=None):
        path = url.removeprefix(gg.API).split("?")[0]
        self.calls.append((method, path))
        if self.down:
            raise gg.GitHubError("GitHub didn't answer: timed out")
        assert headers["Authorization"].startswith("Bearer ")
        if path == f"/repos/{REPO}/installation":
            return 200, {"id": 7}
        if path == "/app/installations/7/access_tokens":
            return 201, {"token": "ghs_test", "expires_at": "2099-01-01T00:00:00Z"}
        if path == f"/repos/{REPO}/rules/branches/{BRANCH}":
            if not self.rule:
                return 200, []
            return 200, [{"type": "required_status_checks", "ruleset_id": 1, "parameters": {
                "strict_required_status_checks_policy": self.rule["strict"],
                "required_status_checks": [{"context": self.rule["context"], "integration_id": self.rule["integration_id"]}]}}]
        if path == f"/repos/{REPO}/pulls":
            return 200, [{"number": n} for n in self.prs]
        if path.startswith(f"/repos/{REPO}/pulls/"):
            n = int(path.rsplit("/", 1)[1])
            pr = self.prs[n]
            return 200, {"number": n, "head": {"sha": pr["head"]}, "merge_commit_sha": f"m{n}", "mergeable_state": pr["state"]}
        if path.startswith(f"/repos/{REPO}/git/commits/m"):
            return 200, {"tree": {"sha": self.prs[int(path.rsplit("m", 1)[1])]["tree"]}}
        if path == f"/repos/{REPO}/commits":
            return 200, [{"sha": f"c{i:07d}", "commit": {"tree": {"sha": t}}} for i, t in enumerate(self.commits)]
        if path == f"/repos/{REPO}/check-runs" and method == "POST":
            return 201, {"id": len(self.calls), "conclusion": body["conclusion"]}
        return 404, {"message": "Not Found"}


GOLDEN = {"S1": "a" * 64, "S2": "b" * 64}


@pytest.fixture
def gate(env, test_keys, app_key, monkeypatch):  # noqa: F811
    import evalgo.agents
    monkeypatch.setattr(gg, "current_scenarios", lambda agent: GOLDEN)
    monkeypatch.setattr(evalgo.agents, "standards_problem", lambda agent: None)   # the plan covers the org standards
    make_release(env["tmp"] / "releases", test_keys[0], release_id="20261115-000002-tree01", source_tree=GOOD,
                 scenarios=GOLDEN)
    store.ingest_all()
    gh = FakeGitHub()
    client = gg.GitHub(APP, app_key, http=gh)
    with store.connect() as conn:
        conn.execute("INSERT INTO ci_connections VALUES ('itsm-agent', 'github', %s, %s, %s, %s)",
                     (REPO, BRANCH, APP, time.time()))
    return gh, client


def poll(client):
    with store.connect() as conn:
        gg.poll_once(client, conn)
        posts = conn.execute("SELECT pr, conclusion, reason FROM gate_posts ORDER BY id").fetchall()
        st = conn.execute("SELECT status, detail FROM gate_status WHERE agent = 'itsm-agent'").fetchone()
    return posts, st


def test_success_only_for_a_go_on_exactly_this_code(gate):
    gh, client = gate
    gh.prs = {1: {"head": "h1", "tree": GOOD, "state": "clean"}, 2: {"head": "h2", "tree": OTHER, "state": "blocked"}}
    posts, _ = poll(client)
    assert [(p, c) for p, c, _ in posts] == [(1, "success"), (2, "failure")]
    assert "no signed result for this exact code" in posts[1][2]


def test_a_go_decided_with_other_rules_fails(gate, env, test_keys):
    gh, client = gate
    make_release(env["tmp"] / "releases", test_keys[0], release_id="20261115-000003-tree02", source_tree=OTHER,
                 package_sha256="e" * 64)
    store.ingest_all()
    gh.prs = {3: {"head": "h3", "tree": OTHER, "state": "blocked"}}
    posts, _ = poll(client)
    assert posts[-1][1] == "failure"


def test_evalgos_only_writes_are_its_check_and_a_token(gate):
    gh, client = gate
    gh.prs = {1: {"head": "h1", "tree": GOOD, "state": "clean"}}
    poll(client)
    writes = {(m, p) for m, p in gh.calls if m != "GET"}
    assert writes <= {("POST", "/app/installations/7/access_tokens"), ("POST", f"/repos/{REPO}/check-runs")}
    assert all(p.startswith((f"/repos/{REPO}/", "/app/installations/7/")) for _, p in gh.calls)


def test_the_same_result_is_not_posted_again(gate):
    gh, client = gate
    gh.prs = {1: {"head": "h1", "tree": GOOD, "state": "clean"}}
    poll(client)
    poll(client)
    assert sum(1 for m, p in gh.calls if p.endswith("/check-runs")) == 1


def test_enforced_needs_the_pinned_strict_rule_and_a_blocked_proof(gate):
    gh, client = gate
    gh.prs = {2: {"head": "h2", "tree": OTHER, "state": "blocked"}}
    _, (status, detail) = poll(client)
    assert status == "Enforced at merge" and detail["proof"]["pr"] == 2 and detail["deploy"] == "not checked"


@pytest.mark.parametrize("rule, problem", [
    (None, "doesn't require"),
    ({"context": gg.CHECK, "integration_id": ACTIONS_APP, "strict": True}, "any source"),   # a workflow could post it
    ({"context": gg.CHECK, "integration_id": APP, "strict": False}, "up to date"),
])
def test_never_enforced_without_the_right_rule(gate, rule, problem):
    gh, client = gate
    gh.rule = rule
    gh.prs = {2: {"head": "h2", "tree": OTHER, "state": "blocked"}}
    _, (status, detail) = poll(client)
    assert status == "Connected, not enforced" and any(problem in p for p in detail["problems"])
    with store.connect() as conn:   # a blocked PR under a weak rule proves nothing
        assert conn.execute("SELECT count(*) FROM gate_proofs").fetchone()[0] == 0


def test_losing_the_rule_after_enforcement_is_broken(gate):
    gh, client = gate
    gh.prs = {2: {"head": "h2", "tree": OTHER, "state": "blocked"}}
    assert poll(client)[1][0] == "Enforced at merge"
    gh.rule = None
    _, (status, detail) = poll(client)
    assert status == "Broken" and any("doesn't require" in p for p in detail["problems"])


def test_a_commit_that_landed_without_a_go_is_broken(gate):
    gh, client = gate
    gh.prs = {1: {"head": "h1", "tree": GOOD, "state": "clean"}, 2: {"head": "h2", "tree": OTHER, "state": "blocked"}}
    assert poll(client)[1][0] == "Enforced at merge"
    gh.commits = [GOOD]                       # merged with EvalGo's success: fine
    assert poll(client)[1][0] == "Enforced at merge"
    gh.commits = [GOOD, "f" * 40]             # pushed around the gate
    _, (status, detail) = poll(client)
    assert status == "Broken" and any("without EvalGo's GO" in p for p in detail["problems"])


def test_github_errors_are_cant_check_never_enforced(gate):
    gh, client = gate
    gh.prs = {2: {"head": "h2", "tree": OTHER, "state": "blocked"}}
    assert poll(client)[1][0] == "Enforced at merge"
    gh.down = True
    _, (status, detail) = poll(client)
    assert status == "Can't check" and detail["last_known"] == "Enforced at merge"


def test_a_key_for_another_app_is_refused(gate, app_key):
    gh, _ = gate
    _, (status, detail) = poll(gg.GitHub(OTHER_APP, app_key, http=gh))
    assert status == "Can't check" and "App 4242" in detail["plain"]


def test_the_app_key_never_leaves_memory(gate, app_key):
    gh, client = gate
    gh.prs = {1: {"head": "h1", "tree": GOOD, "state": "clean"}}
    poll(client)
    secret = app_key.splitlines()[1]
    assert secret not in repr(client)
    with store.connect() as conn:
        dumped = json.dumps([conn.execute(f"SELECT * FROM {t}").fetchall()
                             for t in ("ci_connections", "gate_posts", "gate_proofs", "gate_status")], default=str)
    assert secret not in dumped and "ghs_test" not in dumped


# --- the app's side: connecting, and what it shows ------------------------------------------

def test_connecting_needs_the_token_and_shows_each_step_from_findings(gate):
    from fastapi.testclient import TestClient

    from evalgo.web.app import app
    from tests.test_app import TOKEN
    gh, client = gate
    c = TestClient(app)
    body = {"repo": "owner/itsm-agent", "branch": "main", "app_id": APP}
    assert c.put("/api/agents/itsm-agent/ci/github", json=body).status_code == 403
    assert c.put("/api/agents/itsm-agent/ci/github", json={**body, "repo": "not a repo"}, headers=TOKEN).status_code == 422
    view = c.put("/api/agents/itsm-agent/ci/github", json=body, headers=TOKEN).json()
    assert view["gate"]["status"] == "Connected, not enforced" and not view["gate"]["enforced"]
    assert [s["status"] for s in view["steps"]] == ["todo"] * 5      # nothing found on GitHub yet
    gh.prs = {2: {"head": "h2", "tree": OTHER, "state": "blocked"}}
    poll(client)
    view = c.get("/api/agents/itsm-agent/ci").json()
    assert [s["status"] for s in view["steps"]] == ["done"] * 5
    assert view["gate"]["enforced"] and view["gate"]["tone"] == "go" and view["proof"]["pr"] == 2
    assert "deploy not checked" in view["gate"]["note"]
    detail = c.get("/api/agents/itsm-agent").json()
    assert detail["row"]["ci"]["enforced"] and detail["journey"]["stages"][5]["status"] == "done"
    assert c.delete("/api/agents/itsm-agent/ci", headers=TOKEN).json()["connection"] is None



def test_a_go_on_another_golden_set_fails(gate, monkeypatch):
    gh, client = gate
    monkeypatch.setattr(gg, "current_scenarios", lambda agent: {**GOLDEN, "S2": "c" * 64})   # a conversation was edited
    gh.prs = {1: {"head": "h1", "tree": GOOD, "state": "clean"}}
    posts, _ = poll(client)
    assert posts[-1][1] == "failure" and "golden set" in posts[-1][2]


def test_an_unreadable_golden_set_passes_nothing(gate, monkeypatch):
    gh, client = gate
    monkeypatch.setattr(gg, "current_scenarios", lambda agent: None)
    gh.prs = {1: {"head": "h1", "tree": GOOD, "state": "clean"}}
    posts, _ = poll(client)
    assert posts[-1][1] == "failure" and "can't read" in posts[-1][2]


def test_a_go_that_doesnt_cover_a_required_standard_is_refused(gate, monkeypatch):
    """Decision 012: a plan missing an applicable required org standard (no approved exception) can't
    be cleared, by the GitHub check, the gate API or the pre-push hook (all through judge)."""
    import evalgo.agents
    reason = "This GO isn't clean: the plan doesn't cover required standard Enterprise baseline v1.1.0."
    monkeypatch.setattr(evalgo.agents, "standards_problem", lambda agent: reason)
    with store.connect() as conn:
        ok, why, rid = gg.judge(conn, "itsm-agent", GOOD, gg.current_rules_digest("itsm-agent"))
    assert (ok, why, rid) == (False, reason, None)


def test_the_real_standards_check_names_what_is_missing_and_fails_closed():
    from evalgo.agents import standards_problem
    why = standards_problem("itsm-agent")
    assert why is None or "doesn't cover required standard" in why or "can't be read" in why
    assert "can't read" in standards_problem("no-such-agent")



def test_a_silent_gate_service_claims_nothing(gate):
    """The gate service crashed once (16 Nov) and the app kept showing "Enforced at merge". Ten minutes
    without a pass means nothing is watching, so the status drops to Can't check."""
    from evalgo.web import views
    gh, client = gate
    gh.prs = {2: {"head": "h2", "tree": OTHER, "state": "blocked"}}
    assert poll(client)[1][0] == "Enforced at merge"
    with store.connect() as conn:
        assert views.ci_gate(conn, "itsm-agent")["enforced"] is True
        conn.execute("UPDATE gate_status SET checked_at = checked_at - %s WHERE agent = 'itsm-agent'",
                     (views.GATE_SILENT_S + 60,))
        ci = views.ci_gate(conn, "itsm-agent")
    assert ci["status"] == "Can't check" and ci["enforced"] is False and "hasn't heard from GitHub" in ci["plain"]
    assert ci["note"] == "last known: Enforced at merge"


def test_an_error_in_one_pass_never_stops_the_gate_service(gate, monkeypatch, tmp_path, app_key):
    """It says it can't check, and the next pass runs again."""
    key = tmp_path / "github-app.pem"
    key.write_text(app_key)
    monkeypatch.setattr(gg, "poll_once", lambda *a: (_ for _ in ()).throw(ImportError("cannot import name 'sandbox'")))
    gg.serve(key_file=key, once=True)                       # no exception escapes
    with store.connect() as conn:
        status, detail = conn.execute("SELECT status, detail FROM gate_status WHERE agent = 'itsm-agent'").fetchone()
    assert status == "Can't check" and "ImportError" in detail["problems"][0]
