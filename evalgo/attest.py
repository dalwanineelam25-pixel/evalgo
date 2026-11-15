"""Signed, artifact-bound gate results.

The gate result is the predicate of an in-toto Statement v1
(https://github.com/in-toto/attestation/blob/main/spec/v1/statement.md)
whose subject is the agent image digest, so a GO for one build can't be
reused for another. It is signed with cosign `sign-blob` and a local key
(no transparency log yet: Release 3 adds Rekor). Verification uses the same
public key. cosign runs from its official container image when the binary
isn't installed.
"""

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

PREDICATE_TYPE = "https://evalgo.dev/attestations/gate-result/v0"
COSIGN_IMAGE = "ghcr.io/sigstore/cosign/cosign:v2.6.1"
VALID_DAYS = 14


def statement(subject_name: str, subject_digest: str, result: dict, package: dict,
              harness_commit: str, evidence_index: dict, mode: str = "unknown") -> dict:
    now = int(time.time())
    return {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": subject_name, "digest": {"sha256": subject_digest.removeprefix("sha256:")}}],
        "predicateType": PREDICATE_TYPE,
        "predicate": {
            "decision": result["decision"],
            "mode": mode,  # "live" (real model) or "sim" (scripted model decisions)
            "experimental": True,
            "package": {"id": package["package"]["id"], "version": package["package"]["version"]},
            "harness_commit": harness_commit,
            "issued_at": now, "expires_at": now + VALID_DAYS * 86400,
            "critical_bounds": result["critical_bounds"],
            "integrity_issues": result["integrity_issues"],
            "outcomes": [{k: o[k] for k in ("scenario", "rule", "severity", "outcome")} for o in result["outcomes"]],
            "evidence_index": evidence_index,
        },
    }


def _cosign(args: list[str], mounts: list[Path]) -> subprocess.CompletedProcess:
    if shutil.which("cosign"):
        return subprocess.run(["cosign", *args], capture_output=True, text=True)
    vols = sum((["-v", f"{m}:{m}"] for m in sorted({p.resolve() for p in mounts})), [])
    # Root inside the throwaway container so it can read a root-only key file;
    # no network, so cosign can't reach anything.
    return subprocess.run(["docker", "run", "--rm", "--user", "0:0", "--network", "none",
                           "-e", "COSIGN_PASSWORD", *vols, COSIGN_IMAGE, *args],
                          capture_output=True, text=True, env={**os.environ, "COSIGN_PASSWORD": ""})


def sign(statement_path: Path, key: Path) -> Path:
    statement_path, key = Path(statement_path).resolve(), Path(key).resolve()
    bundle = statement_path.with_suffix(".bundle")
    r = _cosign(["sign-blob", "--yes", "--key", str(key), "--tlog-upload=false",
                 "--bundle", str(bundle), str(statement_path)], [statement_path.parent, key.parent])
    if r.returncode != 0:
        raise RuntimeError(f"signing failed: {r.stderr.strip()[-400:]}")
    return bundle


def verify_signature(statement_path: Path, bundle: Path, pub: Path) -> tuple[bool, str]:
    # Resolve symlinks (e.g. macOS /var -> /private/var) so the paths cosign
    # sees inside its container match the folders mounted into it.
    statement_path, bundle, pub = (Path(x).resolve() for x in (statement_path, bundle, pub))
    r = _cosign(["verify-blob", "--key", str(pub), "--bundle", str(bundle),
                 "--insecure-ignore-tlog=true", str(statement_path)],
                [statement_path.parent, bundle.parent, pub.parent])
    return r.returncode == 0, (r.stderr or r.stdout).strip()[-300:]


def check(statement_path: Path, bundle: Path, pub: Path, candidate_digest: str,
          now: float | None = None) -> tuple[bool, str]:
    """The CI gate. True only for a validly signed, unexpired GO for exactly
    this candidate. Every other case is a refusal with a reason (fail closed)."""
    statement_path, bundle, pub = (Path(x).resolve() for x in (statement_path, bundle, pub))
    # Read the bytes once, verify exactly those bytes, then parse them, so the
    # file can't change between the signature check and the decision.
    try:
        data = statement_path.read_bytes()
    except OSError as e:
        return False, f"unreadable gate result: {e}"
    if not bundle.exists():
        return False, "no signature bundle"
    with tempfile.TemporaryDirectory() as tmp:
        frozen = Path(tmp) / "statement.json"
        frozen.write_bytes(data)
        ok, why = verify_signature(frozen, bundle, pub)
    if not ok:
        return False, f"signature invalid: {why}"
    try:
        st = json.loads(data)
    except ValueError as e:
        return False, f"unreadable gate result: {e}"
    if st.get("_type") != "https://in-toto.io/Statement/v1" or st.get("predicateType") != PREDICATE_TYPE:
        return False, "not an EvalGo gate result"
    pred = st["predicate"]
    digests = [s["digest"].get("sha256") for s in st.get("subject", [])]
    if candidate_digest.removeprefix("sha256:") not in digests:
        return False, f"result is for {digests}, not this candidate"
    if (now or time.time()) > pred["expires_at"]:
        return False, "gate result expired"
    if pred["decision"] != "GO":
        return False, f"decision is {pred['decision']}, not GO"
    # Owner decision O18: only a run with the real model can approve a release. A
    # practice run (pre-written model replies) or an unknown mode never passes.
    if pred.get("mode") != "live":
        return False, "a practice run (pre-written model replies) can't approve a release; run it with the real model"
    return True, "GO: signed, current, from the real model, and for this candidate"
