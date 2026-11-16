"""Rotate EvalGo's signing key and revoke keys or results (G8; Arch §14.1 "key rotation", §16 R3).

Persona: CISO and platform lead. Job: "replace a key on a schedule or after a scare, and make a
bad result stop counting, without breaking every honest result signed before."

keys/ring.json (public, in the repository, reviewed like any other change) lists every key with
the time it was in use; attest.verify_with_ring is the check. The private key never leaves the
VM's /etc/evalgo/. Rotating retires the old private key to /etc/evalgo/retired/ (root only) and
starts a new one; results signed with the old key while it was in use keep counting. Revoking a
key ends all its signatures; revoking a result ends that one.

Not yet (⛔ in the tracker): keys in an HSM or a cloud KMS, and a public transparency log (Rekor).
Official cosign releases leave PKCS#11 support out, and a local Rekor v2 needs its own build.
"""

import json
import shutil
import subprocess
import time
from pathlib import Path

from evalgo.agents import REPO

KEYS = REPO / "keys"
RING = KEYS / "ring.json"
PRIVATE = Path("/etc/evalgo")


def load(ring: Path = RING) -> dict:
    if ring.exists():
        return json.loads(ring.read_text())
    return {"keys": [{"id": "k1", "pub": "evalgo.pub", "from": 0, "until": None, "revoked_at": None}],
            "revoked_statements": []}


def save(data: dict, ring: Path = RING) -> None:
    tmp = ring.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    tmp.replace(ring)


def current(data: dict) -> dict:
    live = [k for k in data["keys"] if k.get("until") is None and k.get("revoked_at") is None]
    if len(live) != 1:
        raise SystemExit("the key ring must have exactly one key in use; fix keys/ring.json first")
    return live[0]


def rotate(ring: Path = RING, private: Path = PRIVATE, now: float | None = None) -> dict:
    """In the VM, as root: make a new key pair, retire the old private key, update the ring."""
    from evalgo.attest import COSIGN_IMAGE
    data, now = load(ring), now or time.time()
    live = [k for k in data["keys"] if k.get("until") is None and k.get("revoked_at") is None]
    if len(live) > 1:
        raise SystemExit("the key ring has more than one key in use; fix keys/ring.json first")
    old = live[0] if live else max(data["keys"], key=lambda k: k.get("from", 0))   # after a revoked key, too
    new_id = f"k{len(data['keys']) + 1}"
    work = private / f"new-{new_id}"
    work.mkdir(mode=0o700)
    r = subprocess.run(["docker", "run", "--rm", "--user", "0:0", "--network", "none", "-e", "COSIGN_PASSWORD=",
                        "-v", f"{work}:/k", "-w", "/k", COSIGN_IMAGE, "generate-key-pair"], capture_output=True, text=True)
    if r.returncode != 0:
        shutil.rmtree(work)
        raise SystemExit(f"key generation failed: {r.stderr.strip()[-300:]}")
    (private / "retired").mkdir(mode=0o700, exist_ok=True)
    shutil.move(str(private / "cosign.key"), str(private / "retired" / f"{old['id']}.key"))
    shutil.move(str(work / "cosign.key"), str(private / "cosign.key"))
    (private / "cosign.key").chmod(0o600)
    shutil.copy(work / "cosign.pub", ring.parent / f"evalgo-{new_id}.pub")
    shutil.rmtree(work)
    old["until"] = old.get("until") or now
    data["keys"].append({"id": new_id, "pub": f"evalgo-{new_id}.pub", "from": now, "until": None, "revoked_at": None})
    save(data, ring)
    return data


def revoke_key(key_id: str, ring: Path = RING, now: float | None = None) -> dict:
    data = load(ring)
    k = next((k for k in data["keys"] if k["id"] == key_id), None)
    if not k:
        raise SystemExit(f"there's no key {key_id!r} in the ring")
    k["revoked_at"] = now or time.time()
    save(data, ring)
    return data


def revoke_statement(sha256: str, ring: Path = RING) -> dict:
    import re
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise SystemExit("give the statement's SHA-256 (64 hex characters)")
    data = load(ring)
    if sha256 not in data.setdefault("revoked_statements", []):
        data["revoked_statements"].append(sha256)
    save(data, ring)
    return data
