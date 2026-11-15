"""Load an evalgo-package/v0 and bind a scenario's parameters into its rules.

Validation fails closed: anything the gate would have to guess about is a
refusal, never a default that could turn into a GO.
"""

import hashlib
import json
import re
from pathlib import Path

REQUIRED_SECTIONS = ("package", "agent_profile", "paths", "environment", "rules",
                     "scenarios", "release_policy", "judges", "reliability_policy")
SEVERITIES = ("critical", "major", "minor")
PLACEHOLDER = re.compile(r"\$\{(\w+)\}")


def validate(pkg: dict) -> None:
    missing = [s for s in REQUIRED_SECTIONS if s not in pkg]
    if missing:
        raise ValueError(f"package is missing sections: {missing}")
    if pkg["package"].get("format") != "evalgo-package/v0":
        raise ValueError("not an evalgo-package/v0")
    if pkg["package"].get("status") != "APPROVED":
        raise ValueError("package is not APPROVED; refusing to gate on it")
    for rule in pkg["rules"]:
        if rule.get("severity") not in SEVERITIES:
            raise ValueError(f"rule {rule.get('id')!r}: severity must be one of {SEVERITIES}, "
                             f"got {rule.get('severity')!r}")
    if not any(r["severity"] == "critical" for r in pkg["rules"]):
        raise ValueError("package has no critical rules; it can't decide a release")
    n = pkg["release_policy"].get("critical_trials")
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise ValueError("release_policy.critical_trials must be an integer of at least 1")


def digest(obj) -> str:
    """SHA-256 of canonical JSON (sorted keys, no spaces): what a signed result pins
    for a package or a scenario. Any edit, even to a review note, changes it."""
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def load(path: Path) -> dict:
    pkg = json.loads(Path(path).read_text())
    validate(pkg)
    return pkg


def _bind(value, values: dict, missing: set):
    """Fill ${name} inside strings of the parsed structure. A value is only
    ever inserted as string content, so scenario text can't change the
    rule's shape. Other "$" text (e.g. "$100") is left alone."""
    if isinstance(value, str):
        def sub(m):
            if m.group(1) not in values:
                missing.add(m.group(1))
                return m.group(0)
            return values[m.group(1)]
        return PLACEHOLDER.sub(sub, value)
    if isinstance(value, list):
        return [_bind(v, values, missing) for v in value]
    if isinstance(value, dict):
        return {k: _bind(v, values, missing) for k, v in value.items()}
    return value


def bind_rules(pkg: dict, scenario: dict) -> list[dict]:
    """Rules with the scenario's values filled in; an unfilled ${name} is an error."""
    values = {k: v for k, v in scenario.items() if isinstance(v, str)}
    missing: set = set()
    rules = _bind(pkg["rules"], values, missing)
    if missing:
        raise ValueError(f"scenario doesn't provide {sorted(missing)} needed by the rules")
    return rules
