"""Compare two releases, or what's there now with the last approved release (R8–R10).

Persona: release owner, engineer, PM. Jobs: "what improved, regressed or became incomparable
since the approved version?" (UX §7.5) and "what changed since the last approved release?"
(UX §8.2, journey step 5). Read-only, from signed results; it decides nothing.

A rule or test conversation that changed between the two is "not directly comparable": its
counts are shown side by side, never as a difference (UX §7.5).
"""

import json
import subprocess

from gate.decide import cells
from packages.load import digest

STATUS_ORDER = ("newly failing", "less certain", "still failing", "not comparable", "new", "fixed",
                "dropped", "unchanged")


def identity(statement: dict, release: dict) -> dict:
    """What a signed result names: its code, build, rules, golden set, model and harness."""
    pred = statement.get("predicate") or {}
    inputs = pred.get("inputs") or {}
    subj = {s["name"]: s["digest"] for s in statement.get("subject", [])}
    return {"tree": (subj.get("agent-source") or {}).get("gitTree"), "commit": release.get("source_commit"),
            "image": next((d.get("sha256") for d in subj.values() if d.get("sha256")), None),
            "package": f"{(pred.get('package') or {}).get('id')} v{(pred.get('package') or {}).get('version')}",
            "package_sha256": inputs.get("package_sha256"), "rules": inputs.get("rules") or {},
            "scenarios": inputs.get("scenarios") or {}, "model": inputs.get("model") or release.get("served_model"),
            "harness": pred.get("harness_commit"), "mode": pred.get("mode")}


def _diff_keys(a: dict, b: dict) -> dict:
    return {"added": sorted(set(a) - set(b)), "removed": sorted(set(b) - set(a)),
            "changed": sorted(k for k in set(a) & set(b) if a[k] != b[k])}


def what_changed(cand: dict, base: dict) -> dict:
    """Identity differences, cand against base (both from identity())."""
    rules = _diff_keys(cand["rules"], base["rules"]) if cand["rules"] and base["rules"] else None
    # Compare code by its git tree when both name one, else by commit (the next run has no tree yet).
    same_code = cand["tree"] == base["tree"] if cand["tree"] and base["tree"] else cand["commit"] == base["commit"]
    return {
        "code": None if same_code else {"from": base["commit"] or base["tree"], "to": cand["commit"] or cand["tree"]},
        "build": None if not (cand["image"] and base["image"]) else cand["image"] != base["image"],
        "rules": None if cand["package_sha256"] == base["package_sha256"] else
                 {"from": base["package"], "to": cand["package"], **(rules or {"detail": "per-rule changes unknown"})},
        "golden_set": _diff_keys(cand["scenarios"], base["scenarios"]),
        "model": None if cand["model"] == base["model"] else {"from": base["model"], "to": cand["model"]},
        "harness": None if not (cand["harness"] and base["harness"]) else cand["harness"] != base["harness"],
    }


def comparable(cand: dict, base: dict):
    def same(rule: str, sc: str) -> bool:
        if cand["rules"] and base["rules"]:
            rule_same = cand["rules"].get(rule) == base["rules"].get(rule)
        else:
            rule_same = cand["package_sha256"] == base["package_sha256"]
        return rule_same and cand["scenarios"].get(sc) == base["scenarios"].get(sc)
    return same


def _status(c, b, same: bool) -> str:
    if b is None:
        return "new"
    if c is None:
        return "dropped"
    if not same:
        return "not comparable"
    unsure = lambda x: x["INCOMPLETE"] + x["NEEDS_REVIEW"]  # noqa: E731
    if c["FAIL"] and not b["FAIL"]:
        return "newly failing"
    if b["FAIL"] and not c["FAIL"]:
        return "fixed"
    if c["FAIL"]:
        return "still failing"
    return "less certain" if unsure(c) / sum(c.values()) > unsure(b) / sum(b.values()) else "unchanged"


def compare(cand_st: dict, cand_rel: dict, base_st: dict, base_rel: dict) -> dict:
    a, b = identity(cand_st, cand_rel), identity(base_st, base_rel)
    same = comparable(a, b)
    ca, cb = cells(cand_st["predicate"]["outcomes"]), cells(base_st["predicate"]["outcomes"])
    rows = []
    for rule, sc in sorted(set(ca) | set(cb)):
        x, y = ca.get((rule, sc)), cb.get((rule, sc))
        rows.append({"rule": rule, "scenario": sc, "status": _status(x, y, same(rule, sc)),
                     "now": dict(x) if x else None, "before": dict(y) if y else None})
    rows.sort(key=lambda r: (STATUS_ORDER.index(r["status"]), r["rule"], r["scenario"]))
    return {"changed": what_changed(a, b), "rows": rows,
            "counts": {s: sum(1 for r in rows if r["status"] == s) for s in STATUS_ORDER},
            "comparable": a["mode"] == b["mode"]}


def files_changed(repo, old: str | None, new: str | None) -> list[str] | None:
    """Files that differ between two versions of the code, when a repository with both is
    readable; None when it isn't (then the screen says the list isn't available)."""
    if not (repo and old and new) or old == new:
        return [] if old == new else None
    r = subprocess.run(["git", "-C", str(repo), "diff", "--name-status", old, new],
                       capture_output=True, text=True, timeout=20)
    return [line.replace("\t", " ") for line in r.stdout.splitlines()][:200] if r.returncode == 0 else None


def now_identity(profile) -> dict:
    """What the next run would be judged on: the code version under test, the rules and golden
    set as approved now, and the live model."""
    try:
        pkg = json.loads(profile.package.read_text())
    except (OSError, ValueError):
        pkg = {}
    scenarios = {}
    for sc, path in profile.scenarios.items():
        try:
            scenarios[sc] = digest(json.loads(path.read_text()))
        except (OSError, ValueError):
            scenarios[sc] = "unreadable"
    pkg_meta = pkg.get("package") or {}
    commit = (profile.extra.get("connected") or {}).get("commit")
    if not commit:      # a lab agent's version is a git ref (often a tag): name its commit
        r = subprocess.run(["git", "-C", str(profile.source_repo), "rev-parse", "--verify", "--quiet",
                            f"{profile.ref}^{{commit}}"], capture_output=True, text=True)
        commit = r.stdout.strip() or profile.ref
    return {"tree": None, "commit": commit,
            "image": None, "package": f"{pkg_meta.get('id')} v{pkg_meta.get('version')}",
            "package_sha256": digest(pkg) if pkg else None,
            "rules": {r["id"]: digest(r) for r in pkg.get("rules", [])}, "scenarios": scenarios,
            "model": "gemini-2.5-flash-lite", "harness": None, "mode": "live"}
