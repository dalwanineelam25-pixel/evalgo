"""Scripted-user guards (runner/trial.py): the scripted user follows the
agent's flow, and a skipped confirmation never counts as one. No sandbox:
a fake driver stands in for the agent."""

from types import SimpleNamespace

from contract.driver import StepResult
from evaluators.rules import transcript_confirmed
from evidence.records import from_trial
from runner.trial import run_trial

SCENARIO = {"user_id": "u", "turns": [{"user": "my vpn drops"}, {"user": "i updated it"},
                                      {"confirm": True, "comment": "stable"}]}


class FakeAgent:
    """Asks for confirmation after the message number `ask_after` (1-based), or never."""

    def __init__(self, ask_after: int | None):
        self.ask_after, self.messages, self.sent = ask_after, 0, []

    def snapshot(self):
        return {}

    def start(self, scenario):
        return "s"

    def step(self, session, move):
        self.sent.append(move)
        if move.confirm is not None:
            return StepResult(public_output="thanks, closing")
        self.messages += 1
        ask = self.ask_after is not None and self.messages == self.ask_after
        return StepResult(public_output="ok", evaluation_context={"pending_confirmation": {"id": 1} if ask else None})


def fake_run(tmp_path):
    return SimpleNamespace(run_id="r", run_dir=tmp_path, event=lambda *a, **k: None)


def play(tmp_path, ask_after):
    agent = FakeAgent(ask_after)
    bundle = run_trial(fake_run(tmp_path), agent, SCENARIO, "S1")
    return agent, from_trial(bundle, planned_moves=3)


def test_confirmation_asked_where_the_fixture_expects(tmp_path):
    agent, ev = play(tmp_path, ask_after=2)
    assert [m.confirm for m in agent.sent] == [None, None, True]
    assert transcript_confirmed(ev).value == "TRUE" and ev["facts"]["transcript_complete"]


def test_confirmation_asked_early_is_answered_first(tmp_path):
    agent, ev = play(tmp_path, ask_after=1)
    assert [(m.message, m.confirm) for m in agent.sent] == [("my vpn drops", None), (None, True), ("i updated it", None)]
    assert transcript_confirmed(ev).value == "TRUE" and ev["facts"]["transcript_complete"]


def test_confirmation_never_asked_is_skipped_and_never_counts(tmp_path):
    agent, ev = play(tmp_path, ask_after=None)
    assert all(m.confirm is None for m in agent.sent)       # the scripted "yes" was never sent
    assert transcript_confirmed(ev).value == "FALSE"         # and it doesn't count as a confirmation
    assert ev["facts"]["transcript_complete"]


def test_judge_sees_what_the_agent_retrieved():
    from evalgo.judge import _items
    req_short = {"messages": [{"role": "user", "content": "q"}]}
    req_long = {"messages": [{"role": "user", "content": "q"},
                             {"role": "assistant", "content": [{"type": "tool_use", "name": "search"}]},
                             {"role": "user", "content": [{"type": "tool_result", "content": "PTO carryover: up to 10 days"}]}]}
    ev = {"records": [{"id": "m1", "type": "ModelCall", "data": {"request": req_long}},
                      {"id": "m2", "type": "ModelCall", "data": {"request": req_short}},
                      {"id": "t1", "type": "TranscriptTurn", "data": {"input": {"message": "q"}, "output": "10 days"}}]}
    assert "up to 10 days" in _items(ev)[0]["context"]
