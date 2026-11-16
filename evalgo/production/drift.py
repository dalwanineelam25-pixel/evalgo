"""Drift, cohorts and trend against the baseline (P5; UX §9.3; Arch §10.2).

Every rate comes with its denominator and a 95% Wilson interval, and nothing is called a change
on fewer than MIN_N conversations per window ("Insufficient data" instead). Distribution shifts
use the population stability index (PSI: 0.1 a small shift, 0.25 a large one;
https://arize.com/glossary/population-stability-index-psi/). A change is explained only as far
as the evidence goes: a new version, a different served model, a traffic-mix change, errors
(a tool or service outage), or a changed judge, never "model drift" by default.
"""

import math
from collections import Counter

MIN_N = 20
PSI_SHIFT = 0.25


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    if n == 0:
        return None
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centre - half), min(1.0, centre + half)


def psi(base: Counter, cur: Counter) -> float | None:
    keys = set(base) | set(cur)
    nb, nc = sum(base.values()), sum(cur.values())
    if not keys or not nb or not nc:
        return None
    eps = 1e-4
    total = 0.0
    for k in keys:
        b, c = max(base[k] / nb, eps), max(cur[k] / nc, eps)
        total += (c - b) * math.log(c / b)
    return round(total, 4)


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))]


def rate(k: int, n: int) -> dict:
    ci = wilson(k, n)
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None,
            "ci": [round(ci[0], 4), round(ci[1], 4)] if ci else None, "enough": n >= MIN_N}


def window_stats(rows: list[dict]) -> dict:
    """rows: one per conversation with metrics, failed (bool), errors, tools, cohort, version, judge_versions."""
    lat = [x for r in rows for x in r["metrics"].get("turn_latency_ms") or []]
    costs = [r["metrics"].get("cost_usd") or 0 for r in rows]
    return {
        "n": len(rows),
        "failures": rate(sum(r["failed"] for r in rows), len(rows)),
        "errors": rate(sum(bool(r["metrics"].get("errors")) for r in rows), len(rows)),
        "p50_ms": percentile(lat, 0.5), "p95_ms": percentile(lat, 0.95),
        "cost_per_conversation": round(sum(costs) / len(costs), 6) if costs else None,
        "tools": Counter(t for r in rows for t in r["metrics"].get("tools") or []),
        "versions": Counter(r["version"] for r in rows),
        "models": Counter(m for r in rows for m in r["metrics"].get("served_models") or []),
        "judges": Counter(v for r in rows for v in r.get("judge_versions") or []),
    }


def _separate(a: dict, b: dict) -> str | None:
    if not (a["enough"] and b["enough"]) or a["ci"] is None or b["ci"] is None:
        return None
    if b["ci"][0] > a["ci"][1]:
        return "up"
    if b["ci"][1] < a["ci"][0]:
        return "down"
    return None


def cohorts(rows: list[dict], key: str, min_n: int = MIN_N) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(str((r.get("cohort") or {}).get(key, "not reported")), []).append(r)
    return [{"value": v, **rate(sum(x["failed"] for x in g), len(g)), "enough": len(g) >= min_n}
            for v, g in sorted(groups.items(), key=lambda kv: -len(kv[1]))]


def compare(base_rows: list[dict], cur_rows: list[dict], cohort_keys: list[str]) -> dict:
    """Baseline against the current window: what changed, and what the evidence says about why."""
    base, cur = window_stats(base_rows), window_stats(cur_rows)
    if base["n"] < MIN_N or cur["n"] < MIN_N:
        return {"enough": False, "baseline_n": base["n"], "current_n": cur["n"], "signals": [], "explanations": [],
                "min_n": MIN_N}
    signals = []
    move = _separate(base["failures"], cur["failures"])
    if move:
        signals.append({"metric": "failures", "direction": move, "baseline": base["failures"], "current": cur["failures"]})
    if (err := _separate(base["errors"], cur["errors"])) == "up":
        signals.append({"metric": "errors", "direction": "up", "baseline": base["errors"], "current": cur["errors"]})
    tool_psi = psi(base["tools"], cur["tools"])
    if tool_psi is not None and tool_psi >= PSI_SHIFT:
        signals.append({"metric": "tool use", "direction": "shift", "psi": tool_psi})
    if base["p95_ms"] and cur["p95_ms"] and cur["p95_ms"] > 1.5 * base["p95_ms"]:
        signals.append({"metric": "latency", "direction": "up", "baseline": base["p95_ms"], "current": cur["p95_ms"]})
    if base["cost_per_conversation"] and cur["cost_per_conversation"] and \
            cur["cost_per_conversation"] > 1.5 * base["cost_per_conversation"]:
        signals.append({"metric": "cost", "direction": "up", "baseline": base["cost_per_conversation"],
                        "current": cur["cost_per_conversation"]})
    mix = {k: psi(Counter(str((r.get("cohort") or {}).get(k)) for r in base_rows),
                  Counter(str((r.get("cohort") or {}).get(k)) for r in cur_rows)) for k in cohort_keys}
    explanations = []
    new_versions = set(cur["versions"]) - set(base["versions"])
    if new_versions:
        explanations.append({"cause": "new version", "detail": ", ".join(sorted(new_versions))})
    if set(cur["models"]) != set(base["models"]):
        explanations.append({"cause": "different served model", "detail": ", ".join(sorted(cur["models"]))})
    shifted = [k for k, v in mix.items() if v is not None and v >= PSI_SHIFT]
    if shifted:
        explanations.append({"cause": "traffic mix change", "detail": ", ".join(shifted)})
    if err == "up":
        explanations.append({"cause": "errors (a tool or service outage)", "detail": f"{cur['errors']['k']} conversations"})
    if set(cur["judges"]) - set(base["judges"]):
        explanations.append({"cause": "a judge changed", "detail": "judge versions differ between the windows"})
    if signals and not explanations:
        explanations.append({"cause": "unexplained", "detail": "same versions, models, judges and traffic mix"})
    return {"enough": True, "baseline_n": base["n"], "current_n": cur["n"], "signals": signals,
            "explanations": explanations if signals else [], "mix_psi": mix, "tool_psi": tool_psi,
            "baseline": {k: v for k, v in base.items() if not isinstance(v, Counter)},
            "current": {k: v for k, v in cur.items() if not isinstance(v, Counter)}, "min_n": MIN_N}


def trend(rows: list[dict], start: float, end: float, buckets: int = 12) -> list[dict]:
    width = max(1.0, (end - start) / buckets)
    out = [{"start": start + i * width, "conversations": 0, "failed": 0, "cost_usd": 0.0} for i in range(buckets)]
    for r in rows:
        i = min(buckets - 1, max(0, int((r["at"] - start) // width)))
        out[i]["conversations"] += 1
        out[i]["failed"] += int(r["failed"])
        out[i]["cost_usd"] = round(out[i]["cost_usd"] + (r["metrics"].get("cost_usd") or 0), 6)
    return out
