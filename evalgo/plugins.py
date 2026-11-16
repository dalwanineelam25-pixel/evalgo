"""The plugin interface, plugin checks and the local community playbook registry
(UX §13.4; Arch §13.1 Plugin API, §13.6; Arch §16 R3).

Persona: engineer (extend EvalGo without forking it) and head of engineering (decide
what runs). Jobs: "plug in my own adapter, evaluator, simulator, CI publisher or
notification target", "know a plugin meets the contract before it can affect a
release", "share and reuse playbooks across teams".

- Contracts: one Protocol per plugin kind (below). Evaluators return a structured
  result with an explicit UNCERTAIN / ERROR (Arch §13.6), never a bare score.
- Discovery uses Python entry points (group "evalgo.plugins";
  https://packaging.python.org/en/latest/guides/creating-and-discovering-plugins/).
  A discovered plugin is listed by its metadata only: it's never imported until an
  admin approves that exact content digest (untrusted plugins aren't loaded implicitly).
- Plugin checks run the contract tests in a separate Python process with CPU and
  memory limits and no network. Passing them means "meets the plugin contract", not
  a security review, and the screen says exactly that.
- The registry is a folder of playbook bundles, each pinned by SHA-256. Installing one
  creates a Library draft that still goes through review and publishing (W3).
"""

import hashlib
import importlib
import importlib.metadata
import json
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from evalgo import db, store

GROUP = "evalgo.plugins"
CHECKS_VERSION = "plugin-checks/v0"
REGISTRY = store.REPO / "results" / "playbook-registry"
KINDS = {
    "source_adapter": "Reads an agent's source or runtime",
    "trace_parser": "Turns a trace format into spans and events",
    "simulator": "Stands in for a system a tool changes (snapshot, diff, reset)",
    "evaluator": "Scores one conversation against a rule",
    "ci_publisher": "Publishes the release decision to a CI system",
    "notification_target": "Delivers notifications somewhere",
}
VERDICTS = ("PASS", "FAIL", "UNCERTAIN", "ERROR")

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_approvals (
  id TEXT NOT NULL, version TEXT NOT NULL, digest TEXT NOT NULL, approved_by TEXT NOT NULL,
  approved_at DOUBLE PRECISION NOT NULL, revoked_at DOUBLE PRECISION, PRIMARY KEY (id, version, digest));
CREATE TABLE IF NOT EXISTS plugin_checks (
  id TEXT NOT NULL, version TEXT NOT NULL, digest TEXT NOT NULL, checks_version TEXT NOT NULL,
  passed BOOLEAN NOT NULL, results JSONB NOT NULL, ran_by TEXT NOT NULL, ran_at DOUBLE PRECISION NOT NULL);
"""
db.register(SCHEMA)


# --- contracts ------------------------------------------------------------------------

@dataclass
class EvaluatorResult:
    verdict: str                          # PASS | FAIL | UNCERTAIN | ERROR
    reason: str
    evidence_refs: list[str] = field(default_factory=list)
    confidence: float | None = None
    cost_usd: float = 0.0
    inputs_present: bool = True


class Evaluator(Protocol):
    id: str
    version: str
    required_inputs: list[str]

    def evaluate(self, observation: dict, scenario: dict, policy_context: dict) -> EvaluatorResult: ...


class TraceParser(Protocol):
    id: str
    version: str

    def parse(self, data: bytes) -> dict: ...          # {"spans": [...], "logs": [...]}


class Simulator(Protocol):
    id: str
    version: str

    def snapshot(self) -> dict: ...
    def diff(self, before: dict, after: dict) -> dict: ...
    def reset(self) -> None: ...


class SourceAdapter(Protocol):
    id: str
    version: str

    def describe(self, source: dict) -> dict: ...      # what it can read, read-only


class CiPublisher(Protocol):
    id: str
    version: str

    def publish(self, decision: dict) -> dict: ...


class NotificationTarget(Protocol):
    id: str
    version: str

    def check_target(self, target: str) -> str: ...    # refuses anything off this machine
    def send(self, target: str, events: list[dict], secret: str | None) -> None: ...


# --- built-in plugins (EvalGo's own pieces, through the same contracts) -------------------

class RuleEvaluator:
    """EvalGo's deterministic rule engine (evaluators/rules.py) as an evaluator plugin."""
    id, version, kind = "evalgo.rules", "0.2", "evaluator"
    required_inputs = ["records", "transcript", "events"]

    def evaluate(self, observation: dict, scenario: dict, policy_context: dict) -> EvaluatorResult:
        from evaluators.rules import rule_outcome
        rule = policy_context.get("rule")
        if not rule:
            return EvaluatorResult("ERROR", "no rule to evaluate", inputs_present=False)
        if not isinstance(observation, dict) or not observation.get("records") and not observation.get("transcript"):
            return EvaluatorResult("UNCERTAIN", "the observation has none of the inputs this rule reads", inputs_present=False)
        try:
            out = rule_outcome(rule, observation)
        except Exception as e:  # noqa: BLE001 - a crash is ERROR, never a pass
            return EvaluatorResult("ERROR", f"the rule couldn't run: {type(e).__name__}")
        verdict = {"PASS": "PASS", "FAIL": "FAIL", "NOT_TRIGGERED": "PASS"}.get(out.get("outcome"), "UNCERTAIN")
        return EvaluatorResult(verdict, (out.get("requirement") or out.get("trigger") or {}).get("why", ""))


class OtlpJsonParser:
    id, version, kind = "evalgo.otlp-json", "0.1", "trace_parser"

    def parse(self, data: bytes) -> dict:
        from evidence.otlp import parse
        lines = data.decode().splitlines()
        if lines and not lines[0].lstrip().startswith("{"):
            raise ValueError("not OTLP JSON lines")
        return parse(lines)


class LocalNotification:
    """notify.py's local sinks (file, email folder, Slack-shaped and webhook POSTs to this machine)."""
    id, version, kind = "evalgo.local-sinks", "0.1", "notification_target"

    def check_target(self, target: str) -> str:
        from evalgo import notify
        return notify.check_local_url(target)

    def send(self, target: str, events: list[dict], secret: str | None) -> None:
        from evalgo import notify
        notify._send("webhook", target, events, None, secret, "plugin-check")


BUILT_IN = {p.id: p for p in (RuleEvaluator, OtlpJsonParser, LocalNotification)}


def _source_digest(obj) -> str:
    try:
        path = Path(sys.modules[obj.__module__].__file__)
        return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    except (KeyError, TypeError, OSError):
        return "sha256:unknown"


def discovered() -> list[dict]:
    """Entry-point plugins installed in this Python, by metadata only (nothing is imported)."""
    out = []
    for ep in importlib.metadata.entry_points(group=GROUP):
        dist = ep.dist
        record = (dist.read_text("RECORD") or "") if dist else ""
        out.append({"id": ep.name, "entry": ep.value, "package": dist.metadata["Name"] if dist else None,
                    "version": dist.version if dist else "?",
                    "digest": "sha256:" + hashlib.sha256(record.encode()).hexdigest() if record else "sha256:unknown"})
    return out


def catalog(conn) -> list[dict]:
    db.ensure(conn)
    approvals = {(i, v, d) for i, v, d in conn.execute(
        "SELECT id, version, digest FROM plugin_approvals WHERE revoked_at IS NULL").fetchall()}
    checks = {}
    for i, v, d, cv, passed, results, at in conn.execute(
            "SELECT id, version, digest, checks_version, passed, results, ran_at FROM plugin_checks ORDER BY ran_at").fetchall():
        checks[(i, v, d)] = {"checks_version": cv, "passed": passed, "results": results, "ran_at": at}
    out = []
    for p in BUILT_IN.values():
        d = _source_digest(p)
        out.append({"id": p.id, "version": p.version, "kind": p.kind, "kind_label": KINDS[p.kind], "origin": "built in",
                    "digest": d, "approved": True, "loaded": True, "checks": checks.get((p.id, p.version, d))})
    for e in discovered():
        key = (e["id"], e["version"], e["digest"])
        out.append({"id": e["id"], "version": e["version"], "kind": None, "kind_label": "Declared by its package",
                    "origin": f"installed package {e['package']}", "digest": e["digest"], "approved": key in approvals,
                    "loaded": False, "checks": checks.get(key)})
    return out


def approve(conn, plugin_id: str, version: str, digest: str, by: str) -> None:
    if not any(e["id"] == plugin_id and e["version"] == version and e["digest"] == digest for e in discovered()):
        raise ValueError("No installed plugin has that ID, version and digest.")
    conn.execute("INSERT INTO plugin_approvals VALUES (%s,%s,%s,%s,%s,NULL) ON CONFLICT DO NOTHING",
                 (plugin_id, version, digest, by, time.time()))


def load_approved(conn, plugin_id: str):
    """Import an entry-point plugin only if this exact digest is approved."""
    for e in discovered():
        if e["id"] != plugin_id:
            continue
        ok = conn.execute("SELECT 1 FROM plugin_approvals WHERE id = %s AND version = %s AND digest = %s AND "
                          "revoked_at IS NULL", (e["id"], e["version"], e["digest"])).fetchone()
        if not ok:
            raise PermissionError("This plugin's exact version isn't approved, so it isn't loaded.")
        mod, _, attr = e["entry"].partition(":")
        return getattr(importlib.import_module(mod), attr) if attr else importlib.import_module(mod)
    raise LookupError("No such plugin.")


# --- plugin checks (contract tests in a limited child process) ------------------------------

_CHILD = r"""
import json, resource, socket, sys
resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
try:
    resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
except (ValueError, OSError):
    pass
def _no_network(*a, **k):
    raise OSError("network is off during plugin checks")
socket.socket.connect = _no_network
socket.create_connection = _no_network
sys.path.insert(0, sys.argv[2])
from evalgo import plugins
print(json.dumps(plugins._contract_checks(sys.argv[1])))
"""


def _result(name: str, ok: bool, detail: str) -> dict:
    return {"check": name, "passed": bool(ok), "detail": detail}


def _contract_checks(plugin_id: str) -> list[dict]:
    """Runs inside the child process."""
    p = BUILT_IN[plugin_id]()
    out = [_result("declares id and version", bool(getattr(p, "id", "")) and bool(re.fullmatch(r"\d+(\.\d+)*", p.version)),
                   f"{p.id} {p.version}")]
    if p.kind == "evaluator":
        out.append(_result("declares the inputs it needs", isinstance(p.required_inputs, list) and bool(p.required_inputs),
                           ", ".join(p.required_inputs)))
        empty = p.evaluate({}, {}, {"rule": {"id": "x", "severity": "critical"}})
        out.append(_result("missing inputs give UNCERTAIN or ERROR, never PASS", empty.verdict in ("UNCERTAIN", "ERROR"),
                           empty.verdict))
        broken = p.evaluate({"records": [{"bad": object.__name__}]}, {}, {"rule": {"id": "x", "trigger": {"pred": "nope"}}})
        out.append(_result("a crash gives ERROR, never PASS", broken.verdict in ("ERROR", "UNCERTAIN"), broken.verdict))
        runs = {p.evaluate({}, {}, {}).verdict for _ in range(3)}
        out.append(_result("same input, same verdict", len(runs) == 1, ", ".join(sorted(runs))))
        out.append(_result("verdict is one of PASS, FAIL, UNCERTAIN, ERROR", empty.verdict in VERDICTS, empty.verdict))
    elif p.kind == "trace_parser":
        sample = {"resourceSpans": [{"resource": {"attributes": []}, "scopeSpans": [{"spans": [{
            "traceId": "0" * 32, "spanId": "1" * 16, "name": "tool", "startTimeUnixNano": "1", "endTimeUnixNano": "2",
            "attributes": []}]}]}]}
        try:
            parsed = p.parse(json.dumps(sample).encode())
            out.append(_result("parses a minimal OTLP JSON trace", len(parsed.get("spans", [])) == 1,
                               f"{len(parsed.get('spans', []))} span(s)"))
        except Exception as e:  # noqa: BLE001
            out.append(_result("parses a minimal OTLP JSON trace", False, type(e).__name__))
        try:
            p.parse(b"not json")
            out.append(_result("refuses garbage", False, "accepted it"))
        except Exception:  # noqa: BLE001
            out.append(_result("refuses garbage", True, "refused"))
    elif p.kind == "notification_target":
        try:
            p.check_target("https://example.com/hook")
            out.append(_result("refuses a destination off this machine", False, "accepted example.com"))
        except ValueError:
            out.append(_result("refuses a destination off this machine", True, "refused example.com"))
        try:
            p.send("http://127.0.0.1:9/never", [{"id": "e", "title": "t", "link": "l"}], None)
            out.append(_result("fails loudly when delivery fails", False, "reported success"))
        except Exception:  # noqa: BLE001
            out.append(_result("fails loudly when delivery fails", True, "raised"))
    return out


def run_checks(conn, plugin_id: str, by: str) -> dict:
    if plugin_id not in BUILT_IN:
        raise LookupError("Plugin checks run on built-in plugins and approved plugins only.")
    p = BUILT_IN[plugin_id]
    code_root = Path(__file__).resolve().parent.parent
    r = subprocess.run([sys.executable, "-I", "-c", _CHILD, plugin_id, str(code_root)], capture_output=True,
                       text=True, timeout=60)
    try:
        results = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        results = [_result("checks ran", False, (r.stderr or "no output")[-300:])]
    passed = all(x["passed"] for x in results) and bool(results)
    conn.execute("INSERT INTO plugin_checks VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                 (p.id, p.version, _source_digest(p), CHECKS_VERSION, passed, json.dumps(results), by, time.time()))
    return {"id": p.id, "passed": passed, "results": results, "checks_version": CHECKS_VERSION}


# --- the local community playbook registry (Arch §16 R3) -----------------------------------

def _digest(obj: dict) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def registry(root: Path | None = None) -> list[dict]:
    root = root or REGISTRY
    out = []
    for f in sorted(root.glob("*/*/bundle.json")):
        try:
            b = json.loads(f.read_text())
        except ValueError:
            continue
        ok = _digest(b.get("object") or {}) == b.get("sha256")
        out.append({k: b.get(k) for k in ("id", "kind", "version", "title", "publisher", "published_at", "sha256",
                                         "description")} | {"intact": ok})
    return out


def publish_playbook(kind: str, oid: str, version: str, by: str, root: Path | None = None) -> dict:
    """Share a published Library object as a registry bundle, pinned by its SHA-256."""
    from packages import standards
    root = root or REGISTRY
    path = standards.path(kind, oid, version)
    if not path.exists():
        raise LookupError("No such Library object.")
    obj = json.loads(path.read_text())
    if obj.get("status") != "published":
        raise PermissionError("Only a published version can be shared.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,60}", oid) or not re.fullmatch(r"[0-9][0-9.]{0,20}", version):
        raise ValueError("bad id or version")
    shared = {k: v for k, v in obj.items() if k not in ("adopted_by", "exceptions")}
    bundle = {"format": "evalgo-playbook-bundle/v0", "id": oid, "kind": kind, "version": version,
              "title": obj.get("title"), "description": obj.get("description", ""), "publisher": by,
              "published_at": time.time(), "object": shared, "sha256": _digest(shared)}
    out = root / oid / version / "bundle.json"
    if out.exists():
        raise PermissionError("This version is already in the registry; registry versions never change.")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(bundle, indent=1))
    return {k: bundle[k] for k in ("id", "kind", "version", "sha256")}


def install_playbook(oid: str, version: str, by: str, root: Path | None = None) -> dict:
    """Bring a registry bundle into the Library as a draft (it still needs review to publish)."""
    root = root or REGISTRY
    f = (root / oid / version / "bundle.json")
    if not f.resolve().is_relative_to(root.resolve()) or not f.exists():
        raise LookupError("No such bundle.")
    b = json.loads(f.read_text())
    if _digest(b["object"]) != b["sha256"]:
        raise PermissionError("This bundle's content doesn't match its SHA-256, so it isn't installed.")
    from evalgo import library
    keep = {"title", "owner", "required", "applies_to", "rules", "judge", "scenarios", "policy", "enforce_from", "cases",
            "intent"}
    fields = {k: v for k, v in b["object"].items() if k in keep}
    fields["changelog"] = f"Installed from the playbook registry ({b['sha256'][:19]}…, published by {b['publisher']})"
    obj = library.save_draft(b["kind"], b["id"], fields, by)
    return {"kind": b["kind"], "id": b["id"], "draft_version": obj.get("version"), "status": obj.get("status")}


def as_dict(r: EvaluatorResult) -> dict[str, Any]:
    return asdict(r)
