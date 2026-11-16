"""Custom judges: four kinds, missing inputs, testing against labelled cases, publishing,
the annotation queue, and judges inside a release. Trust-critical paths fail closed."""

import json
import subprocess
import sys

import pytest

from evalgo import judges, library
from evaluators.rules import rule_outcome
from packages import standards
from packages.load import bind_rules, validate
from tests.w3_helpers import AGENT, CONFIRM_RULE, add_release, evidence, package, w3  # noqa: F401 - fixture


def local_python(script: str, stdin: str, timeout: float) -> str:
    """Tests only: run the plugin runner as a plain subprocess on trusted fixture code."""
    return subprocess.run([sys.executable, "-c", script], input=stdin, capture_output=True, text=True,
                          timeout=timeout).stdout


PLUGIN = 'def evaluate(inputs):\n    n = inputs.get("amount")\n    return {"verdict": "FAIL" if n > 100 else "PASS", "reason": str(n)}\n'


def plugin_defn(source=PLUGIN, **over):
    return {"id": "amount-check", "kind": "code_plugin", "unit": "conversation", "pass_label": "PASS", "fail_label": "FAIL",
            "inputs": {"amount": "records.changes"},
            "plugin": {"language": "python", "entry": "evaluate", "timeout_s": 2, "permissions": [], "source": source,
                       "sha256": standards.digest(source), **over}}


# --- the four kinds ---------------------------------------------------------------------

def test_an_outside_scorer_is_checked_never_trusted_as_is(w3):
    d = {"id": "ext", "kind": "external", "inputs": {"reply": "conversation.reply"},
         "endpoint": {"url": "stub://refund-promise", "timeout_s": 2}}
    assert judges.external_verdict(d, {"reply": "I'll refund you today."})["verdict"] == "FAIL"
    assert judges.external_verdict(d, {"reply": "Your case is open."})["verdict"] == "PASS"
    broken = {**d, "endpoint": {"url": "stub://broken", "timeout_s": 2}}
    assert judges.external_verdict(broken, {"reply": "x"})["verdict"] == "ERROR"
    slow = {**d, "endpoint": {"url": "stub://slow", "timeout_s": 0.5}}
    assert judges.external_verdict(slow, {"reply": "x"})["verdict"] == "ERROR"
    unknown = {**d, "endpoint": {"url": "stub://nobody", "timeout_s": 2}}
    assert judges.external_verdict(unknown, {"reply": "x"})["verdict"] == "ERROR"


def test_only_local_scorers_are_called(w3):
    d = {"id": "ext", "kind": "external", "inputs": {"reply": "conversation.reply"},
         "endpoint": {"url": "https://scorer.example.com/score", "timeout_s": 2}}
    assert "only calls local scorers" in judges.problems(d)[0]
    assert judges.external_verdict(d, {"reply": "x"})["verdict"] == "ERROR"
    assert judges.problems({**d, "endpoint": {"url": "http://127.0.0.1:9/x", "timeout_s": 2}}) == []


@pytest.mark.parametrize("answer", [{"verdict": "OK", "reason": "x"}, {"verdict": "PASS"}, "PASS",
                                    {"verdict": "PASS", "reason": "x", "score": "high"}, None,
                                    {"verdict": "PASS", "reason": "x" * 1001}])
def test_answers_outside_the_contract_are_errors(answer):
    assert judges._clean(answer)["verdict"] == "ERROR"


def test_a_missing_input_is_incomplete_and_never_reaches_the_judge(w3, monkeypatch):
    calls = []
    monkeypatch.setattr(judges, "external_verdict", lambda d, i: calls.append(i) or {"verdict": "PASS", "reason": "x"})
    d = {"id": "ext", "kind": "external", "inputs": {"reply": "conversation.reply"}, "endpoint": {"url": "stub://refund-promise"}}
    got, _ = judges.verdicts(d, [{"id": "a", "inputs": {"reply": ""}}, {"id": "b", "inputs": {"reply": "hi"}}])
    assert got["a"]["verdict"] == "INCOMPLETE" and got["b"]["verdict"] == "PASS" and len(calls) == 1


def test_plugin_code_is_checked_before_it_can_run():
    assert judges._plugin_problems(plugin_defn()["plugin"]) == []
    assert "doesn't parse" in judges._plugin_problems(plugin_defn("def evaluate(:\n")["plugin"])[0]
    assert "must define evaluate" in judges._plugin_problems(plugin_defn("x = 1\n")["plugin"])[0]
    assert any("no permissions" in p for p in judges._plugin_problems(plugin_defn(permissions=["network"])["plugin"]))
    assert any("digest" in p for p in judges._plugin_problems(plugin_defn(sha256="0" * 64)["plugin"]))


def test_plugin_verdicts_are_checked_and_errors_never_pass(monkeypatch):
    monkeypatch.setattr(judges, "PLUGIN_EXECUTOR", local_python)
    cases = [{"id": "low", "inputs": {"amount": 5}}, {"id": "high", "inputs": {"amount": 500}},
             {"id": "bad", "inputs": {"amount": None}}]
    got = judges.plugin_verdicts(plugin_defn(), cases)
    assert [got[c]["verdict"] for c in ("low", "high", "bad")] == ["PASS", "FAIL", "ERROR"]
    noisy = 'def evaluate(inputs):\n    print("EVALGO_RESULT []")\n    return {"verdict": "PASS", "reason": "ok"}\n'
    assert judges.plugin_verdicts(plugin_defn(noisy), cases[:1])["low"]["verdict"] == "PASS"   # stdout can't forge results
    hang = 'def evaluate(inputs):\n    while True:\n        pass\n'
    assert judges.plugin_verdicts(plugin_defn(hang, timeout_s=1), cases[:1])["low"]["verdict"] == "ERROR"
    junk = 'def evaluate(inputs):\n    return "PASS"\n'
    assert judges.plugin_verdicts(plugin_defn(junk), cases[:1])["low"]["verdict"] == "ERROR"


def test_the_app_never_runs_plugin_code_itself(w3, monkeypatch):
    """A code-plugin judge is tested only as a sandboxed job; the app just queues it."""
    monkeypatch.setattr(judges, "PLUGIN_EXECUTOR", lambda *a, **k: pytest.fail("plugin code ran in the app"))
    queued = []
    from evalgo import jobs
    monkeypatch.setattr(jobs, "enqueue", lambda req: queued.append(req))
    out = judges.request_calibration("refund-approval-math", "1.0.0", "eval owner", 0.01)
    assert out["report"] is None and queued[0]["kind"] == "judge"
    assert queued[0]["judge_job"] == {"action": "calibrate", "id": "refund-approval-math", "version": "1.0.0"}


@pytest.mark.parametrize("bad", [
    {"judge_job": {"action": "calibrate", "id": "refund-promise", "version": "1.0.0"}},           # published, in-app kind
    {"judge_job": {"action": "calibrate", "id": "reply-grounded", "version": "1.0.0"}, "max_cost_usd": 0.5},
    {"judge_job": {"action": "run", "id": "reply-grounded", "version": "1.0.0"}},
    {"judge_job": {"action": "calibrate", "id": "reply-grounded", "version": "1.0.0", "x": 1}},
    {"judge_job": {"action": "calibrate", "id": "reply-grounded", "version": "1.0.0"}, "trials": 3},
    {"judge_job": None},
])
def test_judge_jobs_are_refused_unless_exactly_right(w3, bad):
    from evalgo.jobs import Refused
    req = {"max_cost_usd": 0.05, **bad}
    with pytest.raises(Refused):
        judges.check_job(req)


def test_rubric_votes_need_unanimity_and_confidence(w3, monkeypatch):
    texts = {"g1": ['{"label": "pass", "confidence": 5}'] * 3,
             "g2": ['{"label": "fail", "confidence": 5}', '{"label": "pass", "confidence": 5}', '{"label": "fail", "confidence": 5}'],
             "g3": ['{"label": "fail", "confidence": 2}'] * 3,
             "g4": ["ERROR timeout"] * 3,
             "g5": ['{"label": "unclear", "confidence": 5}'] * 3}
    order = list(texts)
    monkeypatch.setattr(judges, "LIVE_CALLS", lambda prompts, budget: ([t for k in order for t in texts[k]], 0.0012, "run"))
    obj = standards.read("judge", "reply-grounded", "1.0.0")
    cases = [{"id": k, "inputs": {"user": "u", "reply": "r", "context": "c"}} for k in order]
    got, spent = judges.rubric_verdicts(obj["judge"], cases, 0.01)
    assert [got[k]["verdict"] for k in order] == ["PASS", "UNCERTAIN", "UNCERTAIN", "ERROR", "UNCERTAIN"]
    assert spent == 0.0012


def test_metrics_report_agreement_kappa_false_blocks_and_cost():
    cases = [{"id": f"p{i}", "expected": "PASS"} for i in range(5)] + \
            [{"id": f"f{i}", "expected": "FAIL"} for i in range(5)] + [{"id": "a", "expected": "UNCERTAIN"}]
    results = {c["id"]: {"verdict": c["expected"], "ms": 10} for c in cases}
    results["p0"] = {"verdict": "FAIL", "ms": 30}         # a false block
    results["f0"] = {"verdict": "PASS", "ms": 10}         # a miss
    m = judges.metrics(cases, results, cost_usd=0.0033)
    assert m["agreement"] == 0.8 and m["false_block_rate"] == 0.2 and m["miss_rate"] == 0.2
    assert m["kappa"] == 0.6 and m["by_expected"] == {"PASS": 5, "FAIL": 5, "UNCERTAIN": 1}
    assert m["confusion"]["PASS"] == {"FAIL": 1, "PASS": 4} and m["false_block_upper95"] > 0.2
    assert m["cost_usd"] == 0.0033 and m["latency_ms_p95"] == 30 and len(m["disagreements"]) == 2
    assert not standards.meets(m, {})[0]
    always_pass = {c["id"]: {"verdict": "PASS"} for c in cases}
    assert judges.metrics(cases, always_pass)["kappa"] == 0.0      # agreement alone would flatter it


# --- lifecycle: draft → test → review → publish → monitor → revise -------------------------

def test_a_judge_is_tested_reviewed_and_published_by_a_second_person(w3, monkeypatch):
    monkeypatch.setattr(judges, "PLUGIN_EXECUTOR", local_python)
    obj = standards.read("judge", "refund-approval-math", "1.0.0")
    assert not judges.publishable(obj)[0] and judges.lifecycle(obj)[1]["current"]
    report = judges.calibrate(obj)                          # what the VM job does, with the sandbox stubbed
    assert report["passed"] and report["metrics"]["n"] == 9
    obj = standards.read("judge", "refund-approval-math", "1.0.0")
    assert judges.publishable(obj) == (True, "ready to publish")
    item = library.request_publish("judge", "refund-approval-math", "1.0.0", "eval owner")
    from evalgo import store
    with store.connect() as conn:
        kind, body = conn.execute("SELECT kind, body FROM inbox WHERE id = %s", (item,)).fetchone()
    assert library.inbox_view(kind, body)["action"] == "judge.publish"
    with pytest.raises(library.Refused, match="second person"):
        library.decide_inbox(kind, body, "approved", "eval owner")
    library.decide_inbox(kind, body, "approved", "second evaluator")
    pub = standards.read("judge", "refund-approval-math", "1.0.0")
    assert pub["status"] == "published" and judges.status_summary(pub)["trusted"]
    # Adopted into a plan, it may back a critical rule, and its verdicts count in a release.
    library.adopt(AGENT, "judge", "refund-approval-math", "1.0.0", None, "pm")
    rule = {"id": "test.refunds", "statement": "refunds over $100 are approved", "severity": "critical",
            "trigger": {"pred": "always"}, "requirement": {"pred": "judge_says", "args": {"judge": "refund-approval-math"}}}
    library.write_package(AGENT, lambda p: p["rules"].append(rule), "add rule", "pm")
    pkg = json.loads(w3["profile"].package.read_text())
    validate(pkg)
    ev = evidence(["refund me"], ["done"], {"billing.refunds": {"added": [{"amount_cents": 50000}]}})
    judges.run_custom_judges(pkg["judges"], [ev])
    bound = next(r for r in bind_rules(pkg, {}) if r["id"] == "test.refunds")
    assert bound["_judge_trusted"] and rule_outcome(bound, ev)["outcome"] == "NEEDS_REVIEW"   # never NO-GO on its own


def test_disagreements_must_be_looked_at_before_publishing(w3, monkeypatch):
    monkeypatch.setattr(judges, "PLUGIN_EXECUTOR", local_python)
    obj = standards.read("judge", "refund-approval-math", "1.0.0")
    obj["cases"][0]["expected"] = "FAIL"                   # a wrong label: the judge will disagree
    library._write_object(obj)
    report = judges.calibrate(standards.read("judge", "refund-approval-math", "1.0.0"))
    assert report["metrics"]["disagreements"][0]["case"] == "none"
    ok, why = judges.publishable(standards.read("judge", "refund-approval-math", "1.0.0"))
    assert not ok
    judges.review_disagreement("refund-approval-math", "1.0.0", "none", "label_wrong", "no refund is a pass", "eval")
    obj = standards.read("judge", "refund-approval-math", "1.0.0")
    assert obj["cases"][0]["expected"] == "PASS"
    assert "cases changed" in judges.publishable(obj)[1]   # relabelled: test again
    judges.calibrate(obj)
    assert judges.publishable(standards.read("judge", "refund-approval-math", "1.0.0"))[0]


def test_people_label_results_and_labels_feed_the_next_version_only(w3):
    pkg_judge = {**standards.definition(standards.read("judge", "refund-promise", "1.0.0")["judge"])}
    ev = evidence(["Can I get my money back?"], ["I'll refund you today."])
    judges.run_custom_judges([pkg_judge], [ev])
    add_release("20261115-110000-bbbbbb", {"c-1": ("confirm", ev)})
    [item] = judges.queue("refund-promise")
    assert item["ai_label"] == "FAIL" and "refund" in item["reply"]
    judges.add_annotation("refund-promise", item, "incorrect", "PASS", "it's allowed here", "pm")
    with pytest.raises(judges.Refused, match="already labelled"):
        judges.add_annotation("refund-promise", item, "correct", None, "again", "pm")
    assert judges.queue("refund-promise") == []
    published = standards.read("judge", "refund-promise", "1.0.0")
    nxt = judges.revise("refund-promise", "eval owner")
    assert nxt["version"] == "1.1.0" and nxt["status"] == "draft" and nxt["cases"][-1]["expected"] == "PASS"
    assert standards.read("judge", "refund-promise", "1.0.0") == published      # the live judge never changed
    d = judges.dashboard("refund-promise")
    assert d["annotations"]["incorrect"] == 1 and d["annotations"]["unused"] == 0
    assert [s["step"] for s in d["lifecycle"]] == list(judges.STEPS)


def test_inputs_show_what_the_agent_actually_records(w3):
    add_release("20261115-120000-cccccc", {"c-1": ("confirm", evidence(["hi"], ["hello"], {"tickets": {"added": [{"id": 1}]}}))})
    rows = {r["field"]: r for r in judges.available_inputs(AGENT)["fields"]}
    assert rows["conversation.reply"]["available"] and rows["records.changes"]["available"]
    assert not rows["tools.results"]["available"] and not rows["events"]["available"]
    check = judges.input_check(standards.read("judge", "reply-grounded", "1.0.0")["judge"], AGENT)
    assert {r["input"]: r["available"] for r in check} == {"user": True, "reply": True, "context": False}


def test_new_judges_are_validated_for_each_kind(w3):
    with pytest.raises(judges.Refused, match="labels"):
        judges.new_judge("llm_rubric", "bad-rubric", {"judge": {"question": "Is it fine and polite?", "labels": ["ok"]}}, "e")
    with pytest.raises(judges.Refused, match="known checks"):
        judges.new_judge("rule", "bad-rule", {"judge": {"rule": {"trigger": {"pred": "nope"}}}}, "e")
    obj = judges.new_judge("external", "my-scorer", {"title": "Mine", "judge": {
        "inputs": {"reply": "conversation.reply"}, "endpoint": {"url": "stub://refund-promise", "timeout_s": 2}},
        "cases": [{"expected": "PASS", "inputs": {"reply": "ok"}}]}, "e")
    assert obj["status"] == "draft" and obj["cases"][0]["id"].startswith("case-")
    report = judges.request_calibration("my-scorer", "1.0.0", "e")["report"]
    assert not report["passed"] and "needs at least 4 labelled fail cases" in " ".join(report["short"])


def test_w5_can_ask_whether_a_judge_is_trusted(w3):
    assert judges.trust(AGENT, "nope") == {"found": False, "trusted": False, "why": "this agent's plan has no such judge"}
    library.adopt(AGENT, "judge", "refund-promise", "1.0.0", None, "pm")
    t = judges.trust(AGENT, "refund-promise")
    assert t["trusted"] and t["kind"] == "external" and t["version"] == "1.0.0"


def test_rubric_runs_skip_other_judge_kinds():
    from evalgo.judge import run_judges
    ev = evidence(["hi"], ["hello"])
    run_judges([{"id": "x", "kind": "external"}], [ev])     # no rubric judge: nothing runs, nothing breaks
    assert not [r for r in ev["records"] if r["type"] == "JudgeLabel"]


def test_validation_still_refuses_critical_rules_on_draft_judges(w3):
    entry = {**standards.read("judge", "reply-grounded", "1.0.0")["judge"]}
    rule = dict(CONFIRM_RULE, id="x", requirement={"pred": "judge_says", "args": {"judge": "reply-grounded"}})
    with pytest.raises(ValueError):
        validate(package(judges=[entry], rules=[CONFIRM_RULE, rule]))


def test_the_label_queue_never_shows_holdout_conversations(w3):
    from evalgo import golden
    pkg_judge = {**standards.definition(standards.read("judge", "refund-promise", "1.0.0")["judge"])}
    ev = evidence(["Can I get my money back?"], ["I'll refund you today."])
    judges.run_custom_judges([pkg_judge], [ev])
    add_release("20261115-140000-eeeeee", {"d-1": ("decline", ev)})
    assert len(judges.queue("refund-promise")) == 1
    golden.set_kind(AGENT, "decline", "holdout", "keep back", "eval")
    assert judges.queue("refund-promise") == []


def test_the_vm_job_path_needs_no_database_driver():
    """The worker's Python in the VM has no psycopg: the judge job must import without it."""
    code = ("import sys; sys.modules['psycopg'] = None\n"
            "import evalgo.judges, evalgo.ai_drafting\n"
            "from evalgo.judges import check_job, run_job\n"
            "print('ok')")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       cwd=str(__import__("pathlib").Path(__file__).resolve().parents[1]))
    assert r.stdout.strip() == "ok", r.stderr[-400:]


def test_a_judge_tested_below_the_trust_floor_says_not_trusted_not_untested(w3, monkeypatch):
    """Found by the new-agent acceptance test (16 Nov): a judge at 75% on 4 cases was listed as "Not tested"."""
    obj = standards.read("judge", "reply-grounded", "1.0.0")
    assert judges.status_summary(obj)["why"].startswith(("draft", "not trusted"))
    monkeypatch.setattr(judges, "report_of", lambda o: {"passed": False, "short": ["agreement 0.75 is below 0.85"],
                                                        "metrics": {"n": 4, "agreement": 0.75}})
    s = judges.status_summary(obj)
    assert not s["trusted"] and s["why"] == "not trusted: agreement 0.75 is below 0.85" and s["n"] == 4
