"""Which result decides for a piece of code (decision 011, the owner's pick on 16 Nov 2026).

The newest full real-model result for exactly the same inputs decides: the same code, the same
rules and the same golden set. Once a newer run of those inputs comes out anything but GO, an older
GO stops counting. Re-running until a GO comes up therefore doesn't work (Arch §14.1, score gaming).

- Practice runs, quick checks and deliberately broken builds never count. They can't approve a
  release, so they can't cancel one either.
- A result amended by people's decisions (evalgo.amend) counts at the time of the run it amends.
  The newest amendment of a run stands in for that run.
- Anything that can't be read or placed blocks: `Unclear` is raised (fail closed).

This module only orders results. The caller still checks the signature of the result that decides
(attest.check). It is VM-safe: files only, no database, no network.

Known limit: someone who can delete result folders can hide a newer run. This rule guards against
re-running, not against tampering with the results store.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


class Unclear(Exception):
    """A result EvalGo can't read or place, so it can't tell which run is newest. Nothing passes."""


@dataclass(frozen=True)
class Standing:
    decides: Path            # the result folder that decides for these inputs
    decision: str            # what it says, as signed (GO, NO_GO, INCOMPLETE, NEEDS_REVIEW)
    earlier_go: str | None   # the release ID of an older GO that no longer counts, if there is one


def _counts(st: dict, tree: str | None, digest: str | None, rules: str | None, scenarios: dict | None) -> bool:
    """Is this a full real-model result for exactly these inputs?"""
    pred = st["predicate"]
    if pred.get("mode") != "live" or pred.get("suite", "full") != "full":
        return False
    subject = [s["digest"] for s in st.get("subject", [])]
    same_code = (tree and tree in {d.get("gitTree") for d in subject}) or \
        (digest and digest.removeprefix("sha256:") in {d.get("sha256") for d in subject})
    if not same_code:
        return False
    inputs = pred.get("inputs") or {}
    if rules is not None and inputs.get("package_sha256") != rules:
        return False
    return scenarios is None or inputs.get("scenarios") == scenarios


def _original_time(rdir: Path, amends: dict) -> float:
    """When the run an amended result amends was signed, from that run's own result."""
    original = rdir.parent / amends["release_id"]
    try:
        data = (original / "statement.json").read_bytes()
    except OSError:
        raise Unclear(f"result {rdir.name} amends run {amends['release_id']}, which isn't here") from None
    if hashlib.sha256(data).hexdigest() != amends["statement_sha256"]:
        raise Unclear(f"run {amends['release_id']} changed after result {rdir.name} amended it")
    return json.loads(data)["predicate"]["issued_at"]


def standing(results: Iterable[Path], *, tree: str | None = None, digest: str | None = None,
             rules: str | None = None, scenarios: dict | None = None) -> Standing | None:
    """The result that decides for these inputs, or None if no full real-model run covers them.

    `results` are release folders (any mix of agents' runs; only the ones for these inputs count).
    Give the code as a git `tree`, an image `digest`, or both: a run of either counts as the same code.
    Raises Unclear when a finished result can't be read or placed."""
    if not tree and not digest:
        raise Unclear("no code to look up (give its git tree or image digest)")
    runs: dict[str, tuple[float, list]] = {}   # original run -> (its time, [(issued_at, id, folder, decision)])
    for rdir in results:
        if not rdir.is_dir() or not (rdir / "release.json").exists():
            continue    # still running, or stopped before anything was signed: not a result
        try:
            st = json.loads((rdir / "statement.json").read_bytes())
            if not _counts(st, tree, digest, rules, scenarios):
                continue
            pred = st["predicate"]
            amends = pred.get("amends")
            run, at = (amends["release_id"], _original_time(rdir, amends)) if amends else (rdir.name, pred["issued_at"])
            runs.setdefault(run, (at, []))[1].append((pred["issued_at"], rdir.name, rdir, pred["decision"]))
        except Unclear:
            raise
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise Unclear(f"EvalGo can't read result {rdir.name} ({type(e).__name__}), "
                          "so it can't tell which run of this code is newest") from None
    if not runs:
        return None
    # Newest run first (ties broken by ID, which starts with the time); within a run, its newest amendment.
    ordered = [max(members) for _, (_, members) in sorted(runs.items(), key=lambda kv: (kv[1][0], kv[0]), reverse=True)]
    _, _, decides, decision = ordered[0]
    earlier_go = next((rid for _, rid, _, d in ordered[1:] if d == "GO"), None) if decision != "GO" else None
    return Standing(decides=decides, decision=decision, earlier_go=earlier_go)


def plain(decision: str) -> str:
    return {"NO_GO": "NO-GO", "NEEDS_REVIEW": "NEEDS REVIEW"}.get(decision, decision)


def superseded(s: Standing, why: str) -> str:
    """Why an older GO no longer counts, in the words the gate and the app both use."""
    rid = s.decides.name
    if s.decision != "GO":
        return (f"A newer run of this exact code came out {plain(s.decision)} (release {rid}), so the earlier GO"
                f"{f' (release {s.earlier_go})' if s.earlier_go else ''} no longer counts. Fix the agent and run it again.")
    return f"The newest run of this exact code (release {rid}) can't be used: {why}."
