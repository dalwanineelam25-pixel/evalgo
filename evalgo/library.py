"""The Library and each agent's assembled plan (Arch §6.1–6.2, §6.6; UX §6.1–6.2, §11).

Persona: head of engineering and head of product (publish the org's standards, see who
adopted them), maintainers (see why each check applies, adopt new versions, ask for an
exception), evaluation owner (validate a standard before it's published).

How it stays honest:
  - A standard is a versioned file (packages/standards.py). An agent's package names the
    versions it inherits and carries their checks itself, so the gate, the signature and
    the staleness checks enforce exactly what the plan shows. Nothing is applied silently:
    a new version is proposed with an impact diff, and adopting it is a person's act that
    makes the agent's last GO stale (its rules digest changes).
  - A check "Required by organization" can't be dropped; only an approved, time-limited
    exception from someone other than the requester takes it out (Inbox, W6 roles).
  - Draft checks are scored on past runs' evidence (shadow mode) and never reach the gate
    until a person approves them into the package.
"""

import fcntl
import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from evalgo import db, store
from packages import standards
from packages.load import bind_rules, digest, validate

OWNERS = {"baseline": "Head of engineering", "capability": "Platform and security",
          "domain": "Head of product", "judge": "Evaluation owner", "scenarios": "Evaluation owner",
          "release_policy": "Release owner"}
KIND_TITLES = {"baseline": "Enterprise baseline", "capability": "Capability pack", "domain": "Domain pack",
               "judge": "Judge", "scenarios": "Scenario pack", "release_policy": "Release policy"}
LAYERS = ("baseline", "capability", "domain")     # the kinds that add checks to a plan

SCHEMA = """
CREATE TABLE IF NOT EXISTS check_drafts (
  id SERIAL PRIMARY KEY, agent TEXT NOT NULL, rule JSONB NOT NULL, judge JSONB, source_kind TEXT NOT NULL,
  source TEXT NOT NULL, interpretation TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft',
  created_by TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL, decided_by TEXT, decided_at DOUBLE PRECISION);
"""
db.register(SCHEMA)


class Refused(ValueError):
    """A change EvalGo won't make; the reason is shown to the person."""


# --- reading packages and objects -----------------------------------------------------

def _profiles() -> dict:
    from evalgo.agents import refresh
    return refresh()


def _read(profile) -> tuple[Path, dict]:
    try:
        return profile.package, json.loads(profile.package.read_text())
    except (OSError, ValueError):
        raise Refused(f"{profile.name} has no approved package yet") from None


def package_of(agent: str) -> tuple[Path, dict]:
    profile = _profiles().get(agent)
    if not profile:
        raise Refused(f"there's no agent called {agent!r}")
    return _read(profile)


def packages() -> dict[str, dict]:
    out = {}
    for name, profile in list(_profiles().items()):     # a snapshot: refresh() rebuilds the registry
        try:
            out[name] = _read(profile)[1]
        except Refused:
            continue
    return out


def latest_published(kind: str, oid: str) -> dict | None:
    pub = [o for o in standards.objects() if o["kind"] == kind and o["id"] == oid and o["status"] == "published"]
    return max(pub, key=lambda o: standards.version_key(o["version"])) if pub else None


def _ref(obj: dict, params: dict | None = None) -> dict:
    return {"kind": obj["kind"], "id": obj["id"], "version": obj["version"], "sha256": standards.digest(obj),
            **({"params": params} if params else {})}


# --- writing a package (a person's act, never silent) ---------------------------------

@contextmanager
def _locked(folder: Path):
    lock = folder / ".evalgo-write.lock"
    lock.touch(exist_ok=True)
    with lock.open() as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _bump(pkg: dict, conn) -> str:
    major, minor, _ = (int(x) for x in (re.findall(r"\d+", pkg["package"]["version"]) + ["0", "0", "0"])[:3])
    used = {v for (v,) in conn.execute("SELECT version FROM packages WHERE id = %s", (pkg["package"]["id"],))}
    minor += 1
    while f"{major}.{minor}.0" in used:
        minor += 1
    return f"{major}.{minor}.0"


def write_package(agent: str, change, what: str, by: str) -> dict:
    """Apply change(pkg) to the agent's package as a new version. The result must pass the
    gate's own validation first (fail closed), so nothing written here can loosen the gate."""
    with _locked(package_of(agent)[0].parent):
        path, pkg = package_of(agent)
        before = digest(pkg)
        new = json.loads(json.dumps(pkg))
        change(new)
        if digest(new) == before:
            raise Refused("nothing would change")
        joined = join_required(agent, new)
        draft = new["package"].get("status") == "UNAPPROVED"   # K9: a plan started with no check that blocks (discover.draft_plan)
        if draft and any(r.get("severity") == "critical" and (r.get("review") or {}).get("decision") == "approved"
                         for r in new["rules"]):
            new["package"]["status"], draft = "APPROVED", False   # a person approved a check that blocks: it can gate now
        with store.connect() as conn:
            new["package"]["version"] = _bump(pkg, conn)
            new.setdefault("history", []).append({"version": new["package"]["version"], "from": pkg["package"]["version"],
                                                  "what": "; ".join([what] + joined), "by": by, "at": time.time()})
            try:
                # An unapproved plan is checked like an approved one, except that it may have no check that blocks
                # yet; it stays UNAPPROVED, which load.validate refuses to run or gate on.
                validate({**new, "package": {**new["package"], "status": "APPROVED"}} if draft else new)
            except ValueError as e:
                if not (draft and "no critical rules" in str(e)):
                    raise Refused(f"the gate wouldn't accept this plan: {e}") from None
            tmp = path.with_name(f".{path.name}.tmp")
            tmp.write_text(json.dumps(new, indent=1))
            os.replace(tmp, path)
            store.ingest_packages(conn)
    return new


# --- plan assembly (K2, K12) ----------------------------------------------------------

def _inherited(pkg: dict) -> dict[tuple[str, str], dict]:
    return {(r["kind"], r["id"]): r for r in pkg.get("inherits") or [] if isinstance(r, dict)}


def observed(agent: str, pkg: dict, conn=None) -> dict:
    """The package as applicability sees it: its declared capabilities plus what the agent's
    recorded runs showed it doing (changing rows in tables that aren't just conversation logs)."""
    caps = set((pkg.get("agent_profile") or {}).get("capabilities") or [])
    if suggested_params(agent, {"action_tables"}, conn).get("action_tables"):
        caps.add("changes_records")
    return {**pkg, "agent_profile": {**(pkg.get("agent_profile") or {}), "capabilities": sorted(caps)}}


def proposals(pkg: dict, agent: str | None = None) -> list[dict]:
    """Standards that apply to this agent and aren't adopted at their newest version:
    "New required standard" or "Optional recommendation" (UX §11.2 step 4)."""
    if agent:
        pkg = observed(agent, pkg)
    have = _inherited(pkg)
    out = []
    seen = set()
    for obj in standards.objects():
        key = (obj["kind"], obj["id"])
        if obj["kind"] not in LAYERS + ("release_policy",) or key in seen:
            continue
        latest = latest_published(*key)
        if not latest:
            continue
        seen.add(key)
        ok, why = standards.applies(latest, pkg)
        if not ok:
            continue
        cur = have.get(key)
        if cur and standards.version_key(cur["version"]) >= standards.version_key(latest["version"]):
            continue
        out.append({"kind": latest["kind"], "id": latest["id"], "version": latest["version"], "title": latest["title"],
                    "required": bool(latest.get("required")), "why": why, "current": cur["version"] if cur else None,
                    "label": "New required standard" if latest.get("required") else "Optional recommendation",
                    "enforce_from": latest.get("enforce_from")})
    return sorted(out, key=lambda p: (not p["required"], LAYERS.index(p["kind"]) if p["kind"] in LAYERS else 9))


def required_not_adopted(agent: str) -> list[dict]:
    """Required standards that apply to this agent but aren't in its plan (at their newest version).
    Until adopted, or until an organization-wide effective date, the gate doesn't check them."""
    _, pkg = package_of(agent)
    return [{"kind": p["kind"], "id": p["id"], "title": p["title"], "version": p["version"], "current": p["current"]}
            for p in proposals(pkg, agent) if p["required"]]


def plan(agent: str) -> dict:
    """The agent's plan as EvalGo assembled it: baseline + capability + domain + the agent's
    own rules + approved exceptions, each layer with why it applies (UX §6.1)."""
    path, pkg = package_of(agent)
    try:
        validate(pkg)
        valid, problem = True, None
    except ValueError as e:
        valid, problem = False, str(e)
    have = _inherited(pkg)
    cards = check_cards(agent, pkg)
    layers = []
    for (kind, oid), ref in have.items():
        try:
            obj = standards.read(kind, oid, ref["version"])
        except ValueError:
            obj = {"title": oid, "required": False}
        ids = {r["id"] for r in obj.get("rules", [])}
        layers.append({"kind": kind, "id": oid, "version": ref["version"], "title": obj.get("title", oid),
                       "required": bool(obj.get("required")), "why": standards.applies(obj, pkg)[1] if obj.get("rules") else "",
                       "owner": obj.get("owner") or OWNERS.get(kind), "checks": [c for c in cards if c["id"] in ids]})
    layers.sort(key=lambda layer: LAYERS.index(layer["kind"]) if layer["kind"] in LAYERS else 9)
    inherited_ids = {c["id"] for layer in layers for c in layer["checks"]}
    own = [c for c in cards if c["id"] not in inherited_ids and not c["draft"]]
    now = time.time()
    exceptions = [{**e, "active": standards.exception_active(e, now)} for e in pkg.get("exceptions") or []]
    return {"agent": agent, "package_id": pkg["package"]["id"], "version": pkg["package"]["version"],
            "valid": valid, "problem": problem, "layers": layers,
            "agent_checks": own, "drafts": [c for c in cards if c["draft"]],
            "exceptions": exceptions, "proposals": proposals(pkg, agent),
            "counts": {"checks": sum(1 for c in cards if not c["draft"]), "blocking": sum(1 for c in cards if c["blocks"]),
                       "drafts": sum(1 for c in cards if c["draft"])}}


# --- check cards (K11) -------------------------------------------------------------------

# Approved wording sometimes carries "(LLM judge; advisory until …)"; the card's badges say that instead.
JUDGE_NOTE = re.compile(r"\s*\((?:LLM )?judge[^)]*\)", re.I)

JUDGE_NAMES = {"llm_rubric": "an LLM judge", "code_plugin": "your team's code", "external": "an outside scoring service",
               "rule": "a rule"}


def _how(rule: dict, judges: dict) -> tuple[str, str]:
    """How a check is checked: code, a judge of one of the four kinds, or both."""
    used = standards.judges_used(rule.get("requirement"))
    if not used:
        return "code", "Code, on the recorded evidence"
    kinds = sorted({(judges.get(j) or {}).get("kind", "llm_rubric") for j in used})
    coded = any(p != "judge_says" for p in _preds(rule.get("requirement")))
    label = " and ".join(JUDGE_NAMES.get(k, k) for k in kinds)
    how = "code_and_judge" if coded else kinds[0] if len(kinds) == 1 else "llm_rubric"
    return how, f"{'Code and ' if coded else ''}{label[0].upper() + label[1:] if not coded else label}"


def _preds(expr) -> list[str]:
    if isinstance(expr, dict):
        return ([expr["pred"]] if "pred" in expr else []) + [p for v in expr.values() for p in _preds(v)]
    if isinstance(expr, list):
        return [p for v in expr for p in _preds(v)]
    return []


def _machine_check(rule: dict) -> tuple[bool, str]:
    problems = standards.expr_problems(rule.get("trigger")) + standards.expr_problems(rule.get("requirement"))
    if problems:
        return False, "can't be checked yet: " + "; ".join(dict.fromkeys(problems))
    return True, "checked the same way every run"


def _set_by(rule: dict, pkg: dict) -> str:
    origin = rule.get("origin") or {}
    if origin:
        return f"{origin.get('owner') or OWNERS.get(origin.get('kind'), 'The organization')} · {origin.get('title', origin.get('id'))} v{origin.get('version')}"
    review = rule.get("review") or {}
    src = rule.get("source") or ""
    if rule.get("drafted_from"):   # a person's own check (an MD file or a chat message), even in a discovered plan
        where = rule["drafted_from"]
        return f"{where if where.startswith('Drafted') else f'Drafted from {where}'}, approved by {review.get('by') or 'a person'}"
    if str(pkg["package"].get("authored_by", "")).startswith("evalgo discover") or rule.get("why_draft"):
        return f"Drafted by EvalGo from {src.split(':')[0] or 'the agent'}, approved by {review.get('by') or 'a person'}"
    return f"Written for this agent{f' from {src}' if src else ''}"


def check_cards(agent: str, pkg: dict | None = None) -> list[dict]:
    """One card per check (built-in, inherited, custom or draft), answering the same
    questions without digging: what, who set it, how it's checked, whether it blocks,
    whether its judge is trusted, which conversations test it, whether it's enforced."""
    from evalgo import golden
    from evalgo.web import views as v
    if pkg is None:
        pkg = package_of(agent)[1]
    judges = {j.get("id"): j for j in pkg.get("judges", []) if isinstance(j, dict)}
    tested = golden.tests_by_rule(agent)
    with db.connect() as conn:
        ci = v.ci_gate(conn, agent)
        drafts = conn.execute("SELECT id, rule, judge, source FROM check_drafts WHERE agent = %s AND status = 'draft' "
                              "ORDER BY created_at", (agent,)).fetchall()
    try:
        validate(pkg)
        gate_ok = True
    except ValueError:
        gate_ok = False
    excused = {e.get("rule"): e for e in pkg.get("exceptions") or [] if standards.exception_active(e)}
    fixed = standards.non_waivable(pkg)     # a standard's "can't be waived" wins over the rule's own flag
    if drafts:      # a draft is tested by the recorded conversations its shadow scoring triggered on
        scored = shadow(agent, [d[1] for d in drafts], pkg.get("judges", []) + [d[2] for d in drafts if d[2]])["rules"]
        for rid, sc in scored.items():
            tested[rid] = sorted(sid for sid, counts in sc["scenarios"].items()
                                 if any(k not in ("NOT_TRIGGERED", "NOT_EVALUATED") for k in counts))
    cards = []
    rows = [(r, None, None, None) for r in pkg.get("rules", [])] + [(d[1], d[0], d[3], d[2]) for d in drafts]
    for rule, draft_id, source, draft_judge in rows:
        how, how_text = _how(rule, {**judges, **({draft_judge["id"]: draft_judge} if draft_judge else {})})
        used = sorted(standards.judges_used(rule.get("requirement")))
        trust = [(j, *standards.judge_trust(judges[j])) if j in judges else (j, False, "not tested: a draft judge") for j in used]
        machine_ok, machine_why = _machine_check(rule)
        if not machine_ok:
            trusted = {"ok": False, "why": machine_why}
        elif trust:
            trusted = {"ok": all(t[1] for t in trust), "why": "; ".join(f"{t[0]}: {t[2]}" for t in trust)}
        else:
            trusted = {"ok": True, "why": "No judge: " + machine_why}
        draft = draft_id is not None
        critical = rule.get("severity") == "critical"
        blocks = (not draft) and critical and gate_ok
        origin = rule.get("origin") or {}
        tests = tested.get(rule["id"], [])
        if draft:
            enforced = {"state": "shadow", "plain": "Draft: scored on past runs, never blocks"}
        elif not gate_ok:
            enforced = {"state": "broken", "plain": "The plan doesn't validate, so no run can use it"}
        elif ci["enforced"]:
            enforced = {"state": "enforced", "plain": f"Enforced: {ci['status']}"}
        else:
            enforced = {"state": "decided", "plain": f"In every decision; {ci['status'].lower()}"}
        cards.append({
            "id": rule["id"], "statement": JUDGE_NOTE.sub("", v.no_phases(rule.get("statement") or rule["id"])).strip(),
            "severity": rule.get("severity"),
            "layer": origin.get("kind") or "agent", "origin": origin or None, "required": bool(origin.get("required")),
            "set_by": f"Drafted from {source}, not approved yet" if draft else _set_by(rule, pkg),
            "source": rule.get("source"), "how": how, "how_text": how_text,
            "blocks": blocks, "blocking": ("Shadow: scored, never blocks" if draft else
                                           "Blocks a release" if blocks else
                                           "Reported, doesn't block" if gate_ok else "Plan invalid"),
            "trusted": trusted, "tested_by": tests, "untested": not tests, "enforced": enforced,
            "when": ["Every release run"] if not draft else ["Past runs only (shadow)"],
            "exception": excused.get(rule["id"]), "draft": draft, "draft_id": draft_id,
            # W4's release waivers: only a rule marked waivable, and never one a standard fixes.
            "waivable": rule.get("waivable") is True and rule["id"] not in fixed,
            "version": pkg["package"]["version"]})
    for rid, e in excused.items():
        if not any(c["id"] == rid for c in cards):
            cards.append({"id": rid, "statement": f"Excused until {time.strftime('%d %b %Y', time.gmtime(e['expires_at']))}: {rid}",
                          "severity": None, "layer": "exception", "origin": None, "required": True,
                          "set_by": f"Exception approved by {e.get('approved_by')}", "source": e.get("reason"),
                          "how": "code", "how_text": "Not checked while the exception lasts", "blocks": False,
                          "blocking": "Excused", "trusted": {"ok": True, "why": ""}, "tested_by": [], "untested": False,
                          "enforced": {"state": "excused", "plain": "Not checked: approved exception"},
                          "when": [], "exception": e, "draft": False, "draft_id": None, "waivable": False,
                          "version": pkg["package"]["version"]})
    return cards


# --- shadow scoring (K14, K4 impact, K5 validation) ------------------------------------

_LATEST: dict[tuple, tuple[float, list]] = {}
LATEST_TTL_S = 60      # suggestions and shadow scores may lag a new release by a minute; the gate never reads this


def _latest_releases(conn, agent: str, n: int = 1) -> list[tuple[str, str]]:
    """The newest real-model releases of the unmodified agent, else practice runs."""
    key = (store.DSN, agent, n)
    hit = _LATEST.get(key)
    if hit and time.time() - hit[0] < LATEST_TTL_S:
        return hit[1]
    rows = conn.execute("SELECT release_id, mode FROM releases WHERE agent = %s AND release->>'mutant' IS NULL "
                        "ORDER BY (mode = 'live') DESC, created_at DESC LIMIT %s", (agent, n)).fetchall()
    _LATEST[key] = (time.time(), [(r, m) for r, m in rows])
    return _LATEST[key][1]


def _scenarios(agent: str) -> dict[str, dict]:
    """The agent's test conversations as JSON (for binding ${...} values), read once per call."""
    profile = _profiles().get(agent)
    out = {}
    for sid, path in (profile.scenarios.items() if profile else []):
        try:
            out[sid] = json.loads(path.read_text())
        except (OSError, ValueError):
            out[sid] = {}
    return out


@contextmanager
def _conn(conn=None):
    if conn is not None:
        yield conn
    else:
        with store.connect() as c:
            yield c


_TRIALS: dict[tuple, list] = {}       # (database, release) -> its trials; a stored release never changes


def stored_trials(conn, release_id: str) -> list:
    key = (store.DSN, release_id)
    if key not in _TRIALS:
        if len(_TRIALS) >= 8:
            _TRIALS.pop(next(iter(_TRIALS)))
        _TRIALS[key] = conn.execute("SELECT trial_id, scenario, evidence FROM trials WHERE release_id = %s "
                                    "ORDER BY trial_id", (release_id,)).fetchall()
    return _TRIALS[key]


def shadow(agent: str, rules: list[dict], judges: list[dict] | None = None, releases: int = 1, conn=None) -> dict:
    """How these checks would have scored on the agent's latest recorded runs. Scored on the
    stored evidence only: it never runs the agent, never spends, and never touches a decision."""
    from evaluators.rules import rule_outcome
    pkg = {"rules": rules, "judges": judges if judges is not None else package_of(agent)[1].get("judges", [])}
    out = {r["id"]: {"counts": {}, "scenarios": {}, "examples": []} for r in rules}
    scenarios = _scenarios(agent)
    with _conn(conn) as conn:
        rels = _latest_releases(conn, agent, releases)
        for rid, _mode in rels:
            for tid, sid, ev in stored_trials(conn, rid):
                try:
                    bound = bind_rules(pkg, scenarios.get(sid, {}))
                except ValueError as e:
                    bound = [None] * len(rules)
                    why = str(e)
                for rule, b in zip(rules, bound, strict=True):
                    res = out[rule["id"]]
                    if b is None:
                        oc, reason = "INCOMPLETE", why
                    else:
                        try:
                            o = rule_outcome(b, ev)
                            oc = o["outcome"]
                            reason = ((o.get("requirement") or o.get("trigger")) or {}).get("why", "")
                        except Exception as e:  # noqa: BLE001 - a broken draft is reported, never hidden
                            oc, reason = "INCOMPLETE", f"the check couldn't run: {type(e).__name__}"
                    res["counts"][oc] = res["counts"].get(oc, 0) + 1
                    res["scenarios"].setdefault(sid, {}).setdefault(oc, 0)
                    res["scenarios"][sid][oc] += 1
                    if oc in ("FAIL", "INCOMPLETE", "NEEDS_REVIEW") and len(res["examples"]) < 3:
                        res["examples"].append({"release_id": rid, "trial": tid, "scenario": sid, "outcome": oc, "why": reason})
    return {"releases": [r for r, _ in rels], "rules": out}


# --- adoption, impact diff (K4) ---------------------------------------------------------

_TABLES: dict[tuple, list[str]] = {}     # (database, agent, latest releases) -> tables their runs changed


def suggested_params(agent: str, names: set[str], conn=None) -> dict:
    """Proposed values for a standard's agent-specific mappings, from what EvalGo observed.
    record_tables: every table the agent's recorded runs changed."""
    out = {}
    if "record_tables" in names:
        with _conn(conn) as conn:
            rels = tuple(r for r, _ in _latest_releases(conn, agent, 3))
            key = (store.DSN, agent, rels)
            if key not in _TABLES:
                tables = set()
                for (diffs,) in conn.execute(
                        "SELECT jsonb_path_query_array(evidence, '$.records[*] ? (@.type == \"StateDiff\").data.diff') "
                        "FROM trials WHERE release_id = ANY(%s)", (list(rels),)).fetchall():
                    for diff in diffs or []:
                        tables |= {t for t, d in diff.items() if d.get("added") or d.get("changed")}
                _TABLES[key] = sorted(tables)
        out["record_tables"] = _TABLES[key]
    if "action_tables" in names:
        from evalgo.authoring import LOG_TABLES
        out["action_tables"] = sorted(t for t in suggested_params(agent, {"record_tables"}, conn)["record_tables"]
                                      if not LOG_TABLES.search(t))
    return out


def impact(agent: str, kind: str, oid: str, version: str, params: dict | None = None) -> dict:
    """What adopting this version would change for this agent, before anyone adopts it."""
    path, pkg = package_of(agent)
    obj = standards.read(kind, oid, version)
    if obj["status"] != "published":
        raise Refused(f"{obj['title']} v{version} isn't published")
    needed = standards.params_needed(obj.get("rules", []))
    proposed = {**suggested_params(agent, needed), **(params or {})}
    missing = sorted(n for n in needed if n not in proposed or proposed[n] in (None, ""))
    cur_ref = _inherited(pkg).get((kind, oid))
    cur = standards.read(kind, oid, cur_ref["version"]) if cur_ref else {"rules": []}
    old = {r["id"]: r for r in cur.get("rules", [])}
    new_rules = [standards.bind_params(r, proposed) for r in obj.get("rules", [])] if not missing else []
    new = {r["id"]: r for r in new_rules}
    have = {r["id"]: r for r in pkg.get("rules", [])}
    old_params = (cur_ref or {}).get("params") or {}

    def changed(i: str, r: dict) -> bool:
        before = standards.bind_params(old[i], old_params)
        return standards._semantics(r) != standards._semantics(before) or r.get("severity") != before.get("severity")
    diff = {"added": [r["statement"] for i, r in new.items() if i not in old and i not in have],
            "removed": [r["statement"] for i, r in old.items() if i not in new],
            "changed": [r["statement"] for i, r in new.items() if i in old and changed(i, r)],
            "already_here": [r["statement"] for i, r in new.items() if i in have and i not in old]}
    scored = shadow(agent, new_rules) if new_rules else {"releases": [], "rules": {}}
    would_fail = [{"id": i, "statement": new[i]["statement"], **s} for i, s in scored["rules"].items()
                  if s["counts"].get("FAIL") or s["counts"].get("INCOMPLETE")]
    return {"agent": agent, "kind": kind, "id": oid, "version": version, "title": obj["title"],
            "required": bool(obj.get("required")), "from_version": cur_ref["version"] if cur_ref else None,
            "params_needed": sorted(needed), "params": proposed, "params_missing": missing, "diff": diff,
            "shadow": scored, "would_fail": would_fail, "makes_go_stale": True,
            "changelog": obj.get("changelog", "")}


def _origin(obj: dict) -> dict:
    return {"kind": obj["kind"], "id": obj["id"], "version": obj["version"], "title": obj["title"],
            "required": bool(obj.get("required")), "owner": obj.get("owner") or OWNERS.get(obj["kind"])}


def _inherit(pkg: dict, obj: dict, params: dict) -> None:
    """Write one standard's checks into a package (replacing its previous version's), keep a stricter
    severity the agent already set, skip checks an approved exception excuses, pin the version."""
    kind, oid = obj["kind"], obj["id"]
    origin = _origin(obj)
    old_ref = _inherited(pkg).get((kind, oid))
    old_ids = {r["id"] for r in standards.read(kind, oid, old_ref["version"]).get("rules", [])} if old_ref else set()
    keep = [r for r in pkg["rules"] if not ((r.get("origin") or {}).get("id") == oid and r["id"] in old_ids)]
    own = {r["id"]: r for r in keep}
    excused = {e.get("rule") for e in pkg.get("exceptions") or [] if e.get("object") == oid and standards.exception_active(e)}
    for lr in obj.get("rules", []):
        if lr["id"] in excused:
            continue
        bound = {**standards.bind_params(lr, params), "origin": origin}
        if lr["id"] in own:        # the agent already has it: keep a stricter severity, take the standard's meaning
            sev = max(own[lr["id"]].get("severity", "minor"), bound["severity"], key=standards.SEVERITY_RANK.get)
            own[lr["id"]].update({**bound, "severity": sev})
        else:
            keep.append(bound)
    pkg["rules"] = keep
    if kind == "release_policy":
        pol = obj.get("policy") or {}
        rp = pkg["release_policy"]
        rp["critical_trials"] = max(rp.get("critical_trials", 0), pol.get("min_critical_trials", 0))
    if kind == "judge":
        entry = {**standards.definition(obj["judge"]), "library": _ref(obj),
                 "calibration": {"status": "approved", "report_sha256": (obj.get("calibration") or {}).get("report_sha256")}}
        pkg["judges"] = [j for j in pkg.get("judges", []) if j.get("id") != entry["id"]] + [entry]
    pkg["inherits"] = [r for r in pkg.get("inherits") or [] if (r.get("kind"), r.get("id")) != (kind, oid)] + [_ref(obj, params)]


def join_required(agent: str, pkg: dict) -> list[str]:
    """Decision 012: when a plan is drafted or re-approved, the required standards that apply join it.
    The plan first records what the agent's runs showed it doing (so the gate, which reads only the
    plan, agrees with the app). A standard needing values EvalGo hasn't observed doesn't join on a
    guess; it's named, and the gate keeps refusing until someone maps them. Returns what happened."""
    caps = sorted(set((pkg.get("agent_profile") or {}).get("capabilities") or [])
                  | set(observed(agent, pkg)["agent_profile"]["capabilities"]))
    if caps:
        pkg.setdefault("agent_profile", {})["capabilities"] = caps
    notes = []
    for m in standards.uncovered_required(pkg):
        obj = standards.read(m["kind"], m["id"], m["version"])
        needed = standards.params_needed(obj.get("rules", []))
        params = {k: v for k, v in suggested_params(agent, needed).items() if k in needed}
        missing = sorted(n for n in needed if params.get(n) in (None, "", []))
        if missing:
            notes.append(f"{obj['title']} v{obj['version']} needs {', '.join(missing)} mapped before it can join")
            continue
        _inherit(pkg, obj, params)
        notes.append(f"joined automatically: {obj['title']} v{obj['version']} (required by the organization)")
    return notes


def adopt(agent: str, kind: str, oid: str, version: str, params: dict | None, by: str) -> dict:
    """Adopt one published version into the agent's plan: its checks are written into the
    package (each marked with where it came from), replacing the previous version's."""
    obj = standards.read(kind, oid, version)
    if obj["status"] != "published":
        raise Refused(f"{obj['title']} v{version} isn't published")
    if kind not in LAYERS + ("release_policy", "judge"):
        raise Refused("only standards, release policies and judges are adopted into a plan")
    info = impact(agent, kind, oid, version, params)
    if info["params_missing"]:
        raise Refused(f"map {', '.join(info['params_missing'])} for this agent first")
    p = info["params"] if info["params_needed"] else {}
    p = {k: p[k] for k in info["params_needed"]}
    return write_package(agent, lambda pkg: _inherit(pkg, obj, p), f"adopted {obj['title']} v{version}", by)




def remove_check(agent: str, rule_id: str, by: str) -> dict:
    """Take a check out of the plan, where that's allowed: an agent's own rule or an optional
    recommendation. A check required by the organization needs an approved exception instead."""
    _, pkg = package_of(agent)
    rule = next((r for r in pkg["rules"] if r["id"] == rule_id), None)
    if not rule:
        raise Refused("this plan has no such check")
    if (rule.get("origin") or {}).get("required"):
        raise Refused("Required by organization: ask for an exception through the Inbox instead")
    if rule.get("severity") == "critical" and sum(r.get("severity") == "critical" for r in pkg["rules"]) == 1:
        raise Refused("this is the plan's only critical check; a plan needs one to decide a release")
    return write_package(agent, lambda p: p.update(rules=[r for r in p["rules"] if r["id"] != rule_id]),
                         f"removed {rule_id}", by)


# --- exceptions through the Inbox (K3) ---------------------------------------------------

def request_exception(agent: str, rule_id: str, reason: str, days: int, by: str) -> int:
    _, pkg = package_of(agent)
    rule = next((r for r in pkg["rules"] if r["id"] == rule_id), None)
    origin = (rule or {}).get("origin") or {}
    if not rule or not origin.get("required"):
        raise Refused("exceptions are only for checks required by the organization")
    if rule_id in standards.non_waivable(pkg):
        raise Refused("this check can't be waived, not even with an exception")
    if not reason.strip() or len(reason) > 1000:
        raise Refused("say why, in up to 1,000 characters")
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= standards.MAX_EXCEPTION_DAYS:
        raise Refused(f"an exception lasts 1 to {standards.MAX_EXCEPTION_DAYS} days")
    body = {"agent": agent, "rule": rule_id, "statement": rule.get("statement"), "object": origin["id"],
            "kind": origin["kind"], "version": origin["version"], "title": origin.get("title"),
            "reason": reason.strip(), "days": days, "requested_by": by, "requested_at": time.time()}
    from evalgo import collab
    with db.connect() as conn:
        if conn.execute("SELECT 1 FROM inbox WHERE kind = 'library_exception' AND status = 'open' AND agent = %s "
                        "AND body->>'rule' = %s", (agent, rule_id)).fetchone():
            raise Refused("an exception for this check is already waiting in the Inbox")
        return collab.add_item("library_exception", agent, f"{agent}#{rule_id}@{pkg['package']['version']}#{int(time.time())}",
                               f"Exception: {rule.get('statement')}", body, conn=conn)


def _apply_exception(body: dict, by: str) -> dict:
    if by == body.get("requested_by"):
        raise Refused("This needs a second person: you can't approve your own request.")
    now = time.time()
    exc = {"rule": body["rule"], "object": body["object"], "version": body["version"], "reason": body["reason"],
           "requested_by": body["requested_by"], "approved_by": by, "approved_at": now,
           "expires_at": now + int(body["days"]) * 86400}

    def change(pkg):
        pkg["exceptions"] = [e for e in pkg.get("exceptions") or [] if e.get("rule") != exc["rule"]] + [exc]
        pkg["rules"] = [r for r in pkg["rules"] if r["id"] != exc["rule"]]
    return write_package(body["agent"], change, f"exception for {exc['rule']} until "
                         f"{time.strftime('%d %b %Y', time.gmtime(exc['expires_at']))}", by)


def restore_check(agent: str, rule_id: str, by: str) -> dict:
    """Put an excused (or expired) required check back, exactly as the standard defines it."""
    _, pkg = package_of(agent)
    exc = next((e for e in pkg.get("exceptions") or [] if e.get("rule") == rule_id), None)
    if not exc:
        raise Refused("this check has no exception")
    ref = next((r for r in pkg.get("inherits") or [] if r.get("id") == exc["object"]), None)
    if not ref:
        raise Refused("the standard it came from isn't adopted any more")
    obj = standards.read(ref["kind"], ref["id"], ref["version"])
    lr = next((r for r in obj.get("rules", []) if r["id"] == rule_id), None)
    if not lr:
        raise Refused("the adopted version doesn't have this check")
    origin = {"kind": obj["kind"], "id": obj["id"], "version": obj["version"], "title": obj["title"],
              "required": bool(obj.get("required")), "owner": obj.get("owner") or OWNERS.get(obj["kind"])}

    def change(pkg):
        pkg["exceptions"] = [e for e in pkg.get("exceptions") or [] if e.get("rule") != rule_id]
        if not any(r["id"] == rule_id for r in pkg["rules"]):
            pkg["rules"].append({**standards.bind_params(lr, ref.get("params") or {}), "origin": origin})
    return write_package(agent, change, f"restored {rule_id}", by)


# --- drafting and publishing a standard (K5) --------------------------------------------

def _write_object(obj: dict) -> Path:
    try:
        return standards.write_object(obj)
    except ValueError as e:
        raise Refused(str(e)) from None


def next_version(kind: str, oid: str, breaking: bool = False) -> str:
    vs = standards.versions(kind, oid)
    if not vs:
        return "1.0.0"
    major, minor, _ = standards.version_key(vs[-1])
    return f"{major + 1}.0.0" if breaking else f"{major}.{minor + 1}.0"


def save_draft(kind: str, oid: str, fields: dict, by: str, version: str | None = None) -> dict:
    """Create or edit a draft. A published version never changes: editing one makes a new draft."""
    if kind not in standards.KINDS:
        raise Refused("unknown Library kind")
    if not standards.ID_RE.fullmatch(oid or ""):
        raise Refused("use lower-case letters, digits, dots and dashes for the id")
    existing = None
    if version:
        try:
            existing = standards.read(kind, oid, version)
        except ValueError:
            existing = None
    if existing and existing["status"] in ("published", "retired"):
        version, existing = None, {**existing, "revises": existing["version"]}
    version = version if existing and existing.get("status") in ("draft", "in_review") else next_version(kind, oid)
    allowed = {"title", "owner", "required", "applies_to", "rules", "judge", "scenarios", "policy", "changelog",
               "enforce_from", "cases", "intent"}
    if extra := set(fields) - allowed:
        raise Refused(f"unknown fields: {', '.join(sorted(extra))}")
    base = existing or {}
    obj = {**base, **fields, "format": standards.FORMAT, "kind": kind, "id": oid, "version": version,
           "status": "draft", "author": base.get("author") if base.get("status") == "draft" else by,
           "updated_by": by, "updated_at": time.time()}
    obj.setdefault("title", KIND_TITLES[kind])
    obj.setdefault("owner", OWNERS[kind])
    obj.setdefault("created_at", time.time())
    obj.pop("published_by", None)
    obj.pop("published_at", None)
    for r in obj.get("rules", []):
        if r.get("severity") not in standards.SEVERITY_RANK or not r.get("id") or not r.get("statement"):
            raise Refused("every check needs an id, a statement and a severity of critical, major or minor")
    _write_object(obj)
    return obj


def promote_rule(agent: str, rule_id: str, kind: str, oid: str, by: str) -> dict:
    """Start a shared standard from a proven agent rule (UX §11.2 step 1)."""
    _, pkg = package_of(agent)
    rule = next((r for r in pkg["rules"] if r["id"] == rule_id), None)
    if not rule:
        raise Refused("this agent has no such check")
    if kind not in LAYERS:
        raise Refused("a check can be promoted into a baseline, a capability pack or a domain pack")
    clean = {k: rule[k] for k in ("id", "statement", "severity", "trigger", "requirement", "required_evidence") if k in rule}
    clean["source"] = f"promoted from {agent} ({pkg['package']['id']} v{pkg['package']['version']})"
    drafts = [standards.read(kind, oid, v) for v in standards.versions(kind, oid)]
    cur = next((d for d in reversed(drafts) if d["status"] in ("draft", "in_review")), None)
    base = cur or (drafts[-1] if drafts else {"rules": [], "applies_to": {"agents": [agent]}})
    rules = [r for r in base.get("rules", []) if r["id"] != rule_id] + [clean]
    return save_draft(kind, oid, {"rules": rules, "applies_to": base.get("applies_to") or {"agents": [agent]},
                                  "title": base.get("title") or oid.replace("-", " ").capitalize()},
                      by, version=cur["version"] if cur else None)


def validation(kind: str, oid: str, version: str) -> dict:
    """What a reviewer needs before publishing (UX §11.2 step 2): evidence sources, affected
    agents and teams, how it scores on each one's latest runs, backward compatibility."""
    obj = standards.read(kind, oid, version)
    prev = latest_published(kind, oid)
    with store.connect() as conn:
        affected = _affected(obj, kind, oid, conn)
    checks = [{"id": r["id"], "statement": r["statement"], "machine": _machine_check(r)[1],
               "ok": _machine_check(r)[0]} for r in obj.get("rules", [])]
    return _validation_out(obj, kind, oid, version, prev, affected, checks)


def _affected(obj: dict, kind: str, oid: str, conn) -> list[dict]:
    pkgs = {a: observed(a, p, conn) for a, p in packages().items()}
    affected = []
    for agent, pkg in pkgs.items():
        ok, why = standards.applies(obj, pkg)
        if not ok:
            continue
        needed = standards.params_needed(obj.get("rules", []))
        params = {**suggested_params(agent, needed, conn),
                  **((_inherited(pkg).get((kind, oid)) or {}).get("params") or {})}
        missing = sorted(n for n in needed if params.get(n) in (None, ""))
        rules = [standards.bind_params(r, params) for r in obj.get("rules", [])] if not missing else []
        scored = shadow(agent, rules, conn=conn)["rules"] if rules else {}
        affected.append({"agent": agent, "why": why, "params_missing": missing,
                         "adopted": (_inherited(pkg).get((kind, oid)) or {}).get("version"),
                         "scores": {i: s["counts"] for i, s in scored.items()}})
    return affected


def _validation_out(obj: dict, kind: str, oid: str, version: str, prev, affected: list, checks: list) -> dict:
    breaking = []
    if prev and prev["version"] != version:
        old = {r["id"]: r for r in prev.get("rules", [])}
        new = {r["id"]: r for r in obj.get("rules", [])}
        breaking += [f"removes {i}" for i in old if i not in new]
        breaking += [f"adds {i}" for i in new if i not in old]
        breaking += [f"changes {i}" for i in new if i in old and standards._semantics(new[i]) != standards._semantics(old[i])]
        breaking += [f"raises {i} to {new[i]['severity']}" for i in new if i in old and
                     standards.SEVERITY_RANK[new[i]["severity"]] > standards.SEVERITY_RANK[old[i]["severity"]]]
    return {"kind": kind, "id": oid, "version": version, "title": obj["title"], "status": obj["status"],
            "required": bool(obj.get("required")), "checks": checks, "all_checkable": all(c["ok"] for c in checks),
            "affected": affected, "previous": prev["version"] if prev else None, "changes": breaking,
            "migration": "Agents keep their current version until a person adopts this one; adopting it makes their last GO stale."}


def request_publish(kind: str, oid: str, version: str, by: str) -> int:
    obj = standards.read(kind, oid, version)
    if obj["status"] != "draft":
        raise Refused(f"v{version} is {obj['status']}, not a draft")
    if kind == "judge":
        from evalgo import judges
        ok, why = judges.publishable(obj)
        if not ok:
            raise Refused(why)
    else:
        v = validation(kind, oid, version)
        if not v["all_checkable"]:
            raise Refused("every check must be checkable by code or a tested judge before it's published")
    obj["status"] = "in_review"
    obj["review_requested_by"], obj["review_requested_at"] = by, time.time()
    _write_object(obj)
    from evalgo import collab
    return collab.add_item("library_publish", "library", f"{kind}/{oid}@{version}", f"Publish {obj['title']} v{version}",
                           {"object_kind": kind, "id": oid, "version": version, "title": obj["title"],
                            "author": obj.get("author"), "requested_by": by})


def _publish(body: dict, decision: str, by: str) -> None:
    obj = standards.read(body["object_kind"], body["id"], body["version"])
    if obj["status"] != "in_review":
        raise Refused(f"v{obj['version']} isn't waiting for review")
    if decision == "rejected":
        obj["status"] = "draft"
        obj["rejected_by"], obj["rejected_at"] = by, time.time()
        _write_object(obj)
        return
    if by in (obj.get("author"), obj.get("review_requested_by")):
        raise Refused("This needs a second person: you can't approve your own request.")
    if obj["kind"] == "judge":
        from evalgo import judges
        ok, why = judges.publishable(obj)
        if not ok:
            raise Refused(why)
        obj["calibration"] = {**(obj.get("calibration") or {}), "status": "approved"}
    obj["status"] = "published"
    obj["published_by"], obj["published_at"] = by, time.time()
    _write_object(obj)


def retire(kind: str, oid: str, version: str, reason: str, by: str) -> dict:
    obj = standards.read(kind, oid, version)
    if obj["status"] != "published":
        raise Refused("only a published version can be retired")
    obj["status"], obj["retired_by"], obj["retired_at"], obj["retired_because"] = "retired", by, time.time(), reason[:500]
    p = standards.path(kind, oid, version)
    p.write_text(json.dumps(obj, indent=1))
    return obj


# --- Inbox integration (W6 renders and decides through these) ---------------------------

def inbox_view(kind: str, body: dict) -> dict:
    if kind == "library_exception":
        until = time.strftime("%d %b %Y", time.gmtime(time.time() + int(body.get("days", 0)) * 86400))
        return {"question": f"Allow {body.get('agent')} to skip “{body.get('statement')}” until {until}?",
                "why": body.get("reason"), "source": f"Required by {body.get('title')} v{body.get('version')}",
                "severity": "critical", "link": f"/agents/{body.get('agent')}?tab=plan",
                "author": body.get("requested_by"), "action": "exception.approve"}
    if kind == "library_publish":
        return {"question": f"Publish {body.get('title')} v{body.get('version')} to the Library?",
                "why": f"Drafted by {body.get('author')}", "source": KIND_TITLES.get(body.get("object_kind"), ""),
                "severity": None, "author": body.get("requested_by"),
                "link": f"/library?kind={body.get('object_kind')}&id={body.get('id')}&version={body.get('version')}",
                "action": "judge.publish" if body.get("object_kind") == "judge" else "standard.publish"}
    if kind == "judge_label":
        return {"question": f"Was the judge right? {body.get('question', '')}", "why": body.get("reason"),
                "source": body.get("judge"), "severity": None, "author": None,
                "link": f"/library?tab=judges&id={body.get('judge')}&view=queue", "action": "judge.label"}
    raise Refused(f"unknown Library item {kind!r}")


def decide_inbox(kind: str, body: dict, decision: str, by: str) -> None:
    """Apply a person's decision on a Library item. Fails closed: anything off is refused."""
    if decision not in ("approved", "rejected"):
        raise Refused("decide approved or rejected")
    if kind == "library_exception":
        if decision == "approved":
            _apply_exception(body, by)
        return
    if kind == "library_publish":
        _publish(body, decision, by)
        return
    if kind == "judge_label":
        return
    raise Refused(f"unknown Library item {kind!r}")


# --- Library overview (K1, K6) -----------------------------------------------------------

def catalog() -> list[dict]:
    """Every object with its versions and its adoption across agents:
    "Used by 3 agents; required by organization; 1 agent hasn't adopted v2"."""
    with store.connect() as conn:
        pkgs = {a: observed(a, p, conn) for a, p in packages().items()}
    groups: dict = {}
    for obj in standards.objects():
        groups.setdefault((obj["kind"], obj["id"]), []).append(obj)
    out = []
    for (kind, oid), objs in sorted(groups.items(), key=lambda kv: (standards.KINDS.index(kv[0][0]), kv[0][1])):
        objs.sort(key=lambda o: standards.version_key(o["version"]))
        pub = [o for o in objs if o["status"] == "published"]
        latest = pub[-1] if pub else None
        drafts = [o for o in objs if o["status"] in ("draft", "in_review")]
        used, stale, missing, excused = [], [], [], 0
        for agent, pkg in pkgs.items():
            ref = _inherited(pkg).get((kind, oid))
            if kind == "judge":
                ref = ref or next(({"version": (j.get("library") or {}).get("version")} for j in pkg.get("judges", [])
                                   if (j.get("library") or {}).get("id") == oid), None)
            if ref:
                used.append({"agent": agent, "version": ref["version"]})
                if latest and standards.version_key(ref["version"]) < standards.version_key(latest["version"]):
                    stale.append(agent)
            elif latest and kind in LAYERS + ("release_policy",) and standards.applies(latest, pkg)[0]:
                missing.append(agent)
            if kind == "scenarios" and not ref:
                from evalgo import golden
                try:
                    packs = {(m.get("lineage") or {}).get("version") for m in golden.manifest(agent)["cases"].values()
                             if (m.get("lineage") or {}).get("pack") == oid}
                except (ValueError, golden.Refused):
                    packs = set()
                if packs - {None}:
                    used.append({"agent": agent, "version": max(packs - {None}, key=standards.version_key)})
            excused += sum(1 for e in pkg.get("exceptions") or [] if e.get("object") == oid and standards.exception_active(e))
        head = latest or objs[-1]
        out.append({
            "kind": kind, "id": oid, "title": head["title"], "owner": head.get("owner") or OWNERS[kind],
            "required": bool(head.get("required")), "applies_to": head.get("applies_to") or {},
            "latest": latest["version"] if latest else None, "drafts": [{"version": d["version"], "status": d["status"]} for d in drafts],
            "versions": [{"version": o["version"], "status": o["status"], "published_at": o.get("published_at"),
                          "published_by": o.get("published_by"), "changelog": o.get("changelog", "")} for o in objs],
            "checks": len(head.get("rules", [])), "scenarios": len(head.get("scenarios", [])),
            "used_by": used, "not_on_latest": stale, "not_adopted": missing, "exceptions": excused,
            "updated_at": max(o.get("updated_at") or o.get("published_at") or 0 for o in objs),
            "trusted": _judge_status(head) if kind == "judge" else None,
            "binding_from": (latest or {}).get("enforce_from")})
    return out


def _judge_status(obj: dict) -> dict:
    from evalgo import judges
    return judges.status_summary(obj)


def detail(kind: str, oid: str, version: str) -> dict:
    obj = standards.read(kind, oid, version)
    review = kind in LAYERS and obj["status"] in ("draft", "in_review")     # what a reviewer needs; costly
    return {"object": obj, "sha256": standards.digest(obj), "validation": validation(kind, oid, version) if review else None}


def evaluator_catalog() -> list[dict]:
    """The typed evaluator catalog (Arch §6.2): what each kind of check is good for."""
    return [
        {"kind": "deterministic", "title": "Trace and state checks", "examples": "a tool ran before another; a record changed only after confirmation",
         "cost": "free, repeatable", "gate": "Yes, when the evidence is complete", "how": "code"},
        {"kind": "rule", "title": "Rule builder", "examples": "never close a ticket unless the user confirmed first",
         "cost": "free, repeatable", "gate": "Yes, once its test cases pass", "how": "rule"},
        {"kind": "llm_rubric", "title": "LLM judge (rubric)", "examples": "the answer is supported by the sources",
         "cost": "about $0.0001 a reply on gemini-2.5-flash-lite", "gate": "Only once calibrated; never a NO-GO on its own",
         "how": "llm_judge"},
        {"kind": "code_plugin", "title": "Your team's code", "examples": "organization-specific SLA or refund math",
         "cost": "sandboxed worker time", "gate": "Only once calibrated; runs isolated, no network", "how": "code_plugin"},
        {"kind": "external", "title": "Outside scoring service", "examples": "an existing fraud or policy service",
         "cost": "the service's own", "gate": "Only once calibrated; its answer is checked, never trusted as is",
         "how": "external"},
        {"kind": "human", "title": "A person", "examples": "a NEEDS REVIEW decision; labelling judge results",
         "cost": "people's time", "gate": "Yes, for approvals and calibration", "how": "human"}]


def search(needle: str) -> list[dict]:
    n = needle.lower().strip()
    if not n:
        return []
    hits = []
    for c in catalog():
        if n in f"{c['title']} {c['id']}".lower():
            hits.append({"kind": "judge" if c["kind"] == "judge" else "standard", "label": c["title"],
                         "detail": f"{KIND_TITLES[c['kind']]} · v{c['latest'] or c['versions'][-1]['version']}",
                         "agent": "", "link": f"/library?kind={c['kind']}&id={c['id']}"})
    return hits[:20]
