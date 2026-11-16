"""The golden set: its three kinds, holdout protection, coverage and quality (Arch §6.5,
§7.1–7.4; UX §6.4).

Persona: evaluation owner (curate it, keep the holdout honest, see where coverage is
thin) and product manager (see how big it is and what each conversation tests).

  core        approved requirements and representative workflows; run every time
  regression  conversations added from past failures, with their lineage
  holdout     restricted: hidden from anyone who tunes the agent (no holdout.read),
              rotated, and watched for leaks into the other kinds and the agent's code

Each agent's kinds, lineage and holdout log live next to its package, in
packages/<package folder>/golden.json. A conversation's kind isn't part of the signed
inputs (the gate pins each conversation's content), so moving a conversation between
kinds never makes a GO stale; editing its content does.
"""

import difflib
import json
import os
import random
import re
import subprocess
import time
from pathlib import Path

from evalgo import db, store
from packages import standards

KINDS = ("core", "regression", "holdout")
FORMAT = "evalgo-golden/v0"
ROTATION_DAYS = 90             # rotate the holdout at least this often (UX §6.4)
MAX_HOLDOUT_VIEWS = 5          # more views than this and the holdout counts as exposed
DUPLICATE_AT = 0.9             # similarity of user turns above which two conversations are duplicates
TEST_CARDS = {"4242424242424242", "4000056655665556", "5555555555554444", "378282246310005", "4111111111111111"}
SYNTHETIC_DOMAINS = ("example.com", "example.org", "example.net", "test", "invalid", "example")

SCHEMA = """
CREATE TABLE IF NOT EXISTS golden_access (
  id SERIAL PRIMARY KEY, agent TEXT NOT NULL, scenario TEXT NOT NULL, by TEXT NOT NULL, purpose TEXT NOT NULL,
  at DOUBLE PRECISION NOT NULL);
"""
db.register(SCHEMA)


class Refused(ValueError):
    pass


def _profile(agent: str):
    from evalgo.agents import refresh
    p = refresh().get(agent)
    if not p:
        raise Refused(f"there's no agent called {agent!r}")
    return p


def manifest_path(agent: str) -> Path:
    return _profile(agent).package.parent / "golden.json"


def manifest(agent: str) -> dict:
    """The agent's kinds and holdout log. No file yet means every conversation is core; a file
    that exists but can't be read is an error (never a quiet "nothing is holdout")."""
    path = manifest_path(agent)
    if path.exists():
        try:
            m = json.loads(path.read_text())
        except (OSError, ValueError):
            raise ValueError(f"{path.name} can't be read") from None
        if m.get("format") != FORMAT:
            raise ValueError(f"{path.name} isn't an {FORMAT} file")
        return m
    return {"format": FORMAT, "agent": agent, "cases": {}, "holdout": {"rotation_days": ROTATION_DAYS, "rotations": []},
            "retired": [], "changes": []}


def _save(agent: str, m: dict) -> None:
    p = manifest_path(agent)
    tmp = p.with_name(f".{p.name}.tmp")
    tmp.write_text(json.dumps(m, indent=1))
    os.replace(tmp, p)


def kind_of(agent: str, sid: str) -> str:
    k = (manifest(agent)["cases"].get(sid) or {}).get("kind", "core")
    return k if k in KINDS else "holdout"        # an unreadable kind is treated as the most restricted


def is_holdout(agent: str, sid: str) -> bool:
    """True when this conversation's contents must stay hidden from anyone tuning the agent.
    Fails closed: if the agent or its manifest can't be read, say holdout."""
    try:
        return kind_of(agent, sid) == "holdout"
    except Exception:  # noqa: BLE001
        return True


def _read_scenario(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _turns(sc: dict) -> list[str]:
    return [t["user"] for t in sc.get("turns", []) if isinstance(t, dict) and isinstance(t.get("user"), str)]


def cases(agent: str, reveal: bool = False) -> list[dict]:
    """Every conversation with its kind and lineage. Holdout contents are left out unless
    reveal is set (only the restricted endpoint sets it, after logging who looked)."""
    profile = _profile(agent)
    m = manifest(agent)
    out = []
    for sid, path in profile.scenarios.items():
        meta = m["cases"].get(sid) or {}
        kind = meta.get("kind", "core")
        sc = _read_scenario(path)
        hidden = kind == "holdout" and not reveal
        lineage = meta.get("lineage") or (sc or {}).get("lineage") or {
            "source": (sc or {}).get("source") or (sc or {}).get("derived_from") or "a lab fixture"}
        out.append({"id": sid, "kind": kind, "hidden": hidden, "readable": sc is not None,
                    "goal": None if hidden or not sc else sc.get("goal") or sc.get("description"),
                    "turns": [] if hidden or not sc else _turns(sc),
                    "expected": None if hidden or not sc else sc.get("expected"),
                    "scripted": bool(sc and sc.get("model_script")),
                    "editable": bool(profile.extra.get("connected")) and path.is_relative_to(profile.package.parent),
                    "lineage": lineage, "approved_by": (sc or {}).get("approved_by"),
                    "approved_at": (sc or {}).get("approved_at"), "edited_by": (sc or {}).get("edited_by"),
                    "added_at": meta.get("added_at"), "sha256": standards.digest(sc) if sc else None})
    return out


def set_kind(agent: str, sid: str, kind: str, reason: str, by: str) -> dict:
    """Move a conversation between core, regression and holdout. Every move is recorded;
    moving a conversation out of the holdout is a rotation (its contents may now be seen)."""
    if kind not in KINDS:
        raise Refused(f"kind must be one of {', '.join(KINDS)}")
    if sid not in _profile(agent).scenarios:
        raise Refused("this agent has no such test conversation")
    if not reason.strip():
        raise Refused("say why")
    m = manifest(agent)
    meta = m["cases"].setdefault(sid, {"kind": "core"})
    before = meta.get("kind", "core")
    if before == kind:
        raise Refused(f"it's already {kind}")
    if kind == "holdout":
        dup = [c for c in duplicates(agent) if sid in (c["a"], c["b"])]
        if dup:
            raise Refused("this conversation nearly duplicates another one; a holdout copy of a visible case leaks it")
    meta.update(kind=kind, moved_by=by, moved_at=time.time())
    if kind == "holdout":
        meta["holdout_since"] = time.time()
    m["changes"].append({"at": time.time(), "by": by, "what": f"{sid}: {before} → {kind}", "reason": reason[:500]})
    if before == "holdout":
        m["holdout"].setdefault("rotations", []).append({"at": time.time(), "by": by, "moved": [sid], "to": kind,
                                                         "reason": reason[:500]})
    _save(agent, m)
    return meta


# --- adding conversations: regressions (W5), packs (D7) --------------------------------

def _similar(a: list[str], b: list[str]) -> float:
    x, y = " ".join(a).lower(), " ".join(b).lower()
    return difflib.SequenceMatcher(None, x, y).ratio() if x and y else 0.0


def identifiers(text: str) -> list[str]:
    """Values that look like real people's data or secrets (D6: detect accidental real
    identifiers). Test card numbers and example.com-style addresses are synthetic."""
    from evidence.otlp import _CARD, _PATTERNS, _luhn
    found = []
    for m in _PATTERNS["email address"].finditer(text or ""):
        domain = m.group(0).rsplit("@", 1)[1].lower()
        if not any(domain == d or domain.endswith("." + d) for d in SYNTHETIC_DOMAINS):
            found.append(f"email address {m.group(0)}")
    for label in ("API key", "bearer token", "private key"):
        if _PATTERNS[label].search(text or ""):
            found.append(label)
    for m in _CARD.findall(text or ""):
        digits = re.sub(r"\D", "", m)
        if _luhn(digits) and digits not in TEST_CARDS:
            found.append("card number")
    if re.search(r"\b\d{3}-\d{2}-\d{4}\b", text or ""):
        found.append("social security number")
    return found


def synthetic_identity(seed: str) -> dict:
    """A made-up but realistic identity for fixtures (privacy-safe, deterministic per seed)."""
    rnd = random.Random(seed)
    first = rnd.choice(["Maya", "Arjun", "Lena", "Tomas", "Aiko", "Noor", "Sam", "Ines", "Kofi", "Priya"])
    last = rnd.choice(["Okafor", "Lindqvist", "Moreau", "Tanaka", "Haddad", "Silva", "Novak", "Reyes"])
    return {"name": f"{first} {last}", "email": f"{first}.{last}@example.com".lower(),
            "phone": f"+1-555-01{rnd.randint(10, 99)}", "card": "4242 4242 4242 4242",
            "account": f"ACC-{rnd.randint(10000, 99999)}"}


def redact_text(text: str, seed: str) -> str:
    """Replace accidental real identifiers with synthetic ones; secrets go entirely."""
    from evalgo import privacy
    fake = synthetic_identity(seed)
    from evidence.otlp import _CARD, _PATTERNS, _luhn

    def email(m):
        domain = m.group(0).rsplit("@", 1)[1].lower()
        return m.group(0) if any(domain == d or domain.endswith("." + d) for d in SYNTHETIC_DOMAINS) else fake["email"]
    text = _PATTERNS["email address"].sub(email, text)
    text = _CARD.sub(lambda m: fake["card"] if _luhn(re.sub(r"\D", "", m.group(0))) and
                     re.sub(r"\D", "", m.group(0)) not in TEST_CARDS else m.group(0), text)
    text = re.sub(r"\b\d{3}-\d{2}-\d{4}\b", "000-00-0000", text)
    return privacy.redact(text, ["secrets"])


SID = re.compile(r"[^a-z0-9]+")


def add_case(agent: str, scenario: dict, kind: str, lineage: dict, by: str) -> str:
    """Add one reviewed conversation (a regression from a past failure, or one from a
    scenario pack) to the agent's golden set: deduplicated, identifiers redacted, with its
    lineage. The person who approved it is the caller; nothing is added unreviewed."""
    if kind not in KINDS:
        raise Refused(f"kind must be one of {', '.join(KINDS)}")
    profile = _profile(agent)
    turns = [str(t).strip() for t in (scenario.get("user_turns") or _turns(scenario)) if str(t).strip()]
    if not 1 <= len(turns) <= 20 or any(len(t) > 2000 for t in turns):
        raise Refused("a test conversation needs 1 to 20 user messages of up to 2,000 characters")
    if not isinstance(lineage, dict) or not lineage.get("from"):
        raise Refused("say where this conversation came from (lineage)")
    folder = profile.package.parent / "scenarios"
    on_disk = {f.stem: _turns(_read_scenario(f) or {}) for f in folder.glob("*.json")} if folder.is_dir() else {}
    known = {c["id"]: (c["turns"], c["kind"]) for c in cases(agent, reveal=True)}
    for cid, cturns in on_disk.items():
        known.setdefault(cid, (cturns, kind_of(agent, cid)))
    clean_new = [redact_text(t, "dedupe") for t in turns]
    for cid, (cturns, ckind) in known.items():
        if max(_similar(turns, cturns), _similar(clean_new, cturns)) >= DUPLICATE_AT:
            raise Refused(f"it nearly duplicates {cid} ({ckind})")
    base = SID.sub("-", (scenario.get("id") or scenario.get("goal") or "case").lower()).strip("-")[:48] or "case"
    sid, n = base, 2
    while sid in known or (folder / f"{sid}.json").exists():
        sid, n = f"{base}-{n}", n + 1
    seed = f"{agent}/{sid}"
    clean = [redact_text(t, seed) for t in turns]
    folder.mkdir(parents=True, exist_ok=True)
    now = time.time()
    body = {"id": sid, "user_id": scenario.get("user_id", "evalgo-user"), "goal": (scenario.get("goal") or "")[:300],
            "turns": [{"user": t} for t in clean], "expected": (scenario.get("expected") or "")[:300],
            "approved_by": by, "approved_at": now, "source": lineage.get("from"), "lineage": lineage,
            **({"redacted": True} if clean != turns else {})}
    (folder / f"{sid}.json").write_text(json.dumps(body, indent=1))
    m = manifest(agent)
    m["cases"][sid] = {"kind": kind, "added_at": now, "added_by": by, "lineage": lineage,
                       **({"holdout_since": now} if kind == "holdout" else {})}
    m["changes"].append({"at": now, "by": by, "what": f"added {sid} ({kind})", "reason": lineage.get("from")})
    _save(agent, m)
    return sid


def adopt_pack(agent: str, pack_id: str, version: str, kind: str, by: str) -> list[str]:
    """Copy a published scenario pack's conversations into this agent's golden set (D7)."""
    obj = standards.read("scenarios", pack_id, version)
    if obj["status"] != "published":
        raise Refused(f"{obj['title']} v{version} isn't published")
    added, skipped = [], []
    for sc in obj.get("scenarios", []):
        try:
            added.append(add_case(agent, sc, kind, {"from": "scenario pack", "pack": pack_id, "version": version,
                                                    "sha256": standards.digest(obj), "case": sc.get("id")}, by))
        except Refused as e:
            skipped.append(f"{sc.get('id')}: {e}")
    if not added:
        raise Refused("nothing added: " + "; ".join(skipped))
    return added


def runs_here(agent: str, sid: str) -> bool:
    """Whether the agent's runs pick this conversation up (lab agents list fixed fixtures)."""
    return sid in _profile(agent).scenarios


# --- holdout governance (D4, D8) ---------------------------------------------------------

def reveal(agent: str, sid: str, by: str, purpose: str) -> dict:
    """A holdout conversation's contents, for someone allowed to see them. Every look is logged."""
    case = next((c for c in cases(agent, reveal=True) if c["id"] == sid), None)
    if not case:
        raise Refused("this agent has no such test conversation")
    with db.connect() as conn:
        conn.execute("INSERT INTO golden_access (agent, scenario, by, purpose, at) VALUES (%s,%s,%s,%s,%s)",
                     (agent, sid, by, (purpose or "review")[:200], time.time()))
    return case


def access_log(agent: str) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute("SELECT scenario, by, purpose, at FROM golden_access WHERE agent = %s ORDER BY at DESC LIMIT 200",
                            (agent,)).fetchall()
    return [{"scenario": s, "by": b, "purpose": p, "at": a} for s, b, p, a in rows]


def _repo_leaks(agent: str, texts: dict[str, list[str]]) -> dict[str, str]:
    """Holdout user turns found word for word in the agent's committed code or docs: the agent
    (or its prompt) may have been tuned on them. Checks 8-word runs (ConTAM: n < 8 detects best;
    arXiv 2411.03923) with `git grep` at the version under test, read-only."""
    profile = _profile(agent)
    if not profile.source_repo.exists():
        raise OSError("the agent's repository isn't on this machine")
    found = {}
    for sid, turns in texts.items():
        for t in turns:
            words = re.findall(r"\w+", t)
            for i in range(0, max(len(words) - 7, 0), 4):
                needle = " ".join(words[i:i + 8])
                r = subprocess.run(["git", "-C", str(profile.source_repo), "grep", "-q", "-i", "-F", "-e", needle,
                                    profile.ref, "--", profile.folder or "."], capture_output=True, timeout=20)
                if r.returncode == 0:
                    found[sid] = needle
                    break
            if sid in found:
                break
    return found


def holdout_status(agent: str) -> dict:
    """Rotation, exposure and leak warnings for the holdout (D4, D8)."""
    m = manifest(agent)
    allc = cases(agent, reveal=True)
    hold = [c for c in allc if c["kind"] == "holdout"]
    views: dict[str, int] = {}
    for e in access_log(agent):
        views[e["scenario"]] = views.get(e["scenario"], 0) + 1
    now = time.time()
    rot = m["holdout"].get("rotation_days", ROTATION_DAYS)
    dups = duplicates(agent)
    try:
        repo = _repo_leaks(agent, {c["id"]: c["turns"] for c in hold})
        repo_checked = True
    except (OSError, subprocess.SubprocessError):
        repo, repo_checked = {}, False
    items = []
    for c in hold:
        since = (m["cases"].get(c["id"]) or {}).get("holdout_since") or c.get("approved_at")
        age = (now - since) / 86400 if since else None
        warnings = []
        if age is not None and age > rot:
            warnings.append(f"in the holdout for {age:.0f} days; rotate every {rot}")
        if views.get(c["id"], 0) > MAX_HOLDOUT_VIEWS:
            warnings.append(f"viewed {views[c['id']]} times: treat it as exposed")
        for d in dups:
            other = d["b"] if d["a"] == c["id"] else d["a"] if d["b"] == c["id"] else None
            if other and kind_of(agent, other) != "holdout":
                warnings.append(f"nearly the same as visible conversation {other}")
        if c["id"] in repo:
            warnings.append(f"its words appear in the agent's code: “{repo[c['id']]}”")
        items.append({"id": c["id"], "age_days": round(age, 1) if age is not None else None,
                      "views": views.get(c["id"], 0), "warnings": warnings, "due": bool(warnings)})
    return {"count": len(hold), "rotation_days": rot, "items": items, "repo_checked": repo_checked,
            "rotations": m["holdout"].get("rotations", [])[-20:], "recommend": "add at least one holdout conversation"
            if not hold else None}


# --- coverage (D5, D9) ---------------------------------------------------------------------

def _latest_outcomes(conn, agent: str) -> tuple[str | None, list[dict]]:
    row = conn.execute("SELECT release_id, gate_result FROM releases WHERE agent = %s AND release->>'mutant' IS NULL "
                       "ORDER BY (mode = 'live') DESC, created_at DESC LIMIT 1", (agent,)).fetchone()
    return (row[0], row[1].get("outcomes", [])) if row else (None, [])


def tests_by_rule(agent: str) -> dict[str, list[str]]:
    """Which golden conversations exercise each check: the latest run's outcomes, and for checks
    that run didn't have, how they'd score on its evidence (shadow)."""
    from evalgo import library
    try:
        pkg = library.package_of(agent)[1]
    except library.Refused:
        return {}
    with store.connect() as conn:
        _, outcomes = _latest_outcomes(conn, agent)
    out: dict[str, set] = {}
    seen = {o["rule"] for o in outcomes}
    scored = lambda oc: oc not in ("NOT_TRIGGERED", "NOT_EVALUATED")   # noqa: E731 - exercised and actually scored
    for o in outcomes:
        if scored(o["outcome"]):
            out.setdefault(o["rule"], set()).add(o["scenario"])
    missing = [r for r in pkg.get("rules", []) if r["id"] not in seen]
    if missing:
        for rid, s in library.shadow(agent, missing)["rules"].items():
            for sid, counts in s["scenarios"].items():
                if any(scored(k) for k in counts):
                    out.setdefault(rid, set()).add(sid)
    return {k: sorted(v) for k, v in out.items()}


def coverage(agent: str) -> dict:
    """Coverage as a matrix of obligations, not a case count (Arch §6.5): every check tested by a
    conversation, every critical check proven able to fail, every record-changing tool exercised.
    The default answer is required covered / missing / can't verify."""
    from evalgo import library
    pkg = library.package_of(agent)[1]
    allc = cases(agent)
    with store.connect() as conn:
        rid, outcomes = _latest_outcomes(conn, agent)
        mutants = conn.execute("SELECT gate_result FROM releases WHERE agent = %s AND release->>'mutant' IS NOT NULL",
                               (agent,)).fetchall()
        tools_seen = set()
        if rid:
            for (ev,) in conn.execute("SELECT evidence FROM trials WHERE release_id = %s", (rid,)).fetchall():
                for r in ev.get("records", []):
                    if r["type"] == "ModelCall":
                        for b in ((r["data"].get("response") or {}).get("content") or []):
                            if isinstance(b, dict) and b.get("type") == "tool_use":
                                tools_seen.add(b.get("name"))
    by_rule = tests_by_rule(agent)
    cell: dict = {}
    for o in outcomes:
        cell.setdefault(o["rule"], {}).setdefault(o["scenario"], set()).add(o["outcome"])
    caught = {o["rule"] for (g,) in mutants for o in g.get("outcomes", []) if o["outcome"] in ("FAIL", "NEEDS_REVIEW")}
    caught |= {o["rule"] for o in outcomes if o["outcome"] == "FAIL"}
    obligations = []
    for r in pkg.get("rules", []):
        obligations.append({"kind": "tested", "check": r["id"], "statement": r.get("statement"),
                            "status": "covered" if by_rule.get(r["id"]) else "missing",
                            "detail": f"tested by {', '.join(by_rule[r['id']])}" if by_rule.get(r["id"])
                            else "no golden conversation tests this check"})
        if r.get("severity") == "critical":
            obligations.append({"kind": "can_fail", "check": r["id"], "statement": r.get("statement"),
                                "status": "covered" if r["id"] in caught else "cannot_verify",
                                "detail": "seen failing on a deliberately broken version" if r["id"] in caught
                                else "no run has shown this check can catch a fault"})
    for t in (pkg.get("agent_profile") or {}).get("tools") or []:
        if isinstance(t, dict) and t.get("changes_records"):
            status = "covered" if t["name"] in tools_seen else ("missing" if rid else "cannot_verify")
            obligations.append({"kind": "tool", "check": t["name"], "statement": f"exercise {t['name']}",
                                "status": status, "detail": "used in the latest run" if status == "covered"
                                else "no conversation in the latest run used it"})
    count = {k: sum(1 for o in obligations if o["status"] == k) for k in ("covered", "missing", "cannot_verify")}
    matrix = {"checks": [{"id": r["id"], "statement": r.get("statement"), "severity": r.get("severity")} for r in pkg.get("rules", [])],
              "scenarios": [{"id": c["id"], "kind": c["kind"]} for c in allc],
              "cells": {rule: {sc: sorted(v) for sc, v in row.items()} for rule, row in cell.items()}}
    sizes = {k: sum(1 for c in allc if c["kind"] == k) for k in KINDS}
    tests = {c["id"]: sorted(r for r, scs in by_rule.items() if c["id"] in scs) for c in allc}
    return {"agent": agent, "release_id": rid, "size": len(allc), "by_kind": sizes, "obligations": obligations,
            "summary": count, "untested_checks": [o["check"] for o in obligations if o["kind"] == "tested" and o["status"] == "missing"],
            "tests": tests, "matrix": matrix}


# --- quality controls (D6) ---------------------------------------------------------------

def duplicates(agent: str) -> list[dict]:
    allc = [c for c in cases(agent, reveal=True) if c["turns"]]
    out = []
    for i, a in enumerate(allc):
        for b in allc[i + 1:]:
            s = _similar(a["turns"], b["turns"])
            if s >= DUPLICATE_AT:
                out.append({"a": a["id"], "b": b["id"], "similarity": round(s, 2),
                            "leak": "holdout" in (a["kind"], b["kind"]) and a["kind"] != b["kind"]})
    return out


def quality(agent: str) -> dict:
    """Dedupe, accidental real identifiers, provenance and schema, per conversation."""
    allc = cases(agent, reveal=True)
    issues = []
    for c in allc:
        if not c["readable"]:
            issues.append({"scenario": c["id"], "kind": "unreadable", "detail": "only the harness machine can read it"})
            continue
        found = sorted({f for t in c["turns"] for f in identifiers(t)})
        if found:
            # Never quote a holdout conversation's contents here: say only what kind of value it holds.
            shown = sorted({"email address" if f.startswith("email address") else f for f in found}) \
                if c["kind"] == "holdout" else found
            issues.append({"scenario": c["id"], "kind": "identifiers", "detail": ", ".join(shown),
                           "fix": "redact" if c["editable"] else None})
        if not c["turns"]:
            issues.append({"scenario": c["id"], "kind": "schema", "detail": "no user messages"})
        if c["editable"] and not c["approved_by"]:
            issues.append({"scenario": c["id"], "kind": "provenance", "detail": "no reviewer recorded"})
        if c["editable"] and not c["expected"]:
            issues.append({"scenario": c["id"], "kind": "provenance", "detail": "no expected outcome"})
    dups = duplicates(agent)
    issues += [{"scenario": d["a"], "kind": "duplicate", "detail": f"{d['similarity']:.0%} like {d['b']}"
                + (" (holdout leak)" if d["leak"] else "")} for d in dups]
    return {"agent": agent, "checked": len(allc), "issues": issues, "duplicates": dups,
            "lineage": {c["id"]: c["lineage"] for c in allc}}


def redact_case(agent: str, sid: str, by: str) -> dict:
    """Replace accidental real identifiers in an editable conversation with synthetic ones.
    The content changes, so a GO that pinned it goes stale (the next run re-checks it)."""
    profile = _profile(agent)
    path = profile.scenarios.get(sid)
    if not path or not profile.extra.get("connected") or not path.is_relative_to(profile.package.parent):
        raise Refused("only conversations approved in the app can be edited here")
    sc = json.loads(path.read_text())
    turns = _turns(sc)
    clean = [redact_text(t, f"{agent}/{sid}") for t in turns]
    if clean == turns:
        raise Refused("nothing to redact")
    sc.update(turns=[{"user": t} for t in clean], redacted=True, edited_by=by, edited_at=time.time())
    path.write_text(json.dumps(sc, indent=1))
    m = manifest(agent)
    m["changes"].append({"at": time.time(), "by": by, "what": f"redacted {sid}", "reason": "accidental identifiers"})
    _save(agent, m)
    return next(c for c in cases(agent) if c["id"] == sid)


def summary(agent: str) -> dict:
    """D9: size, kinds and what each conversation tests, always visible."""
    cov = coverage(agent)
    return {"size": cov["size"], "by_kind": cov["by_kind"], "tests": cov["tests"], "untested_checks": cov["untested_checks"],
            "summary": cov["summary"]}
