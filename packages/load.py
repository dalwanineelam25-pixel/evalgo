"""Load an evalgo-package/v0 and bind a scenario's parameters into its rules."""

import json
import re
import string
from pathlib import Path

REQUIRED_SECTIONS = ("package", "agent_profile", "paths", "environment", "rules",
                     "scenarios", "release_policy", "judges", "reliability_policy")


def load(path: Path) -> dict:
    pkg = json.loads(Path(path).read_text())
    missing = [s for s in REQUIRED_SECTIONS if s not in pkg]
    if missing:
        raise ValueError(f"package is missing sections: {missing}")
    if pkg["package"].get("format") != "evalgo-package/v0":
        raise ValueError("not an evalgo-package/v0")
    if pkg["package"].get("status") != "APPROVED":
        raise ValueError("package is not APPROVED; refusing to gate on it")
    return pkg


def bind_rules(pkg: dict, scenario: dict) -> list[dict]:
    """Substitute ${incident_id} and the like from the scenario. Other "$"
    text (e.g. "$100" in a rule statement) is left alone, but a ${name}
    placeholder the scenario doesn't fill is an error, never a silent gap."""
    text = string.Template(json.dumps(pkg["rules"])).safe_substitute(
        {k: v for k, v in scenario.items() if isinstance(v, str)})
    left = re.findall(r"\$\{(\w+)\}", text)
    if left:
        raise ValueError(f"scenario doesn't provide {sorted(set(left))} needed by the rules")
    return json.loads(text)
