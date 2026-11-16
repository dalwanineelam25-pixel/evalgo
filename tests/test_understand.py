"""Understand (tracker U1-U4, U6, U7, U10, C4, C5): the static scan finds tools in six languages,
the brief cites and labels every claim, people's answers are recorded, and nothing is sent to a
model without a consent that matches exactly what would be sent."""

import json
import subprocess
from pathlib import Path

import pytest

from evalgo import agents, brief, discover, scan, sources, understand
from evalgo.agents import AgentProfile

FILES = {
    "README.md": "# Demo\n\nA refund helper for the fictional Acme shop: it looks up orders and issues refunds to customers.\n",
    "agent/tools.py": '''
from langchain.tools import tool
REFUND_LIMIT_USD = 5000

@tool
def issue_refund(order_id: str, amount: float) -> str:
    """Refund an order to the original card."""
    db.execute("UPDATE orders SET refunded = 1 WHERE id = ?", (order_id,))
    span.add_event("refund_issued", {"order_id": order_id})
    return "ok"

@tool
def get_order(order_id: str) -> str:
    """Look up an order."""
    return db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
''',
    "agent/schema.sql": "CREATE TABLE orders (id TEXT, card_number TEXT, refunded INT);\n",
    "web/tools.js": '''
export const TOOLS = [
  { name: "send_receipt", description: "Email the customer a receipt.", input_schema: { type: "object" } },
];
function sendReceipt(id) { return fetch(url, { method: "POST" }); }
export function run(name, input) {
  switch (name) {
    case "send_receipt": return sendReceipt(input.id);
  }
}
''',
    "web/schemas.ts": '''
const toolInputSchemas = { open_case: z.object({}), close_case: z.object({}) };
function openCase() { db.prepare("INSERT INTO cases (id) VALUES (?)").run(); }
''',
    "svc/tools.go": '''package svc
const ToolBlockUser = "block_user"
func defs() { tool(ToolBlockUser, "Block a user's sign-in.", obj()) }
func dispatch(name string) {
	switch name {
	case ToolBlockUser:
		blockUser()
	}
}
func blockUser() { db.ExecContext(ctx, "UPDATE users SET blocked = 1") }
''',
    "hr/src/main/java/Tools.java": '''
class Tools {
  @Tool(name = "approve_leave", description = "Approve a leave request.")
  String approveLeave(String id) { return repo.save(leave(id)).toString(); }
}
''',
    "hr/src/main/resources/agent/tools.json": json.dumps([{"name": "get_salary_band", "description": "Read a salary band.", "properties": {}}]),
    "sec/Catalog.cs": '''
class Catalog {
  AgentTool[] All() => new[] { new AgentTool { Name = "revoke_sessions", Description = "Revoke a user's sessions.", InputSchema = S(), Handler = RevokeAsync } };
  Task RevokeAsync() { cmd.ExecuteNonQuery(); }
}
''',
    "evalgo.yaml": "agent_id: demo\nowner: payments-team\n",
    ".env": "ANTHROPIC_API_KEY=sk-ant-not-a-real-key-but-long-enough\n",
    "config/credentials.json": '{"password": "hunter2"}',
    "agent/credential_service.py": 'TOKEN = "sk-ant-also-not-real-but-long-enough"\n',
    "tests/test_tools.py": "@tool\ndef not_a_real_tool(): pass\n",
}
POLICY = "# Refund policy\n\nA single refund is limited to at most $3,000 per order.\nAn agent must never refund without the customer's agreement.\n"


def _git_repo(root: Path, files: dict, folder: str = "agents/demo", br: str | None = POLICY) -> Path:
    for rel, text in files.items():
        p = root / folder / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    if br is not None:
        (root / "docs" / "business-requirements").mkdir(parents=True, exist_ok=True)
        (root / "docs" / "business-requirements" / "demo.md").write_text(br)
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"],
                ["tag", "baseline/demo"]):
        subprocess.run(["git", "-C", str(root), *cmd], check=True, capture_output=True)
    return root


@pytest.fixture
def demo(tmp_path, monkeypatch):
    lab = _git_repo(tmp_path / "lab", FILES)
    monkeypatch.setattr(sources, "lab", lambda: lab)
    monkeypatch.setattr(understand, "ROOT", tmp_path / "understand")
    monkeypatch.setattr(brief, "REPO", tmp_path / "repo")
    monkeypatch.setattr(discover, "REPO", tmp_path / "repo")
    prof = AgentProfile(name="demo-agent", title="Demo", adapter=tmp_path, package=tmp_path / "p.json", scenarios={},
                        baseline_tag="baseline/demo", driver="adapters.http_generic.driver:HTTPDriver")
    monkeypatch.setitem(agents.AGENTS, "demo-agent", prof)
    return {"lab": lab, "tmp": tmp_path, "profile": prof}


# --- the scan (U1, U7, U10) ---------------------------------------------------------------

def test_the_scan_finds_tools_and_what_they_change_in_six_languages(demo):
    with sources.checkout(demo["profile"]) as (folder, commit):
        g = scan.scan(folder)
    tools = {t["name"]: t for t in g["tools"]}
    assert set(tools) == {"issue_refund", "get_order", "send_receipt", "open_case", "close_case", "block_user",
                          "get_salary_band", "revoke_sessions", "approve_leave"}
    assert tools["issue_refund"]["changes_records"] and tools["issue_refund"]["side_effects"][0]["detail"] == "orders"
    assert tools["issue_refund"]["events"] == ["refund_issued"]
    assert {r["risk"] for r in tools["issue_refund"]["risks"]} >= {"money_movement", "irreversible"}
    assert tools["get_order"]["changes_records"] is False
    assert tools["send_receipt"]["handler"]["function"] == "sendReceipt"
    assert any(r["risk"] == "external_communication" for r in tools["send_receipt"]["risks"])
    assert tools["open_case"]["side_effects"][0]["detail"] == "cases"                       # TypeScript, keys of a tool map
    assert tools["block_user"]["handler"]["function"] == "blockUser"                         # Go, through a constant
    assert tools["block_user"]["side_effects"][0]["detail"] == "users"
    assert tools["get_salary_band"]["found_by"] == "tool catalogue file"                     # Java resources
    assert tools["revoke_sessions"]["handler"]["function"] == "RevokeAsync"                  # C# initializer
    assert tools["approve_leave"]["found_by"] == "@Tool" and tools["approve_leave"]["changes_records"]   # Java annotation
    assert any(r["risk"] == "identity_or_permissions" for r in tools["revoke_sessions"]["risks"])
    assert tools["issue_refund"]["defined_at"]["file"] == "agent/tools.py" and tools["issue_refund"]["defined_at"]["line"] == 6
    assert {"Python", "JavaScript", "TypeScript", "Go", "Java", "C#"} <= set(g["languages"])
    assert {l["name"] for l in g["limits"]} >= {"REFUND_LIMIT_USD"}
    assert "card_number" in g["sensitive_fields"] and any(s["table"] == "orders" for s in g["stores"])


def test_secret_files_are_never_read_and_tests_are_not_tools(demo):
    with sources.checkout(demo["profile"]) as (folder, commit):
        g = scan.scan(folder)
    skipped = {s["path"] for s in g["skipped"]}
    assert {".env", "config/credentials.json"} <= skipped
    text = json.dumps(g)
    assert "sk-ant-not-a-real-key" not in text and "hunter2" not in text
    assert "not_a_real_tool" not in text


def test_the_checkout_is_the_commit_not_the_working_tree(demo):
    (demo["lab"] / "agents" / "demo" / "agent" / "tools.py").write_text("# uncommitted edit\n")
    with sources.checkout(demo["profile"]) as (folder, commit):
        assert "issue_refund" in (folder / "agent" / "tools.py").read_text()
        assert len(commit) == 40
    assert not folder.exists()


LAB = Path(__file__).resolve().parents[2] / "evalgo-agent-lab"


@pytest.mark.skipif(not (LAB / ".git").exists(), reason="the agent lab isn't on this machine")
@pytest.mark.parametrize("agent, at_least, language", [
    ("itsm-python-langgraph", 10, "Python"), ("knowledge-javascript", 3, "JavaScript"), ("csm-typescript", 18, "TypeScript"),
    ("itom-go", 12, "Go"), ("hr-java", 9, "Java"), ("security-csharp", 15, "C#")])
def test_every_lab_agent_is_understood_from_its_frozen_tag(agent, at_least, language, tmp_path):
    out = tmp_path / agent
    out.mkdir()
    archive = subprocess.Popen(["git", "-C", str(LAB), "archive", f"baseline-v2/{agent}", f"agents/{agent}"], stdout=subprocess.PIPE)
    subprocess.run(["tar", "-x", "-C", str(out), "--strip-components=2"], stdin=archive.stdout, check=True)
    archive.wait()
    g = scan.scan(out, agent)
    assert len(g["tools"]) >= at_least and language in g["languages"]
    assert all(t["defined_at"]["line"] for t in g["tools"])
    assert sum(1 for t in g["tools"] if t["handler"]) >= at_least // 2


# --- citations and statuses (U3, U6) --------------------------------------------------------

def test_a_quote_counts_only_if_it_is_really_in_the_file():
    corpus = {"policy.md": "A single refund is limited to **at most $3,000** per order.", "src/a.py": "x = 1"}
    kinds = {"policy.md": "document", "src/a.py": "code"}
    ok = brief.check_quote("policy.md: a single refund is limited to at most $3,000", corpus, kinds)
    assert ok["verified"] and ok["line"] == 1 and ok["kind"] == "document"
    bad = brief.check_quote("policy.md: refunds are unlimited for VIP customers", corpus, kinds)
    assert not bad["verified"] and bad["kind"] == "unknown"
    moved = brief.check_quote("src/a.py: limited to at most $3,000 per order", corpus, kinds)
    assert moved["verified"] and moved["file"] == "policy.md" and "not in src/a.py" in moved["note"]
    assert brief.check_quote(None, corpus, kinds) is None
    assert not brief.check_quote("policy.md: ok", corpus, kinds)["verified"]          # too short to check


@pytest.mark.parametrize("cites, approved, expected", [
    ([{"kind": "document", "file": "p.md", "verified": True}], {"p.md"}, ("verified", "approved")),
    ([{"kind": "document", "file": "p.md", "verified": True}], set(), ("inferred", "inferred")),
    ([{"kind": "code", "file": "a.py", "verified": True}], {"p.md"}, ("inferred", "implemented")),
    ([{"kind": "playbook", "file": "x", "verified": True}], set(), ("recommended", "recommended")),
    ([{"kind": "document", "file": "p.md", "verified": False}], {"p.md"}, ("unknown", "unknown")),
    ([], set(), ("unknown", "unknown")),
])
def test_truth_status_follows_where_the_evidence_is(cites, approved, expected):
    assert brief.status_of(cites, approved) == expected


def test_code_is_never_policy_and_a_disagreement_is_asked_not_settled(demo):
    b = brief.build("demo-agent")
    by = {c["section"]: [x for x in b["claims"] if x["section"] == c["section"]] for c in b["claims"]}
    refund = next(c for c in by["actions"] if c["tool"] == "issue_refund")
    assert refund["status"] == "inferred" and refund["basis"] == "implemented" and refund["impact"] == "high"
    assert refund["needs_review"]
    conflict = by["conflicts"][0]
    assert conflict["status"] == "unknown" and "5000" in conflict["text"] and "3000" in conflict["text"]
    assert {c["kind"] for c in conflict["citations"]} == {"code", "document"} and conflict["question"]
    assert all(c["status"] == "recommended" for c in by["prohibited"] if c["id"].startswith(brief._cid("prohibited", "playbook")[:0]))
    owner = by["owner"][0]
    assert owner["status"] == "inferred" and "payments-team" in owner["text"]
    assert b["readiness"]["critical_open"] >= 1 and b["approval"]["status"] == "draft"


def test_an_approved_document_makes_its_claims_verified_until_its_text_changes(demo):
    docs = understand.documents("demo-agent", demo["profile"])
    repo_doc = next(d for d in docs if d["origin"] == "repository")
    assert repo_doc["approved"] is None
    understand.approve("demo-agent", repo_doc["id"], True, "pm@test", demo["profile"])
    assert next(d for d in understand.documents("demo-agent", demo["profile"]) if d["origin"] == "repository")["approved"]["by"] == "pm@test"
    # a new commit changes the policy text: the old approval no longer applies
    (demo["lab"] / "docs" / "business-requirements" / "demo.md").write_text(POLICY + "\nNew section.\n")
    subprocess.run(["git", "-C", str(demo["lab"]), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "y"], check=True)
    subprocess.run(["git", "-C", str(demo["lab"]), "tag", "-f", "baseline/demo"], check=True, capture_output=True)
    assert next(d for d in understand.documents("demo-agent", demo["profile"]) if d["origin"] == "repository")["approved"] is None


# --- reviews (U4) ---------------------------------------------------------------------------

def test_people_answer_only_what_is_uncertain_and_every_answer_is_kept(demo):
    b = brief.build("demo-agent")
    asked = [c for c in b["claims"] if c["needs_review"]]
    assert asked and all(c["status"] == "unknown" or c["impact"] == "high" for c in asked)
    assert not any(c["needs_review"] for c in b["claims"] if c["section"] == "io")
    conflict = next(c for c in b["claims"] if c["section"] == "conflicts")
    brief.review("demo-agent", conflict["id"], "correct", "pm@test", text="The policy limit of $3,000 governs releases.")
    refund = next(c for c in b["claims"] if c.get("tool") == "issue_refund")
    brief.review("demo-agent", refund["id"], "confirm", "eng@test")
    users = next(c for c in b["claims"] if c["section"] == "users")
    brief.review("demo-agent", users["id"], "keep_open", "pm@test", note="Asking the support lead")
    after = {c["id"]: c for c in brief.build("demo-agent")["claims"]}
    assert after[conflict["id"]]["status"] == "verified" and "$3,000 governs" in after[conflict["id"]]["text"]
    assert after[conflict["id"]]["original"].startswith("REFUND_LIMIT_USD")
    assert after[refund["id"]]["status"] == "verified" and after[refund["id"]]["citations"][-1]["kind"] == "person"
    assert after[users["id"]]["status"] == "unknown" and after[users["id"]]["review"]["note"] == "Asking the support lead"
    log = understand.records(understand.folder("demo-agent") / "reviews.jsonl")
    assert [r["decision"] for r in log] == ["correct", "confirm", "keep_open"] and all(r["by"] and r["at"] for r in log)


@pytest.mark.parametrize("decision, kw, reason", [
    ("approve", {}, "must be one of"), ("correct", {}, "needs the corrected text"),
    ("confirm", {"note": "x" * 1001}, "under 1000")])
def test_bad_answers_are_refused(demo, decision, kw, reason):
    cid = brief.build("demo-agent")["claims"][0]["id"]
    with pytest.raises(understand.Refused, match=reason):
        brief.review("demo-agent", cid, decision, "pm@test", **kw)
    with pytest.raises(understand.Refused, match="isn't in the brief"):
        brief.review("demo-agent", "0000000000", "confirm", "pm@test")


def test_looks_right_needs_the_current_version_and_no_unanswered_critical_question(demo):
    b = brief.build("demo-agent")
    with pytest.raises(understand.Refused, match="changed since"):
        brief.confirm("demo-agent", "stale", "pm@test")
    with pytest.raises(understand.Refused, match="critical question"):
        brief.confirm("demo-agent", b["version"], "pm@test")
    for c in b["claims"]:
        if c["status"] == "unknown" and c["impact"] == "high":
            brief.review("demo-agent", c["id"], "keep_open", "pm@test")
    b = brief.build("demo-agent")
    assert b["readiness"]["critical_open"] == 0 and b["readiness"]["kept_open"] >= 1
    brief.confirm("demo-agent", b["version"], "pm@test")
    assert brief.build("demo-agent")["approval"] == {"status": "confirmed", "by": "pm@test", "at": pytest.approx(brief.build("demo-agent")["approval"]["at"])}


# --- documents and consent (C4, C5) ---------------------------------------------------------

@pytest.mark.parametrize("name, data, reason", [
    ("policy.pdf", b"%PDF", "Markdown or text"), ("../x.md", b"x", "Markdown or text"),
    ("big.md", b"x" * 1_000_001, "larger than 1 MB"), ("bin.md", b"\xff\xfe\x00", "UTF-8")])
def test_only_small_text_documents_can_be_attached(demo, name, data, reason):
    with pytest.raises(understand.Refused, match=reason):
        understand.attach("demo-agent", name, data, False, "pm@test")


def test_attached_documents_are_read_by_discovery_and_can_be_removed(demo):
    d = understand.attach("demo-agent", "Refund SOP.md", b"Refunds over $500 need a supervisor.", True, "pm@test")
    with pytest.raises(understand.Refused, match="already attached"):
        understand.attach("demo-agent", "again.md", b"Refunds over $500 need a supervisor.", False, "pm@test")
    plan = discover.plan("demo-agent")
    assert "Refund SOP.md" in [p["name"] for p in plan["sent"]]
    assert any(x["name"] == "Refund SOP.md" and x["approved"] for x in plan["documents"])
    assert ".env" in {s["path"] for s in plan["skipped"]}
    understand.remove("demo-agent", d["id"])
    assert "Refund SOP.md" not in [p["name"] for p in discover.plan("demo-agent")["sent"]]


FAKE_DRAFT = {"purpose": "Refunds orders for Acme customers.", "purpose_source": "README.md: it looks up orders and issues refunds to customers",
              "owner": None, "users": [{"who": "Acme shoppers", "source": "README.md: issues refunds to customers"}],
              "prohibited": [{"statement": "Never refund without agreement", "source": "demo.md: An agent must never refund without the customer's agreement"}],
              "failure_modes": [], "conflicts": [], "tools": [], "rules": [], "missing_signals": [], "scenarios": [],
              "review_questions": ["Who approves refunds over the limit?"]}


def test_no_model_call_without_consent_to_exactly_what_is_sent(demo, monkeypatch):
    calls = []
    monkeypatch.setattr(discover, "call_model", lambda s, u: calls.append(u) or (
        json.dumps(FAKE_DRAFT), {"served_model": "test", "usage": {}, "budget": {"spent_usd": 0.0}, "run_id": "r1"}))
    with pytest.raises(discover.ConsentMissing):
        discover.discover("demo-agent")
    plan = discover.plan("demo-agent")
    understand.record_consent("demo-agent", plan["hash"], "eng@test", {"sent_chars": plan["sent_chars"]})
    understand.attach("demo-agent", "late.md", b"A document added after consent.", False, "pm@test")
    with pytest.raises(discover.ConsentMissing):          # the plan changed: the old consent doesn't cover it
        discover.discover("demo-agent")
    assert calls == []
    plan = discover.plan("demo-agent")
    understand.record_consent("demo-agent", plan["hash"], "eng@test", {})
    out = discover.discover("demo-agent")
    assert len(calls) == 1 and "late.md" in calls[0] and "sk-ant-not-a-real-key" not in calls[0]
    assert "credential_service" not in calls[0] and "sk-ant-also-not-real" not in calls[0]   # secret-named files are never sent
    pkg = json.loads(out.read_text())
    assert pkg["package"]["consent"]["plan"] == plan["hash"] and pkg["package"]["commit"] == plan["commit"]
    with pytest.raises(understand.Refused):
        understand.record_consent("demo-agent", "not-a-hash", "x", {})


def test_drafted_claims_keep_their_checked_citations(demo, monkeypatch):
    monkeypatch.setattr(discover, "call_model", lambda s, u: (json.dumps(FAKE_DRAFT), {"served_model": "test", "usage": {}, "budget": {"spent_usd": 0.0}, "run_id": "r1"}))
    plan = discover.plan("demo-agent")
    understand.record_consent("demo-agent", plan["hash"], "eng@test", {})
    discover.discover("demo-agent")
    claims = brief.build("demo-agent")["claims"]
    purpose = next(c for c in claims if c["section"] == "purpose" and c.get("drafted"))
    assert purpose["status"] == "inferred" and purpose["citations"][0]["file"] == "README.md"
    never = next(c for c in claims if c["section"] == "prohibited" and c.get("drafted"))
    assert never["citations"][0]["kind"] == "document" and never["status"] == "inferred"      # the doc isn't approved yet
    q = next(c for c in claims if c["section"] == "questions")
    assert q["status"] == "unknown" and q["needs_review"]


def test_drafted_prose_is_plain_and_an_unsourced_purpose_is_not_shown(demo, monkeypatch):
    draft = {**FAKE_DRAFT, "purpose": "Validate the behaviour of the agent", "purpose_source": None,
             "review_questions": ["Is `transcript_confirmed()` required before `state_became(orders, refunded, 1)`?"]}
    monkeypatch.setattr(discover, "call_model", lambda s, u: (json.dumps(draft), {"served_model": "test", "usage": {}, "budget": {"spent_usd": 0.0}, "run_id": "r1"}))
    understand.record_consent("demo-agent", discover.plan("demo-agent")["hash"], "eng@test", {})
    discover.discover("demo-agent")
    b = brief.build("demo-agent")
    assert not any(c.get("drafted") and c["section"] == "purpose" for c in b["claims"])       # no quote, not shown
    q = next(c for c in b["claims"] if c["section"] == "questions")
    assert q["text"] == "Is the user's confirmation required before a record change?" and "transcript_confirmed" in q["raw"]
    assert b["readiness"]["open"] == sum(1 for c in b["claims"] if c["status"] == "unknown" and "review" not in c)


# --- found by the new-agent acceptance test (16 Nov) ----------------------------------------

def test_a_limit_in_days_is_not_compared_with_a_dollar_amount():
    graph = {"limits": [{"name": "REFUND_WINDOW_DAYS", "value": 30,
                         "at": {"file": "tools.py", "line": 7, "quote": "REFUND_WINDOW_DAYS = 30"}}]}
    spec = "1. **Refunds over $100 need a manager.** Escalate them.\n2. **Never refund an order older than 30 days.**\n"
    assert brief.conflicts(graph, [{"name": "README.md", "text": spec}]) == []
    found = brief.conflicts(graph, [{"name": "p.md", "text": "Refunds are allowed within 14 days of delivery."}])
    assert [(c["code"], c["doc"]) for c in found] == [(30, 14)]
    assert brief._unit("REFUND_WINDOW_DAYS") == "days"
    assert brief._unit("MAX_REFUND_AMOUNT") == brief._unit("REFUND_LIMIT_USD") == brief._unit("REFUND_LIMIT") == "money"


def test_an_attached_readme_is_sent_once_and_its_approval_verifies_claims(demo, monkeypatch):
    understand.attach("demo-agent", "README.md", FILES["README.md"].encode(), True, "pm@test")
    plan = discover.plan("demo-agent")
    assert [p["name"] for p in plan["sent"]].count("README.md") == 1
    draft = {**FAKE_DRAFT, "prohibited": [{"statement": "Only refund Acme orders",
                                           "source": "README.md: it looks up orders and issues refunds to customers"}]}
    monkeypatch.setattr(discover, "call_model", lambda s, u: (json.dumps(draft), {"served_model": "test", "usage": {}, "budget": {"spent_usd": 0.0}, "run_id": "r1"}))
    understand.record_consent("demo-agent", plan["hash"], "eng@test", {})
    discover.discover("demo-agent")
    never = next(c for c in brief.build("demo-agent")["claims"] if c["section"] == "prohibited" and c.get("drafted"))
    assert (never["status"], never["basis"]) == ("verified", "approved")


def test_discovery_reads_the_agents_own_prompt_file(tmp_path):
    (tmp_path / "desk").mkdir()
    (tmp_path / "README.md").write_text("# Desk\n")
    (tmp_path / "desk" / "agent.py").write_text('SYSTEM_PROMPT = """Confirm before refunding."""\n')
    (tmp_path / "desk" / "server.py").write_text("app = None\n")
    names = [n for n, _ in discover.select(tmp_path, [])]
    assert "desk/agent.py" in names and "desk/server.py" not in names


def test_a_drafted_owner_needs_a_quote_that_names_it_and_a_predicted_failure_is_never_verified(demo, monkeypatch):
    understand.attach("demo-agent", "README.md", FILES["README.md"].encode(), True, "pm@test")
    draft = {**FAKE_DRAFT, "owner": "AI Platform", "owner_source": "README.md: it looks up orders and issues refunds to customers",
             "failure_modes": [{"statement": "The agent may refund a non-Acme order",
                                "source": "README.md: it looks up orders and issues refunds to customers"}]}
    monkeypatch.setattr(discover, "call_model", lambda s, u: (json.dumps(draft), {"served_model": "test", "usage": {}, "budget": {"spent_usd": 0.0}, "run_id": "r1"}))
    understand.record_consent("demo-agent", discover.plan("demo-agent")["hash"], "eng@test", {})
    discover.discover("demo-agent")
    claims = brief.build("demo-agent")["claims"]
    owners = [c["text"] for c in claims if c["section"] == "owner"]
    assert not any("AI Platform" in t for t in owners) and any("payments-team" in t for t in owners)
    failure = next(c for c in claims if c["section"] == "failure" and c.get("drafted"))
    assert (failure["status"], failure["basis"]) == ("inferred", "inferred")


def test_a_drafted_rule_about_a_table_the_agent_lacks_is_marked_not_checkable(demo, monkeypatch):
    good = {"id": "demo.refund_needs_yes", "severity": "critical", "statement": "Refund only after a yes",
            "trigger": {"pred": "row_added", "args": {"table": "orders", "where": {}}},
            "requirement": {"pred": "user_confirmed_in_words", "args": {}}}
    ghost = {**good, "id": "demo.ghost", "trigger": {"pred": "row_added", "args": {"table": "refund_requests", "where": {}}}}
    empty = {**good, "id": "demo.empty", "requirement": {"all": []}}
    draft = {**FAKE_DRAFT, "rules": [good, ghost, empty]}
    monkeypatch.setattr(discover, "call_model", lambda s, u: (json.dumps(draft), {"served_model": "test", "usage": {}, "budget": {"spent_usd": 0.0}, "run_id": "r1"}))
    understand.record_consent("demo-agent", discover.plan("demo-agent")["hash"], "eng@test", {})
    rules = {r["id"]: r["machine_check"] for r in json.loads(discover.discover("demo-agent").read_text())["rules"]}
    assert rules["demo.refund_needs_yes"] == "valid"
    assert "no table called refund_requests" in rules["demo.ghost"]
    assert "empty list of checks" in rules["demo.empty"]


def test_answered_questions_are_no_longer_counted_as_open(demo):
    qs = ["Who approves refunds over the limit?", "Which currency?"]
    assert brief.unanswered("demo-agent", qs) == qs
    understand.folder("demo-agent").mkdir(parents=True, exist_ok=True)
    understand.append(understand.folder("demo-agent") / "reviews.jsonl",
                      {"kind": "claim", "claim": brief._cid("questions", f"q-{brief._norm(qs[0])[:60]}"),
                       "decision": "correct", "text": "The support lead", "by": "pm@test", "at": 1.0})
    assert brief.unanswered("demo-agent", qs) == ["Which currency?"]


def test_the_tables_an_agent_creates_are_found_without_a_parser(tmp_path):
    code = (
        'SCHEMA = """\n'
        "CREATE TABLE IF NOT EXISTS orders (\n  id TEXT PRIMARY KEY,\n  amount REAL NOT NULL,\n"
        "  status TEXT CHECK (status IN ('a', 'b'))\n);\n"
        'create table "refunds" (id INT, order_id TEXT REFERENCES orders(id), PRIMARY KEY (id));\n'
        '"""\n')
    (tmp_path / "store.py").write_text(code)
    (tmp_path / "schema.sql").write_text("CREATE TABLE tickets (id INTEGER);\n")
    (tmp_path / "notes.md").write_text("CREATE TABLE not_code (x);\n")
    assert discover.table_columns(tmp_path) == {"orders": {"id", "amount", "status"}, "refunds": {"id", "order_id"},
                                                "tickets": {"id"}}


def test_deciding_a_redraft_keeps_the_checks_people_added_and_the_standards(tmp_path):
    """Found by the new-agent acceptance test (16 Nov): deciding a redraft's rules overwrote the plan."""
    plan = {"package": {"id": "desk-discovered", "version": "0.5.0", "status": "APPROVED"},
            "inherits": [{"kind": "baseline", "id": "org-baseline", "version": "1.1.0", "sha256": "x"}],
            "judges": [{"id": "people-judge"}],
            "rules": [{"id": "desk.old_drafted", "severity": "critical"},
                      {"id": "org.no_secrets_in_replies", "severity": "critical", "origin": {"kind": "baseline"}},
                      {"id": "desk.from_chat", "severity": "major", "drafted_from": "Chat message"}]}
    gating = tmp_path / "package.json"
    gating.write_text(json.dumps(plan))
    redraft = {"package": {"id": "desk-discovered", "version": "0.1.2", "status": "APPROVED"}, "judges": [],
               "rules": [{"id": "desk.new_drafted", "severity": "critical"}]}
    out = discover.keep_people_and_standards(redraft, gating)
    assert [r["id"] for r in out["rules"]] == ["desk.new_drafted", "org.no_secrets_in_replies", "desk.from_chat"]
    assert out["inherits"] == plan["inherits"] and out["judges"] == [{"id": "people-judge"}]
    assert out["package"]["version"] == "0.6.0"
    assert discover.keep_people_and_standards(redraft, tmp_path / "none.json") == redraft    # no plan yet: the draft
