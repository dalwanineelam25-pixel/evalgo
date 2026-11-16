"""Exceptions and review decisions on a finished release (Arch §9.2 step 6, §9.6; UX §8.4).

A person can decide a NEEDS_REVIEW outcome (review) or grant a narrow, time-limited exception
for an eligible rule (waiver). The original signed result is never changed. Instead the harness
re-decides from the original's *signed* outcomes plus those decisions, and signs a new result
that names the original (`amends`) and lists every decision. That result is a release like any
other: the gate judges it with the same checks (code, rules, golden set, expiry, real model).

check() is the eligibility test, fail closed. The app calls it to refuse early; the worker calls
it again on the request it receives, and only the worker's call counts.

What a person can't do here: waive an integrity problem (an egress attempt, a stopped trial), a
rule the approved rules don't mark `"waivable": true`, a practice run, an expired result, or a
result whose rules have changed since it ran. The approver must differ from the requester. The
names come from the app (one local operator until login exists, so no waiver can be approved yet).
"""

import hashlib
import json
import shutil
import time
import uuid
from pathlib import Path

from evalgo import attest
from evalgo.agents import REPO
from gate.decide import WAIVABLE, aggregate, apply_decisions
from packages.load import digest as content_digest

PUBKEY = REPO / "keys" / "evalgo.pub"


def trust_root() -> Path:
    """What the harness verifies with: the key ring next to the public key (rotation,
    revocation, G8) when there is one."""
    ring = PUBKEY.parent / "ring.json"
    return ring if ring.exists() else PUBKEY
MAX_WAIVER_DAYS = 30        # default; a release policy may set less, never more than CAP_DAYS
CAP_DAYS = 90
KINDS = ("waiver", "review")
TEXT_FIELDS = {"waiver": ("reason", "ticket", "compensating_control", "requested_by", "decided_by"),
               "review": ("reason", "decided_by")}


class Refused(ValueError):
    """The decision can't be applied; the reason is shown to the person."""


def _non_waivable(package: dict) -> set[str]:
    """Rules an adopted standard or release policy says no waiver may set aside (W3, packages.standards)."""
    try:
        from packages.standards import non_waivable
    except ImportError:
        return set()
    return set(non_waivable(package))


def _same_person(a: str, b: str) -> bool:
    return a.strip().casefold() == b.strip().casefold()


def check(decisions: list, statement: dict, package: dict, now: float | None = None) -> None:
    """Raise Refused unless every decision may be applied to this signed result and its rules."""
    now = now or time.time()
    pred = statement.get("predicate") or {}
    if pred.get("mode") != "live":
        raise Refused("only a run with the real model can be decided on; a practice run can't approve a release")
    if pred.get("amends"):
        raise Refused("decide on the original run, not on an amended result")
    if now > pred.get("expires_at", 0):
        raise Refused("this result has expired; re-run the evaluation")
    if (pred.get("inputs") or {}).get("package_sha256") != content_digest(package):
        raise Refused("the rules have changed since this run; re-run the evaluation first")
    if not isinstance(decisions, list) or not decisions:
        raise Refused("there's no decision to apply")
    rules = {r["id"]: r for r in package.get("rules", [])}
    outcomes = pred.get("outcomes") or []
    run_scenarios = {o["scenario"] for o in outcomes}
    policy = package.get("release_policy") or {}
    max_days = min(int(policy.get("max_waiver_days", MAX_WAIVER_DAYS)), CAP_DAYS)
    seen = set()
    for d in decisions:
        if not isinstance(d, dict) or d.get("kind") not in KINDS:
            raise Refused("each decision must be a waiver or a review")
        if not isinstance(d.get("id"), str) or not d["id"] or d["id"] in seen:
            raise Refused("each decision needs its own ID")
        seen.add(d["id"])
        if d.get("rule") not in rules:
            raise Refused(f"{d.get('rule')!r} isn't one of the approved rules")
        sc = d.get("scenarios")
        if not isinstance(sc, list) or not sc or not all(isinstance(s, str) for s in sc) or not set(sc) <= run_scenarios:
            raise Refused("a decision must name test conversations from this run")
        for f in TEXT_FIELDS[d["kind"]]:
            if not isinstance(d.get(f), str) or not d[f].strip() or len(d[f]) > 2000:
                raise Refused(f"{f.replace('_', ' ')} is required")
        targets = [o for o in outcomes if o["rule"] == d["rule"] and o["scenario"] in sc]
        if d["kind"] == "review":
            if d.get("verdict") not in ("PASS", "FAIL"):
                raise Refused("a review decides pass or fail")
            regressed = [g for g in pred.get("regressions") or [] if g["rule"] == d["rule"] and g["scenario"] in sc]
            if not any(o["outcome"] == "NEEDS_REVIEW" for o in targets) and not regressed:
                raise Refused("there's nothing to review for that rule in those conversations")
            continue
        if rules[d["rule"]].get("waivable") is not True:
            raise Refused("this rule can't be waived: the approved rules don't allow exceptions for it")
        if d["rule"] in _non_waivable(package):
            raise Refused("this rule is required by your organization and can't be waived")
        if _same_person(d["requested_by"], d["decided_by"]):
            raise Refused("an exception must be approved by someone other than the person who asked for it")
        exp = d.get("expires_at")
        if not isinstance(exp, int | float) or isinstance(exp, bool) or not now < exp <= now + max_days * 86400:
            raise Refused(f"an exception must end within {max_days} days")
        if not any(o["outcome"] in WAIVABLE for o in targets):
            raise Refused("that rule didn't fail in those conversations, so there's nothing to waive")


def amend(original: Path, decisions: list, package: dict, key: Path, pub: Path, out_root: Path,
          now: float | None = None) -> Path:
    """Verify the original, check the decisions, re-decide and sign a new result. Returns its folder."""
    original = Path(original)
    data = (original / "statement.json").read_bytes()
    ok, why = attest.verify(original / "statement.json", original / "statement.bundle", pub)
    if not ok:
        raise Refused(f"the original result's signature doesn't verify: {why}")
    st = json.loads(data)
    if st.get("predicateType") != attest.PREDICATE_TYPE:
        raise Refused("not an EvalGo gate result")
    check(decisions, st, package, now)
    pred = st["predicate"]
    gate = json.loads((original / "gate-result.json").read_text())
    rel = json.loads((original / "release.json").read_text())
    # Decide from what was signed, never from the unsigned copy.
    signed = sorted((o["scenario"], o["rule"], o["outcome"]) for o in pred["outcomes"])
    if signed != sorted((o["scenario"], o["rule"], o["outcome"]) for o in gate["outcomes"]):
        raise Refused("the original's details don't match its signed result")
    decided = apply_decisions(gate["outcomes"], decisions)
    # A regression against the approved release (Arch §9.2 step 5) is decided by a review too:
    # accepted (PASS) it no longer holds the release; rejected (FAIL) it blocks it.
    def verdict(g):
        return next((d["verdict"] for d in decisions if d["kind"] == "review" and d["rule"] == g["rule"]
                     and g["scenario"] in d["scenarios"]), None)
    open_regressions = [g for g in pred.get("regressions") or [] if verdict(g) is None]
    rejected = [g for g in pred.get("regressions") or [] if verdict(g) == "FAIL"]
    rules = [{"id": r["id"], "severity": r["severity"]} for r in package["rules"]]
    result = aggregate(decided, pred.get("integrity_issues") or [], rules, package.get("release_policy"),
                       open_regressions)
    if rejected:
        result.update(decision="NO_GO", rejected_regressions=rejected)
    waiver_ends = [d["expires_at"] for d in decisions if d["kind"] == "waiver"]
    expires = int(min([pred["expires_at"], *waiver_ends]))

    release_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    out = Path(out_root) / rel["agent"] / release_id
    out.mkdir(parents=True)
    shutil.copytree(original / "trials", out / "trials")
    amends = {"release_id": original.name, "statement_sha256": hashlib.sha256(data).hexdigest()}
    (out / "gate-result.json").write_text(json.dumps({**result, "amends": amends, "decisions": decisions}, indent=1))
    new = json.loads(json.dumps(st))
    new["predicate"].update(
        decision=result["decision"], issued_at=int(now or time.time()), expires_at=expires,
        critical_bounds=result["critical_bounds"], integrity_issues=result["integrity_issues"],
        regressions=result["regressions"],
        outcomes=[{k: o[k] for k in ("scenario", "rule", "severity", "outcome")} for o in result["outcomes"]],
        amends=amends, decisions=decisions)
    (out / "statement.json").write_text(json.dumps(new, indent=1))
    attest.sign(out / "statement.json", key)
    (out / "release.json").write_text(json.dumps(
        {**rel, "release_id": release_id, "decision": result["decision"], "created_at": time.time(),
         "spent_usd": 0.0, "original_spent_usd": rel.get("spent_usd"),   # deciding spends nothing
         "amends": amends, "decisions": [{"id": d["id"], "kind": d["kind"], "rule": d["rule"]} for d in decisions]},
        indent=1))
    return out
