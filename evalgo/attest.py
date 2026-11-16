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
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

PREDICATE_TYPE = "https://evalgo.dev/attestations/gate-result/v0"
COSIGN_IMAGE = "ghcr.io/sigstore/cosign/cosign:v2.6.1"
VALID_DAYS = 14


def statement(subject_name: str, subject_digest: str, result: dict, package: dict,
              harness_commit: str, evidence_index: dict, mode: str = "unknown",
              source_tree: str | None = None, inputs: dict | None = None, suite: str = "full") -> dict:
    """source_tree: the git tree of the agent's code that was built (decision 008a), so a
    GO can be checked against the code being merged. inputs: digests of the rules,
    scenarios and model the decision was made with, so a GO can't outlive a change to them."""
    now = int(time.time())
    subjects = [{"name": subject_name, "digest": {"sha256": subject_digest.removeprefix("sha256:")}}]
    if source_tree:
        subjects.append({"name": "agent-source", "digest": {"gitTree": source_tree}})
    return {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": subjects,
        "predicateType": PREDICATE_TYPE,
        "predicate": {
            "decision": result["decision"],
            "mode": mode,  # "live" (real model) or "sim" (scripted model decisions)
            "suite": suite,  # "full" (a release evaluation) or "fast" (a quick check; never approves)
            "experimental": True,
            "package": {"id": package["package"]["id"], "version": package["package"]["version"]},
            "inputs": inputs or {},
            "harness_commit": harness_commit,
            "issued_at": now, "expires_at": now + VALID_DAYS * 86400,
            "critical_bounds": result["critical_bounds"],
            "integrity_issues": result["integrity_issues"],
            "regressions": result.get("regressions", []),
            **({"quick_check": result["quick_check"]} if "quick_check" in result else {}),
            "outcomes": [{k: o[k] for k in ("scenario", "rule", "severity", "outcome")} for o in result["outcomes"]],
            "evidence_index": evidence_index,
        },
    }


def _native_major() -> int | None:
    """The major version of a cosign installed on this machine, or None (then the container runs)."""
    global _NATIVE
    if _NATIVE is None:
        _NATIVE = (0,)
        if shutil.which("cosign"):
            r = subprocess.run(["cosign", "version"], capture_output=True, text=True)
            m = re.search(r"GitVersion:\s*v(\d+)\.", r.stdout + r.stderr)
            _NATIVE = (int(m.group(1)),) if m else (0,)
    return _NATIVE[0] or None


_NATIVE: tuple[int] | None = None


def rekor() -> tuple[str, Path] | None:
    """The transparency log, when one is configured (G8; opt-in): every signature is then recorded in
    it, and every check requires its log entry. EVALGO_REKOR_URL and EVALGO_REKOR_PUBKEY together;
    neither alone turns it on. Off by default: results signed before it was on have no log entry."""
    url, pub = os.environ.get("EVALGO_REKOR_URL"), os.environ.get("EVALGO_REKOR_PUBKEY")
    return (url, Path(pub).resolve()) if url and pub else None


def _cosign(args: list[str], mounts: list[Path]) -> subprocess.CompletedProcess:
    log = rekor()
    env = {**os.environ, "COSIGN_PASSWORD": ""}
    if log:
        env["SIGSTORE_REKOR_PUBLIC_KEY"] = str(log[1])
    if _native_major():
        # A key pair with an empty password, as in the container (never prompt).
        return subprocess.run(["cosign", *args], capture_output=True, text=True, env=env)
    vols = sum((["-v", f"{m}:{m}"] for m in sorted({p.resolve() for p in [*mounts, *([log[1].parent] if log else [])]})), [])
    # Root inside the throwaway container so it can read a root-only key file; no network, so
    # cosign can't reach anything (only the configured transparency log, when there is one).
    net = "host" if log else "none"
    extra = ["-e", "SIGSTORE_REKOR_PUBLIC_KEY"] if log else []
    return subprocess.run(["docker", "run", "--rm", "--user", "0:0", "--network", net,
                           "-e", "COSIGN_PASSWORD", *extra, *vols, COSIGN_IMAGE, *args],
                          capture_output=True, text=True, env=env)


def sign(statement_path: Path, key: Path) -> Path:
    statement_path, key = Path(statement_path).resolve(), Path(key).resolve()
    bundle = statement_path.with_suffix(".bundle")
    # cosign 3 signs only through a signing config unless told otherwise; these two flags keep the
    # bundle format every EvalGo verifier reads (the VM signs with the cosign 2.6.1 container).
    v3 = ["--use-signing-config=false", "--new-bundle-format=false"] if (_native_major() or 0) >= 3 else []
    log = rekor()
    tlog = ["--rekor-url", log[0], "--tlog-upload=true"] if log else ["--tlog-upload=false"]
    r = _cosign(["sign-blob", "--yes", "--key", str(key), *tlog, *v3,
                 "--bundle", str(bundle), str(statement_path)], [statement_path.parent, key.parent])
    if r.returncode != 0:
        raise RuntimeError(f"signing failed: {r.stderr.strip()[-400:]}")
    return bundle


def _issued_at(data: bytes) -> float | None:
    try:
        pred = json.loads(data).get("predicate") or {}
    except ValueError:
        return None
    t = pred.get("issued_at", pred.get("signed_at"))
    return t if isinstance(t, int | float) and not isinstance(t, bool) else None


def verify_with_ring(statement_path: Path, bundle: Path, ring_path: Path) -> tuple[bool, str]:
    """Key rotation and revocation (G8; Arch §14.1, §16 R3). keys/ring.json lists every key EvalGo
    has signed with, the time each was in use, and what was revoked:

      {"keys": [{"id": "k1", "pub": "evalgo.pub", "from": 0, "until": 1794760000, "revoked_at": null}, ...],
       "revoked_statements": ["<sha256 of a statement.json>", ...]}

    A result counts only if a key in the ring verifies it, that key isn't revoked, and the result
    was issued while the key was in use. A revoked key's signatures never count again, since a
    stolen key could have signed anything with any date. Fail closed: an unreadable ring, or one
    with no keys, verifies nothing."""
    import hashlib
    try:
        ring = json.loads(Path(ring_path).read_text())
        keys = ring["keys"]
        assert isinstance(keys, list) and keys
    except (OSError, ValueError, KeyError, AssertionError, TypeError):
        return False, "EvalGo's key ring can't be read, so no signature can be trusted"
    data = Path(statement_path).read_bytes()
    if hashlib.sha256(data).hexdigest() in set(ring.get("revoked_statements") or []):
        return False, "this result was revoked"
    issued = _issued_at(data)
    for k in keys:
        pub = Path(ring_path).parent / str(k.get("pub", ""))
        if not pub.is_file() or not pub.resolve().is_relative_to(Path(ring_path).parent.resolve()):
            continue
        ok, _ = verify_signature(statement_path, bundle, pub)
        if not ok:
            continue
        if k.get("revoked_at") is not None:
            return False, f"signed with key {k.get('id')}, which was revoked"
        until = k.get("until")
        if issued is None or issued < k.get("from", 0) or (until is not None and issued > until):
            return False, f"signed with key {k.get('id')}, outside the time it was in use"
        return True, f"signature verified (key {k.get('id')})"
    return False, "no key EvalGo trusts verifies this signature"


def verify(statement_path: Path, bundle: Path, trust: Path) -> tuple[bool, str]:
    """Verify against a key ring (keys/ring.json) or, for a single public key, that key."""
    if Path(trust).name == "ring.json":
        return verify_with_ring(statement_path, bundle, trust)
    return verify_signature(statement_path, bundle, trust)


def verify_signature(statement_path: Path, bundle: Path, pub: Path) -> tuple[bool, str]:
    # Resolve symlinks (e.g. macOS /var -> /private/var) so the paths cosign
    # sees inside its container match the folders mounted into it.
    statement_path, bundle, pub = (Path(x).resolve() for x in (statement_path, bundle, pub))
    log = rekor()
    tlog = ["--rekor-url", log[0]] if log else ["--insecure-ignore-tlog=true"]
    r = _cosign(["verify-blob", "--key", str(pub), "--bundle", str(bundle), *tlog, str(statement_path)],
                [statement_path.parent, bundle.parent, pub.parent])
    return r.returncode == 0, (r.stderr or r.stdout).strip()[-300:]


def check(statement_path: Path, bundle: Path, pub: Path, candidate_digest: str | None = None,
          now: float | None = None, candidate_tree: str | None = None,
          package_sha256: str | None = None, scenarios: dict | None = None,
          model: str | None = None) -> tuple[bool, str]:
    """The CI gate. True only for a validly signed, unexpired GO for exactly
    this candidate: the image digest, the code's git tree, or both, whichever the
    caller gives. With package_sha256, the GO must also have been decided with
    exactly those rules (decision 008a); with model, by exactly that model. Every other
    case is a refusal with a reason (fail closed)."""
    if not candidate_digest and not candidate_tree:
        return False, "no candidate to check against (give the image digest or the code's git tree)"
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
        ok, why = verify(frozen, bundle, pub)
    if not ok:
        return False, f"signature invalid: {why}"
    try:
        st = json.loads(data)
    except ValueError as e:
        return False, f"unreadable gate result: {e}"
    if not isinstance(st, dict) or st.get("_type") != "https://in-toto.io/Statement/v1" \
            or st.get("predicateType") != PREDICATE_TYPE:
        return False, "not an EvalGo gate result"
    try:
        return _judge(st, candidate_digest, candidate_tree, package_sha256, now, scenarios, model)
    except (KeyError, TypeError, AttributeError) as e:
        return False, f"malformed gate result ({type(e).__name__}: {e})"


def _judge(st: dict, candidate_digest, candidate_tree, package_sha256, now, scenarios=None, model=None) -> tuple[bool, str]:
    pred = st["predicate"]
    digests = [s["digest"].get("sha256") for s in st.get("subject", []) if s["digest"].get("sha256")]
    if candidate_digest and candidate_digest.removeprefix("sha256:") not in digests:
        return False, f"result is for {digests}, not this candidate"
    trees = [s["digest"]["gitTree"] for s in st.get("subject", []) if s["digest"].get("gitTree")]
    if candidate_tree and not trees:
        return False, "this result doesn't name the code it approved, so it can't approve this code"
    if candidate_tree and candidate_tree not in trees:
        return False, "no GO for this exact code: the result is for another version of it"
    if package_sha256 and (pred.get("inputs") or {}).get("package_sha256") != package_sha256:
        return False, "the GO was decided with other rules than the ones approved now; re-run the evaluation"
    if scenarios is not None and (pred.get("inputs") or {}).get("scenarios") != scenarios:
        return False, "the GO was decided on other test conversations than the golden set now; re-run the evaluation"
    if model and (pred.get("inputs") or {}).get("model") != model:
        return False, "the GO was decided with another model than the one configured now; re-run the evaluation"
    if (now or time.time()) > pred["expires_at"]:
        return False, "gate result expired"
    if pred["decision"] != "GO":
        return False, f"decision is {pred['decision']}, not GO"
    # Owner decision O18: only a run with the real model can approve a release. A
    # practice run (pre-written model replies) or an unknown mode never passes.
    if pred.get("mode") != "live":
        return False, "a practice run (pre-written model replies) can't approve a release; run it with the real model"
    # Results signed before suites existed were all full evaluations; every result signed since names its suite.
    if pred.get("suite", "full") != "full":
        return False, "a quick check can't approve a release; run the full evaluation"
    return True, "GO: signed, current, from the real model, and for this candidate"
