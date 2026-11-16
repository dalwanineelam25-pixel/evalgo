"""Library standards as files (Arch §6.1, §6.6; UX §11.1): the six object types, their
versions, the checks a package that adopts them must keep, and whether a judge is
tested enough to be trusted.

Pure functions over files, no database: the harness in the VM and the app both call
them, so "what the gate enforces" has one definition. Fail closed: anything that can't
be read or checked is a refusal (ValueError) or "not trusted", never a quiet default.

    packages/library/<kind>/<id>/<version>.json          one version of one object
    packages/library/judge/<id>/calibration/<sha>.json    a judge's calibration report

A published version never changes: a package pins it by digest, so an edit after
adoption makes the package refuse to load. Composition is explicit, like OPA bundles
with declared roots and a revision (openpolicyagent.org/docs/management-bundles): an
agent's package lists the versions it inherits and carries their checks itself, so the
signed decision pins exactly what was enforced.
"""

import hashlib
import json
import re
import time
from pathlib import Path

LIBRARY = Path(__file__).resolve().parent / "library"
FORMAT = "evalgo-library/v0"
REPORT_FORMAT = "evalgo-judge-calibration/v0"
KINDS = ("baseline", "capability", "domain", "judge", "scenarios", "release_policy")
STATUSES = ("draft", "in_review", "published", "retired")
SEMVER = re.compile(r"^(0|[1-9]\d{0,3})\.(0|[1-9]\d{0,3})\.(0|[1-9]\d{0,3})$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,79}$")
SEVERITY_RANK = {"minor": 0, "major": 1, "critical": 2}
SEMANTIC_KEYS = ("trigger", "requirement", "required_evidence")
MAX_EXCEPTION_DAYS = 90          # an exception is narrow and time-limited (UX §11, Arch §9.6)

# The least a calibration must show before a judge may decide anything (Arch §6.4, §6.6
# step 4). A report can ask for more, never less. Agreement is on cases a person labelled
# PASS or FAIL; kappa corrects it for chance (a judge that always says PASS on a mostly
# passing set gets high agreement and kappa 0).
TRUST_FLOOR = {"min_pass": 4, "min_fail": 4, "min_ambiguous": 1, "min_agreement": 0.85,
               "min_kappa": 0.6, "max_false_block": 0.10}


def digest(obj) -> str:
    """SHA-256 of canonical JSON (the same rule as packages.load.digest)."""
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def version_key(version: str) -> tuple[int, int, int]:
    m = SEMVER.fullmatch(version or "")
    if not m:
        raise ValueError(f"version {version!r} isn't MAJOR.MINOR.PATCH")
    return tuple(int(x) for x in m.groups())


def path(kind: str, oid: str, version: str, root: Path | None = None) -> Path:
    if kind not in KINDS:
        raise ValueError(f"unknown library kind {kind!r}")
    if not ID_RE.fullmatch(oid or ""):
        raise ValueError(f"library id {oid!r} isn't valid")
    version_key(version)
    return (root or LIBRARY) / kind / oid / f"{version}.json"


def read(kind: str, oid: str, version: str, root: Path | None = None) -> dict:
    """One version of one object, checked to be what its path says it is."""
    p = path(kind, oid, version, root)
    try:
        obj = json.loads(p.read_text())
    except (OSError, ValueError):
        raise ValueError(f"the Library has no readable {kind} {oid} v{version}") from None
    if (obj.get("format"), obj.get("kind"), obj.get("id"), obj.get("version")) != (FORMAT, kind, oid, version):
        raise ValueError(f"{p.name} doesn't describe {kind} {oid} v{version}")
    if obj.get("status") not in STATUSES:
        raise ValueError(f"{kind} {oid} v{version} has no valid status")
    return obj


def versions(kind: str, oid: str, root: Path | None = None) -> list[str]:
    folder = (root or LIBRARY) / kind / oid
    out = [p.stem for p in folder.glob("*.json") if SEMVER.fullmatch(p.stem)] if folder.is_dir() else []
    return sorted(out, key=version_key)


def objects(root: Path | None = None) -> list[dict]:
    """Every readable version of every object; unreadable files are skipped here (and refused by read())."""
    out = []
    base = root or LIBRARY
    for kind in KINDS:
        for folder in sorted((base / kind).glob("*/")) if (base / kind).is_dir() else []:
            for v in versions(kind, folder.name, root):
                try:
                    out.append(read(kind, folder.name, v, root))
                except ValueError:
                    continue
    return out


CAPABILITY_WORDS = {"changes_records": "change records"}


def capabilities(pkg: dict) -> set[str]:
    """What the agent can do, as the Library's capability packs name it (Arch §6.1 item 2)."""
    caps = set((pkg.get("agent_profile") or {}).get("capabilities") or [])
    for tool in (pkg.get("agent_profile") or {}).get("tools") or []:
        if isinstance(tool, dict) and tool.get("changes_records"):
            caps.add("changes_records")
    return caps


def applies(obj: dict, pkg: dict) -> tuple[bool, str]:
    """Whether a standard applies to this agent, and why, in words (UX §6.1)."""
    to = obj.get("applies_to") or {}
    agent = (pkg.get("package") or {}).get("agent")
    if to.get("all"):
        return True, "applies to every agent"
    if agent and agent in (to.get("agents") or []):
        return True, f"chosen for {agent}"
    if to.get("capability") and to["capability"] in capabilities(pkg):
        return True, f"this agent can {CAPABILITY_WORDS.get(to['capability'], to['capability'].replace('_', ' '))}"
    domain = (pkg.get("agent_profile") or {}).get("domain")
    if to.get("domain") and domain == to["domain"]:
        return True, f"this agent works in {domain.replace('-', ' ')}"
    return False, "doesn't apply to this agent"


def exception_active(exc: dict, now: float | None = None) -> bool:
    """An approved, unexpired, time-limited exception (approval recorded, not just asked for)."""
    now = time.time() if now is None else now
    try:
        approved_at, expires_at = float(exc["approved_at"]), float(exc["expires_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return (bool(exc.get("approved_by")) and approved_at <= now < expires_at
            and expires_at - approved_at <= MAX_EXCEPTION_DAYS * 86400)


def _semantics(rule: dict) -> dict:
    return {k: rule.get(k) for k in SEMANTIC_KEYS}


PARAM = re.compile(r"^\{\{(\w+)\}\}$")


def params_needed(obj) -> set[str]:
    """The agent-specific values a standard's checks need, written "{{name}}" (e.g. the tables
    this agent keeps its records in). The adopting team maps them; a person confirms."""
    if isinstance(obj, str):
        m = PARAM.fullmatch(obj)
        return {m.group(1)} if m else set()
    if isinstance(obj, list):
        return {n for v in obj for n in params_needed(v)}
    if isinstance(obj, dict):
        return {n for v in obj.values() for n in params_needed(v)}
    return set()


def bind_params(obj, params: dict):
    """The standard's check with this agent's values in place. A whole-string "{{name}}" is
    replaced by the value itself (a list stays a list); a missing value is an error."""
    if isinstance(obj, str):
        m = PARAM.fullmatch(obj)
        if not m:
            return obj
        if m.group(1) not in params:
            raise ValueError(f"no value for {m.group(1)!r}")
        return params[m.group(1)]
    if isinstance(obj, list):
        return [bind_params(v, params) for v in obj]
    if isinstance(obj, dict):
        return {k: bind_params(v, params) for k, v in obj.items()}
    return obj


def non_waivable(pkg: dict, root: Path | None = None) -> set[str]:
    """Checks no exception or waiver may set aside: flagged in an adopted standard, or listed by
    an adopted release policy (Arch §9.6). For W4's waivers as well as Library exceptions."""
    out = set()
    for ref in pkg.get("inherits") or []:
        try:
            obj = read(ref.get("kind"), ref.get("id"), ref.get("version"), root)
        except ValueError:
            continue
        out |= {r["id"] for r in obj.get("rules", []) if r.get("non_waivable")}
        out |= set((obj.get("policy") or {}).get("non_waivable") or [])
    return out


def latest_required(root: Path | None = None) -> list[dict]:
    """The newest published version of every required standard (a retired-only standard isn't required)."""
    newest: dict = {}
    for obj in objects(root):
        if obj.get("required") and obj["status"] == "published" and obj["kind"] in ("baseline", "capability", "domain", "release_policy"):
            key = (obj["kind"], obj["id"])
            if key not in newest or version_key(obj["version"]) > version_key(newest[key]["version"]):
                newest[key] = obj
    return list(newest.values())


def uncovered_required(pkg: dict, now: float | None = None, root: Path | None = None) -> list[dict]:
    """Required standards that apply to this plan (by what it declares: its capabilities, domain or
    name) and that it doesn't carry at any version, unless approved, unexpired exceptions excuse
    every one of their checks. A GO decided with such a plan isn't a clean GO (UX §1 "No
    unexplained GO"; Arch §6.1): the gate refuses it (decision 012). Fails closed: a standard that
    can't be read counts as uncovered."""
    now = time.time() if now is None else now
    have = {(r.get("kind"), r.get("id")) for r in pkg.get("inherits") or [] if isinstance(r, dict)}
    out = []
    for obj in latest_required(root):
        if (obj["kind"], obj["id"]) in have or not applies(obj, pkg)[0]:
            continue
        rules = obj.get("rules") or []
        excused = rules and all(any(e.get("rule") == r["id"] and e.get("object") == obj["id"] and exception_active(e, now)
                                    for e in pkg.get("exceptions") or []) for r in rules)
        if not excused:
            out.append({"kind": obj["kind"], "id": obj["id"], "title": obj["title"], "version": obj["version"]})
    return out


def coverage_problem(pkg: dict, now: float | None = None, root: Path | None = None) -> str | None:
    """The gate's reason to refuse a GO for this plan, or None when it covers every required standard."""
    try:
        missing = uncovered_required(pkg, now, root)
    except (OSError, ValueError) as e:
        return f"the required standards can't be read ({e}), so no GO can be trusted"
    if not missing:
        return None
    names = ", ".join(f"{m['title']} v{m['version']}" for m in missing)
    return f"doesn't cover required standard{'s' if len(missing) > 1 else ''} {names}"


def check_inherits(pkg: dict, now: float | None = None, root: Path | None = None) -> None:
    """A package that names Library standards must still carry every required check, unchanged
    in meaning and no weaker, unless an approved exception covers it (UX §11, Arch §6.1).
    Required standards past their organization-wide effective date must be adopted."""
    now = time.time() if now is None else now
    rules = {r.get("id"): r for r in pkg.get("rules", [])}
    inherits = pkg.get("inherits") or []
    if not isinstance(inherits, list):
        raise ValueError("inherits must be a list")
    adopted: dict[tuple[str, str], str] = {}
    fixed = non_waivable(pkg, root)
    for ref in inherits:
        if not isinstance(ref, dict):
            raise ValueError("an inherits entry isn't an object")
        obj = read(ref.get("kind"), ref.get("id"), ref.get("version"), root)
        label = f"{obj['title']} v{obj['version']}"
        if obj["status"] not in ("published", "retired"):
            raise ValueError(f"{label} isn't published, so no gate can rest on it")
        if digest(obj) != ref.get("sha256"):
            raise ValueError(f"{label} was changed after this agent adopted it")
        adopted[(obj["kind"], obj["id"])] = obj["version"]
        if obj["kind"] == "release_policy":
            floor = (obj.get("policy") or {}).get("min_critical_trials", 0)
            if (pkg.get("release_policy") or {}).get("critical_trials", 0) < floor:
                raise ValueError(f"{label} needs at least {floor} passing trials per critical check")
        if not obj.get("required"):
            continue
        for lr in obj.get("rules", []):
            lr = bind_params(lr, ref.get("params") or {})
            excused = [e for e in pkg.get("exceptions") or []
                       if e.get("rule") == lr["id"] and e.get("object") == obj["id"] and exception_active(e, now)]
            if excused and (lr.get("non_waivable") or lr["id"] in fixed):
                raise ValueError(f"{lr['id']} from {label} can't be waived, not even with an approved exception")
            pr = rules.get(lr["id"])
            if pr is None:
                if excused:
                    continue
                raise ValueError(f"the organization requires {lr['id']} ({label}); it can't be removed "
                                 "without an approved exception")
            if _semantics(pr) != _semantics(lr):
                raise ValueError(f"{lr['id']} differs from {label}; a required check can't be changed here")
            if SEVERITY_RANK.get(pr.get("severity"), -1) < SEVERITY_RANK[lr["severity"]]:
                raise ValueError(f"{lr['id']} is {lr['severity']} in {label}; an agent can raise it, not lower it")
    for obj in objects(root):
        start = obj.get("enforce_from")
        if not (obj.get("required") and obj["status"] == "published" and isinstance(start, int | float) and start <= now):
            continue
        if not applies(obj, pkg)[0]:
            continue
        have = adopted.get((obj["kind"], obj["id"]))
        if have is None or version_key(have) < version_key(obj["version"]):
            raise ValueError(f"{obj['title']} v{obj['version']} is required for every matching agent from "
                             f"{time.strftime('%d %b %Y', time.gmtime(start))}; adopt it first")


# --- judges -------------------------------------------------------------------------

def judges_used(expr) -> set[str]:
    """Judge ids a rule expression asks (judge_says predicates, at any depth)."""
    if isinstance(expr, dict):
        own = {expr.get("args", {}).get("judge")} if expr.get("pred") == "judge_says" else set()
        return {j for j in own if j} | {j for v in expr.values() for j in judges_used(v)}
    if isinstance(expr, list):
        return {j for v in expr for j in judges_used(v)}
    return set()


DEFINITION_KEYS = ("id", "kind", "unit", "question", "labels", "pass_label", "fail_label", "k", "min_confidence",
                   "inputs", "plugin", "endpoint", "rule")


def definition(judge: dict) -> dict:
    """The part of a judge that decides its verdicts: what calibration is measured against."""
    return {k: judge[k] for k in DEFINITION_KEYS if k in judge}


def meets(metrics: dict, thresholds: dict) -> tuple[bool, list[str]]:
    """Whether calibration metrics clear thresholds (each never below TRUST_FLOOR)."""
    t = {k: (max if k.startswith("min") else min)(thresholds.get(k, v), v) for k, v in TRUST_FLOOR.items()}
    by = metrics.get("by_expected") or {}
    short = []
    for label, key in (("PASS", "min_pass"), ("FAIL", "min_fail"), ("UNCERTAIN", "min_ambiguous")):
        if by.get(label, 0) < t[key]:
            short.append(f"needs at least {t[key]} labelled {label.lower()} cases, has {by.get(label, 0)}")
    if metrics.get("agreement") is None or metrics["agreement"] < t["min_agreement"]:
        short.append(f"agreement {metrics.get('agreement')} is below {t['min_agreement']}")
    if metrics.get("kappa") is None or metrics["kappa"] < t["min_kappa"]:
        short.append(f"kappa {metrics.get('kappa')} is below {t['min_kappa']}")
    if metrics.get("false_block_rate") is None or metrics["false_block_rate"] > t["max_false_block"]:
        short.append(f"false-block rate {metrics.get('false_block_rate')} is above {t['max_false_block']}")
    if metrics.get("missing_input_passes", 1) != 0:
        short.append("a case with missing inputs passed")
    if metrics.get("error_passes", 1) != 0:
        short.append("an error was counted as a pass")
    return not short, short


def read_report(oid: str, sha: str, root: Path | None = None) -> dict:
    if not re.fullmatch(r"[0-9a-f]{64}", sha or ""):
        raise ValueError("no calibration report is named")
    p = (root or LIBRARY) / "judge" / oid / "calibration" / f"{sha}.json"
    try:
        report = json.loads(p.read_text())
    except (OSError, ValueError):
        raise ValueError("the calibration report isn't on this machine") from None
    if digest(report) != sha or report.get("format") != REPORT_FORMAT:
        raise ValueError("the calibration report was changed after it was recorded")
    return report


def prompt_digest() -> str:
    """The rubric judges' prompt template: a change to it invalidates every rubric calibration."""
    from evalgo.judge import PROMPT
    return hashlib.sha256(PROMPT.encode()).hexdigest()


def judge_trust(entry: dict, root: Path | None = None) -> tuple[bool, str]:
    """Is this judge (as a package uses it) tested enough to decide anything? (UX §6.3, J7)
    Only a published Library judge whose definition is exactly the one calibrated, with a
    calibration report on this machine that clears the trust floor."""
    ref = entry.get("library") if isinstance(entry, dict) else None
    if not isinstance(ref, dict):
        return False, "not tested: this judge isn't a published Library judge"
    try:
        obj = read("judge", ref.get("id"), ref.get("version"), root)
        if obj["status"] not in ("published", "retired"):
            return False, f"not tested: v{obj['version']} isn't published"
        if digest(obj) != ref.get("sha256"):
            return False, "not tested: the Library judge changed after it was adopted"
        defn = definition(obj.get("judge") or {})
        if definition(entry) != defn:
            return False, "not tested: this copy differs from the calibrated judge"
        report = read_report(obj["id"], (obj.get("calibration") or {}).get("report_sha256"), root)
        if report.get("judge_sha256") != digest(defn):
            return False, "not tested: the calibration was for a different version of the judge"
        if defn.get("kind", "llm_rubric") == "llm_rubric" and report.get("prompt_sha256") != prompt_digest():
            return False, "not tested: the judging prompt changed since calibration"
        ok, short = meets(report.get("metrics") or {}, report.get("thresholds") or {})
    except ValueError as e:
        return False, f"not tested: {e}"
    if not ok:
        return False, "not trusted: " + "; ".join(short)
    m = report["metrics"]
    return True, f"trusted: {m['agreement']:.0%} agreement on {m['n']} labelled cases"


# --- helpers the harness (VM) and the app share: no database here -------------------------

def valid_expr(expr) -> bool:
    """A rule expression made only of predicates the engine knows."""
    from evaluators.rules import PREDICATES
    if not isinstance(expr, dict):
        return False
    if "pred" in expr:
        return expr["pred"] in PREDICATES and isinstance(expr.get("args", {}), dict)
    for op in ("any", "all", "first_decisive"):
        if op in expr:
            return isinstance(expr[op], list) and bool(expr[op]) and all(valid_expr(e) for e in expr[op])
    return False


COMBINATORS = ("any", "all", "first_decisive")


def _calls(expr) -> list[dict]:
    if isinstance(expr, dict):
        if "pred" in expr:
            return [expr]
        return [c for op in COMBINATORS for e in (expr.get(op) or []) for c in _calls(e)]
    return []


FIELD_ARGS = ("field_name", "field")   # the column a field predicate reads


def expr_problems(expr, tables: dict[str, set[str]] | None = None) -> list[str]:
    """Why a rule expression can't be checked as written; empty when it can. Beyond valid_expr: each
    predicate gets the arguments it takes, a value is never itself a check, and when the agent's tables
    are known ({table: its columns}), every table and column named is one the agent has. A rule that
    fails these never triggers, so it would look like a passing blocking rule while checking nothing
    (found by the new-agent acceptance test, 16 Nov)."""
    import inspect
    from evaluators.rules import PREDICATES
    if not valid_expr(expr):
        return ["it uses an unknown check or an empty list of checks"]
    out = []
    for call in _calls(expr):
        args = call.get("args") or {}
        try:
            inspect.signature(PREDICATES[call["pred"]]).bind(None, **args)
        except TypeError:
            out.append(f"{call['pred']} isn't given the arguments it takes")
        if any(isinstance(v, dict) and set(v) & {"pred", *COMBINATORS} for v in args.values()):
            out.append(f"{call['pred']} is given a check where a value belongs")
        if not tables:
            continue
        for t in ([args["table"]] if isinstance(args.get("table"), str) else []) + \
                 [t for t in args.get("tables") or [] if isinstance(t, str)]:
            if t not in tables:
                out.append(f"the agent has no table called {t}")
        columns = tables.get(args.get("table")) if isinstance(args.get("table"), str) else None
        if columns:
            named = [args[a] for a in FIELD_ARGS if isinstance(args.get(a), str)]
            named += [k.removesuffix("__gt") for k in (args.get("where") or {}) if isinstance(args.get("where"), dict)]
            out += [f"{args['table']} has no column called {c}" for c in named if c not in columns]
    return list(dict.fromkeys(out))


def write_object(obj: dict, root: Path | None = None) -> Path:
    """Write a draft or in-review version. A published or retired version never changes."""
    import os
    p = path(obj["kind"], obj["id"], obj["version"], root)
    if p.exists():
        try:
            cur = json.loads(p.read_text())
        except ValueError:
            cur = {}
        if cur.get("status") in ("published", "retired"):
            raise ValueError(f"{obj.get('title', obj['id'])} v{obj['version']} is published and can't change; make a new version")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.tmp")
    tmp.write_text(json.dumps(obj, indent=1))
    os.replace(tmp, p)
    return p
