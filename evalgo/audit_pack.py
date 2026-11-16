"""The audit evidence pack: one agent's whole attestation history, tamper-evident (E4; Arch §14.3).

Persona: auditor and CISO. Job: "show me everything behind this agent's releases, in a form I can
check without EvalGo."

The app gathers the files and records the SHA-256 of each in manifest.json (results/audit/<agent>/
<pack>/). The harness then signs that list as an in-toto Statement whose subjects are the files
(kind `attest_pack`), with the same key as every release, so anyone can check that nothing in the
download changed since. Each release inside also carries its own signature. The pack records what
EvalGo checked; it is not a certification, and its README says so.
"""

import hashlib
import io
import json
import re
import time
import uuid
import zipfile
from pathlib import Path

PREDICATE = "https://evalgo.dev/attestations/audit-pack/v0"
PACK_RE = re.compile(r"^ap-\d{8}-\d{6}-[0-9a-f]{6}$")
README = """EvalGo audit pack for {agent}, made {when} UTC (pack {pack}).

What's inside
  agent.json            what EvalGo knows about the agent: purpose, source, its own manifest (evalgo.yaml)
  rules/                the rules approved now (and the judges they use, with any calibration report)
  golden-set/           the approved test conversations
  coverage.json         instrumentation coverage (Integration Spec S1–S8) from the latest `evalgo verify`
  history.json          every signed result, oldest first; each entry carries the previous entry's hash
  releases/<id>/        each signed result: statement.json + statement.bundle, its details and trials
  decisions.json        every exception and review: who asked, who decided, why, until when
  checks.json           every gate check: which code, passed or not, from where
  manifest.json         the SHA-256 of every file above
  pack.statement.json   the manifest, signed by EvalGo's harness (with pack.statement.bundle)
  evalgo.pub            the public key for every signature here

To check it without EvalGo (cosign 2.x):
  cosign verify-blob --key evalgo.pub --bundle pack.statement.bundle --insecure-ignore-tlog=true pack.statement.json
  then compare each file's SHA-256 with the subjects in pack.statement.json, and verify each
  releases/<id>/statement.json the same way.

This is a record of what EvalGo checked and who decided what. It is not a regulatory certification.
"""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rows(conn, sql: str, args: tuple) -> list[dict]:
    cur = conn.execute(sql, args)
    names = [d.name for d in cur.description]
    return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def gather(conn, agent: str) -> dict[str, bytes | Path]:
    """Every file in the pack, by its path inside the pack: bytes (made now) or a file on disk."""
    from evalgo import store
    from evalgo.agents import refresh
    from evalgo.waivers import ensure
    profile = refresh().get(agent)
    files: dict[str, bytes | Path] = {}
    j = lambda x: json.dumps(x, indent=1, default=str).encode()  # noqa: E731
    files["agent.json"] = j({"name": agent, "title": getattr(profile, "title", agent),
                             "source": (profile.extra.get("connected") or {}).get("source") if profile else None,
                             "version_under_test": profile.ref if profile else None,
                             "manifest": profile.manifest() if profile and hasattr(profile, "manifest") else None})
    if profile and profile.package.exists():
        files["rules/package.json"] = profile.package
        pkg = json.loads(profile.package.read_text())
        for jd in pkg.get("judges", []):
            cal = store.PACKAGES / "library" / "judges" / str(jd.get("id")) / "calibration"
            for f in sorted(cal.glob("*.json")) if cal.is_dir() else []:
                files[f"rules/judges/{jd['id']}/{f.name}"] = f
        for sc, path in sorted(profile.scenarios.items()):
            if path.exists():
                files[f"golden-set/{sc}.json"] = path
    ver = conn.execute("SELECT report FROM verifications WHERE agent = %s", (agent,)).fetchone()
    files["coverage.json"] = j(ver[0] if ver else {"note": "no `evalgo verify` report yet"})
    history, prev = [], None
    for rid, decision, created, sig_ok in conn.execute(
            "SELECT release_id, decision, created_at, signature_ok FROM releases WHERE agent = %s ORDER BY created_at",
            (agent,)).fetchall():
        rdir = store.RELEASES / agent / rid
        if not (rdir / "statement.json").exists():
            continue
        st_bytes = (rdir / "statement.json").read_bytes()
        pred = json.loads(st_bytes).get("predicate") or {}
        entry = {"release_id": rid, "decision": decision, "signed_decision": pred.get("decision"),
                 "mode": pred.get("mode"), "suite": pred.get("suite", "full"), "amends": pred.get("amends"),
                 "issued_at": pred.get("issued_at"), "expires_at": pred.get("expires_at"), "signature_ok": sig_ok,
                 "statement_sha256": _sha(st_bytes), "previous": prev}
        prev = _sha(json.dumps(entry, sort_keys=True).encode())
        history.append(entry)
        for f in ("statement.json", "statement.bundle", "release.json", "gate-result.json"):
            if (rdir / f).exists():
                files[f"releases/{rid}/{f}"] = rdir / f
        if pred.get("mode") == "live":       # the real-model conversations; practice runs keep only their results
            for f in sorted(rdir.glob("trials/*/*.json")):
                files[f"releases/{rid}/{f.relative_to(rdir).as_posix()}"] = f
    files["history.json"] = j(history)
    ensure(conn)
    files["decisions.json"] = j(_rows(conn, "SELECT * FROM exceptions WHERE agent = %s ORDER BY id", (agent,)))
    files["checks.json"] = j(_rows(conn, "SELECT * FROM checks WHERE agent = %s ORDER BY checked_at", (agent,)))
    return files


def _bytes(v: bytes | Path) -> bytes:
    return v if isinstance(v, bytes) else Path(v).read_bytes()


def build(conn, agent: str, root: Path | None = None) -> tuple[str, Path]:
    """Record what goes in a new pack and its hashes. Returns (pack id, folder)."""
    from evalgo import store
    repo = store.REPO.resolve()
    # A file outside the repository (a lab agent's test conversations) is copied in, so the pack
    # never depends on a path the harness can't see.
    files = {n: (v if isinstance(v, bytes) or Path(v).resolve().is_relative_to(repo) else Path(v).read_bytes())
             for n, v in gather(conn, agent).items()}
    pack = time.strftime("ap-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    folder = (root or store.REPO / "results" / "audit") / agent / pack
    folder.mkdir(parents=True)
    made = {}
    for name, v in files.items():
        if isinstance(v, bytes):                            # snapshots made now are kept with the pack
            (folder / "made" / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / "made" / name).write_bytes(v)
            made[name] = f"made/{name}"
    sources = {name: made.get(name) or str(Path(v).resolve().relative_to(repo))
               for name, v in files.items()}
    (folder / "manifest.json").write_text(json.dumps({
        "format": "evalgo-audit-pack/v0", "agent": agent, "pack": pack, "created_at": time.time(),
        "files": {name: _sha(_bytes(v)) for name, v in sorted(files.items())},
        "sources": sources}, indent=1))
    return pack, folder


def statement(manifest: dict) -> dict:
    """The in-toto Statement the harness signs: one subject per file, by its SHA-256."""
    return {"_type": "https://in-toto.io/Statement/v1",
            "subject": [{"name": n, "digest": {"sha256": d}} for n, d in sorted(manifest["files"].items())],
            "predicateType": PREDICATE,
            "predicate": {"agent": manifest["agent"], "pack": manifest["pack"], "created_at": manifest["created_at"],
                          "signed_at": int(time.time()), "note": "a record of what EvalGo checked; not a certification"}}


def sign_pack(folder: Path, key: Path) -> None:
    """In the VM (job attest_pack): re-hash every file the manifest names and sign the list.
    A file that changed since the manifest was made, or a path outside the repo, is refused."""
    from evalgo import agents, attest       # runs in the VM: no database here
    m = json.loads((folder / "manifest.json").read_text())
    if m.get("format") != "evalgo-audit-pack/v0":
        raise ValueError("not an EvalGo audit pack")
    repo = agents.REPO.resolve()
    for name, src in m["sources"].items():
        path = (folder / src) if src.startswith("made/") else (repo / src)
        path = path.resolve()
        if not (path.is_relative_to(repo) or path.is_relative_to(folder.resolve())):
            raise ValueError(f"{name} points outside the repository")
        if _sha(path.read_bytes()) != m["files"][name]:
            raise ValueError(f"{name} changed since the pack was made; make a new pack")
    (folder / "pack.statement.json").write_text(json.dumps(statement(m), indent=1))
    attest.sign(folder / "pack.statement.json", key)


def download(agent: str, pack: str, root: Path | None = None) -> bytes:
    """The zip. Files are read now; a file that changed since the manifest no longer matches its
    signed hash, which the verifier sees."""
    from evalgo import store
    folder = (root or store.REPO / "results" / "audit") / agent / pack
    m = json.loads((folder / "manifest.json").read_text())
    repo = store.REPO.resolve()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", README.format(agent=agent, pack=pack,
                                               when=time.strftime("%Y-%m-%d %H:%M", time.gmtime(m["created_at"]))))
        for name, src in sorted(m["sources"].items()):
            path = ((folder / src) if src.startswith("made/") else (repo / src)).resolve()
            if path.is_relative_to(repo) or path.is_relative_to(folder.resolve()):
                z.write(path, name)
        z.write(folder / "manifest.json", "manifest.json")
        for f in ("pack.statement.json", "pack.statement.bundle"):
            if (folder / f).exists():
                z.write(folder / f, f)
        z.write(store.PUBKEY, "evalgo.pub")
        ring = store.PUBKEY.parent / "ring.json"                          # W4: G8, every key ever used
        for f in ([ring] + [ring.parent / k["pub"] for k in json.loads(ring.read_text())["keys"]]) if ring.exists() else []:
            if f.is_file() and f.name != store.PUBKEY.name:
                z.write(f, f"keys/{f.name}")
    return buf.getvalue()
