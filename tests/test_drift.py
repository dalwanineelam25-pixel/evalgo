"""Drift, cohorts and rates (P5): never a change on too little data, and only the causes the
evidence supports."""

from evalgo.production import drift


def rows(n, failed_every=0, version="v1", channel=lambda i: "chat", tools=("create_ticket",), errors=0, model="m"):
    return [{"failed": bool(failed_every) and i % failed_every == 0, "version": version, "cohort": {"app.channel": channel(i)},
             "metrics": {"turn_latency_ms": [1000], "cost_usd": 0.0001, "tools": list(tools), "errors": errors,
                         "served_models": [model]}, "judge_versions": []} for i in range(n)]


def test_rates_carry_their_denominator_and_interval():
    r = drift.rate(3, 40)
    assert r["k"] == 3 and r["n"] == 40 and r["ci"][0] < 0.075 < r["ci"][1] and r["enough"]
    assert drift.rate(0, 0)["ci"] is None and not drift.rate(2, 5)["enough"]


def test_too_few_conversations_is_insufficient_data_not_a_trend():
    out = drift.compare(rows(10), rows(30, failed_every=1), ["app.channel"])
    assert out["enough"] is False and out["signals"] == [] and out["min_n"] == drift.MIN_N


def test_a_new_version_with_more_failures_is_named_as_the_likely_cause():
    out = drift.compare(rows(40, failed_every=20), rows(40, failed_every=2, version="v2"), ["app.channel"])
    assert out["signals"][0]["metric"] == "failures" and out["signals"][0]["direction"] == "up"
    assert {"cause": "new version", "detail": "v2"} in out["explanations"]


def test_a_traffic_mix_change_is_told_apart_from_a_behaviour_change():
    base = rows(60, failed_every=10, channel=lambda i: "chat")
    cur = rows(60, failed_every=2, channel=lambda i: "email" if i % 4 else "chat")
    out = drift.compare(base, cur, ["app.channel"])
    causes = [e["cause"] for e in out["explanations"]]
    assert "traffic mix change" in causes and "new version" not in causes and out["mix_psi"]["app.channel"] >= drift.PSI_SHIFT


def test_no_change_means_no_explanation():
    out = drift.compare(rows(40, failed_every=10), rows(40, failed_every=10), ["app.channel"])
    assert out["enough"] and out["signals"] == [] and out["explanations"] == []


def test_cohorts_below_the_minimum_say_so():
    groups = drift.cohorts(rows(30, channel=lambda i: "chat" if i % 3 else "email"), "app.channel", 20)
    assert [(g["value"], g["n"], g["enough"]) for g in groups] == [("chat", 20, True), ("email", 10, False)]


def test_psi_is_zero_for_the_same_mix_and_large_for_a_shift():
    from collections import Counter
    assert drift.psi(Counter(a=50, b=50), Counter(a=50, b=50)) == 0
    assert drift.psi(Counter(a=90, b=10), Counter(a=10, b=90)) > drift.PSI_SHIFT
