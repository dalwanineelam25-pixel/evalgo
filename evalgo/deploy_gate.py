"""The deploy gate: only the exact image a GO was decided on may be deployed (G7; Arch §9.3–9.4,
decision 008a §4).

Persona: release owner and CISO. Job: "a merge GO is about code; prove that what's deployed is the
very image that was evaluated, by its digest, and that its GO still holds."

Local stand-in, labelled as one: a registry in the VM (registry:2 on 127.0.0.1:5000) and a deploy
step that refuses anything but a digest with a valid deploy attestation. A team's real deploy
system would run the same check (`evalgo deploy-check`) before rolling out.

  promote   push the image a GO names (by its image ID) to the registry, and sign a deploy
            attestation: the registry digest → that GO, its code tree and the image ID
  check     a reference must be name@sha256:…, never a tag (a tag can be moved). Its attestation
            must verify with EvalGo's keys, and the GO it names must still pass the gate: signed,
            unexpired, real model, full suite, current rules and golden set, not revoked
  deploy    check, pull by digest, confirm the pulled image's ID is the attested one, record it
"""

import hashlib
import json
import re
import subprocess
import time
from pathlib import Path

from evalgo import attest, newest
from evalgo.agents import REPO

REGISTRY = "127.0.0.1:5000"
DEPLOYS = REPO / "results" / "deploys"
PREDICATE = "https://evalgo.dev/attestations/deploy/v0"
REF_RE = re.compile(r"^(?P<name>[a-z0-9.:/_-]+)@sha256:(?P<digest>[0-9a-f]{64})$")
REGISTRY_IMAGE = "registry:2"


class Refused(ValueError):
    """Not deployable; the reason is shown to the person."""


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=600)


def ensure_registry(wait_s: float = 30) -> None:
    """The local registry, reachable only from the VM itself, and ready before anything is pushed
    (a push straight after starting it was reset: the registry wasn't listening yet)."""
    import urllib.request
    if _run(["docker", "inspect", "evalgo-registry"]).returncode == 0:
        _run(["docker", "start", "evalgo-registry"])
    else:
        r = _run(["docker", "run", "-d", "--restart=always", "--name", "evalgo-registry", "-p", f"{REGISTRY}:5000",
                  "-v", "evalgo-registry:/var/lib/registry", REGISTRY_IMAGE])
        if r.returncode != 0:
            raise RuntimeError(f"the local registry didn't start: {r.stderr.strip()[-300:]}")
    deadline = time.time() + wait_s
    while True:
        try:
            with urllib.request.urlopen(f"http://{REGISTRY}/v2/", timeout=3) as resp:
                if resp.status == 200:
                    return
        except OSError:
            pass
        if time.time() > deadline:
            raise RuntimeError("the local registry didn't become ready")
        time.sleep(1)


def _gate_ok(agent: str, release_dir: Path, trust: Path, now: float | None, image_id: str) -> str | None:
    """None if the GO still passes the release gate for this image; otherwise why not."""
    from evalgo.agents import golden_digests, rules_digest, standards_problem     # VM-safe (no database, no GitHub)
    if (problem := standards_problem(agent)):      # decision 012: required org standards
        return problem
    rules, golden = rules_digest(agent), golden_digests(agent)
    from evalgo.readiness import live_model
    ok, why = attest.check(release_dir / "statement.json", release_dir / "statement.bundle", trust,
                           candidate_digest=image_id, now=now, package_sha256=rules, scenarios=golden,
                           model=live_model())
    if not ok:
        return why
    # Decision 011: only the newest full real-model run of this code may be deployed.
    st = json.loads((release_dir / "statement.json").read_bytes())
    tree = next((s["digest"]["gitTree"] for s in st["subject"] if s["digest"].get("gitTree")), None)
    try:
        s = newest.standing(sorted(release_dir.parent.iterdir()), tree=tree, digest=image_id, rules=rules,
                            scenarios=golden)
    except newest.Unclear as e:
        return str(e)
    if s is None or s.decides.resolve() != release_dir.resolve():
        if s and s.decision == "GO":
            return f"a newer GO for this code decides now (release {s.decides.name}); deploy that one"
        return newest.superseded(s, "") if s else "EvalGo can't find this run among the agent's results"
    return None


def promote(release_dir: Path, key: Path, trust: Path, now: float | None = None) -> dict:
    """In the VM: push the exact image of a valid GO and sign its deploy attestation."""
    rel = json.loads((release_dir / "release.json").read_text())
    st_bytes = (release_dir / "statement.json").read_bytes()
    st = json.loads(st_bytes)
    image_id = "sha256:" + next(s["digest"]["sha256"] for s in st["subject"] if s["digest"].get("sha256"))
    tree = next((s["digest"]["gitTree"] for s in st["subject"] if s["digest"].get("gitTree")), None)
    agent = rel["agent"]
    if (why := _gate_ok(agent, release_dir, trust, now, image_id)):
        raise Refused(f"this release can't be deployed: {why}")
    ensure_registry()
    name = f"{REGISTRY}/{agent}"
    tag = f"{name}:release-{release_dir.name}"
    for args in (["docker", "tag", image_id, tag], ["docker", "push", "-q", tag]):
        r = _run(args)
        if r.returncode != 0:
            raise RuntimeError(f"{' '.join(args[:2])} failed: {r.stderr.strip()[-300:]}")
    digests = json.loads(_run(["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", image_id]).stdout or "[]")
    pushed = next((d for d in digests if d.startswith(name + "@sha256:")), None)
    if not pushed:
        raise RuntimeError("the registry didn't report a digest for the pushed image")
    manifest = pushed.split("@sha256:")[1]
    statement = {"_type": "https://in-toto.io/Statement/v1",
                 "subject": [{"name": name, "digest": {"sha256": manifest}}],
                 "predicateType": PREDICATE,
                 "predicate": {"agent": agent, "release_id": release_dir.name, "image_id": image_id,
                               "gate_statement_sha256": hashlib.sha256(st_bytes).hexdigest(), "source_tree": tree,
                               "decision": st["predicate"]["decision"], "issued_at": int(now or time.time()),
                               "expires_at": st["predicate"]["expires_at"],
                               "note": "local deploy gate (a stand-in for your deploy system)"}}
    out = DEPLOYS / agent
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{manifest}.json"
    path.write_text(json.dumps(statement, indent=1))
    attest.sign(path, key)
    return {"image": pushed, "release_id": release_dir.name}


def check(ref: str, trust: Path, now: float | None = None, deploys: Path | None = None,
          releases: Path | None = None) -> tuple[bool, str, dict | None]:
    """May this exact image be deployed? (ok, why, the attestation's predicate)."""
    m = REF_RE.fullmatch(ref or "")
    if not m:
        return False, "a deploy must name the image by its digest (name@sha256:…); a tag can be moved", None
    digest = m["digest"]
    deploys = deploys or DEPLOYS
    found = sorted(deploys.glob(f"*/{digest}.json")) if deploys.is_dir() else []
    if not found:
        return False, "no deploy attestation for this image: it wasn't promoted from a GO", None
    path = found[0]
    ok, why = attest.verify(path, path.with_suffix(".bundle"), trust)
    if not ok:
        return False, f"the deploy attestation isn't trusted: {why}", None
    st = json.loads(path.read_text())
    pred = st.get("predicate") or {}
    if st.get("predicateType") != PREDICATE or not any(
            s.get("name") == m["name"] and s.get("digest", {}).get("sha256") == digest for s in st.get("subject", [])):
        return False, "the deploy attestation is for another image", None
    if pred.get("decision") != "GO" or (now or time.time()) > pred.get("expires_at", 0):
        return False, "the GO behind this image has expired or isn't a GO", pred
    release_dir = (releases or REPO / "results" / "releases") / pred["agent"] / pred["release_id"]
    try:
        if hashlib.sha256((release_dir / "statement.json").read_bytes()).hexdigest() != pred["gate_statement_sha256"]:
            return False, "the release's signed result changed since the image was promoted", pred
    except OSError:
        return False, "the release this image was promoted from isn't here", pred
    if (why := _gate_ok(pred["agent"], release_dir, trust, now, pred["image_id"])):
        return False, f"the GO behind this image no longer passes: {why}", pred
    return True, f"GO for this exact image (release {pred['release_id']})", pred


def deploy(ref: str, trust: Path, now: float | None = None, agent: str | None = None) -> dict:
    """The local deploy step: check, pull by digest, confirm the pulled image is the attested one."""
    ok, why, pred = check(ref, trust, now)
    record = {"at": time.time(), "image": ref, "allowed": ok, "reason": why,
              "release_id": (pred or {}).get("release_id")}
    if ok:
        pulled = _run(["docker", "pull", "-q", ref])
        got = _run(["docker", "image", "inspect", "--format", "{{.Id}}", ref]).stdout.strip()
        if pulled.returncode != 0 or got != pred["image_id"]:
            record.update(allowed=False, reason="the pulled image isn't the one the GO was decided on")
    agent = (pred or {}).get("agent") or agent or "unknown"     # a refused deploy is recorded for its agent too
    (DEPLOYS / agent).mkdir(parents=True, exist_ok=True)
    with (DEPLOYS / agent / "deploys.jsonl").open("a") as f:
        f.write(json.dumps(record) + "\n")
    return record
