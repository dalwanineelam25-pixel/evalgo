"""Judge the same conversations again with today's rules and judges (R16; UX §7.1 "Replay existing
traces", §7.5 "drift of the evaluation itself"; Arch §8.1 offline trace replay, §8.5 backfill).

Persona: evaluation owner and release owner. Job: "did changing a check or a judge change what
EvalGo would have said about conversations it already judged?"

It does not test the agent (the conversations are the stored ones), so it is never signed and
never a release decision; every screen says so. Code checks are re-run exactly. LLM judges are
re-run only when the job carries a cost ceiling; otherwise their rules come out "not evaluated"
rather than reusing the old judge's labels. Output, in results/rescore/<agent>/<id>/rescore.json.
"""

import json
import time
import uuid
from pathlib import Path

from evalgo import attest
from evalgo.agents import REPO, AgentProfile
from evaluators.rules import rule_outcome
from packages.load import bind_rules, digest, load

RESCORE = REPO / "results" / "rescore"
NOTE = "Does not test the agent: the same stored conversations, judged again with today's rules."


def latest_release(agent: str, root: Path) -> Path | None:
    """The newest full real-model run (practice runs and quick checks aren't re-scored by default)."""
    found = []
    for rdir in (root / agent).glob("*") if (root / agent).is_dir() else []:
        try:
            pred = json.loads((rdir / "statement.json").read_text())["predicate"]
        except (OSError, ValueError, KeyError):
            continue
        if pred.get("mode") == "live" and pred.get("suite", "full") == "full" and not pred.get("amends"):
            found.append((pred.get("issued_at", 0), rdir))
    return max(found)[1] if found else None


def rescore(profile: AgentProfile, release_dir: Path, pub: Path, max_cost_usd: float | None = None,
            out_root: Path | None = None, progress=None) -> Path:
    report = progress or (lambda stage, **_: None)
    ok, why = attest.verify(release_dir / "statement.json", release_dir / "statement.bundle", pub)
    if not ok:
        raise ValueError(f"the run's signature doesn't verify, so it can't be re-scored: {why}")
    st = json.loads((release_dir / "statement.json").read_text())
    gate = json.loads((release_dir / "gate-result.json").read_text())
    pkg = load(profile.package)
    trials = sorted(d for d in (release_dir / "trials").iterdir() if (d / "evidence.json").exists())
    report("running", done=0, total=len(trials))
    evidence, skipped = [], []
    for t in trials:
        ev = json.loads((t / "evidence.json").read_text())
        path = profile.scenarios.get(ev["scenario"])
        if not path:
            skipped.append({"trial": t.name, "why": "this test conversation isn't in the golden set any more"})
            continue
        # Never reuse the old judge's labels: today's judges decide, or nobody does.
        ev["records"] = [r for r in ev["records"] if r.get("type") != "JudgeLabel"]
        ev.get("facts", {}).pop("judges_run", None)
        evidence.append((t.name, ev, json.loads(path.read_text())))
    judged = bool(max_cost_usd and pkg.get("judges"))
    if judged:
        report("scoring", done=0, total=len(evidence))
        from evalgo.judge import run_judges
        run_judges(pkg["judges"], [ev for _, ev, _ in evidence], budget_usd=max_cost_usd)
    before = {(o.get("trial"), o["rule"]): o["outcome"] for o in gate["outcomes"]}
    rows = []
    for tid, ev, sc in evidence:
        for rule in bind_rules(pkg, sc):
            now = rule_outcome(rule, ev)["outcome"]
            rows.append({"trial": tid, "scenario": ev["scenario"], "rule": rule["id"],
                         "before": before.get((tid, rule["id"])), "after": now})
    changed = [r for r in rows if r["before"] != r["after"]]
    rid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    out = (out_root or RESCORE) / profile.name / rid
    out.mkdir(parents=True)
    pred = st["predicate"]
    (out / "rescore.json").write_text(json.dumps({
        "format": "evalgo-rescore/v0", "id": rid, "agent": profile.name, "release_id": release_dir.name,
        "created_at": time.time(), "note": NOTE, "tests_the_agent": False, "signed": False,
        "rules_then": {**pred["package"], "sha256": (pred.get("inputs") or {}).get("package_sha256")},
        "rules_now": {**{k: pkg["package"][k] for k in ("id", "version")}, "sha256": digest(pkg)},
        "judges_rerun": judged, "judges": [j["id"] for j in pkg.get("judges", [])],
        "compared": len(rows), "changed": changed, "skipped": skipped,
        "by_change": _counts(changed)}, indent=1))
    return out


def _counts(changed: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in changed:
        key = f"{r['before'] or 'none'} → {r['after']}"
        out[key] = out.get(key, 0) + 1
    return out
