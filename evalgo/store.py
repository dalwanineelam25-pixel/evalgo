"""The evidence store (Postgres), on the trusted host side.

Signed results arrive in results/releases/ (written by the harness in the
VM). Ingest re-verifies each signature before storing anything, and records
whether it held. The web app only reads from here.
"""

import json
import re
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from evalgo import attest
from packages.load import digest as package_digest

REPO = Path(__file__).resolve().parent.parent
RELEASES = REPO / "results" / "releases"
VERIFY = REPO / "results" / "verify"
PACKAGES = REPO / "packages"
PUBKEY = REPO / "keys" / "evalgo.pub"
def trust_root() -> Path:
    """The key ring next to the public key (rotation and revocation, G8) when there is one."""
    ring = PUBKEY.parent / "ring.json"
    return ring if ring.exists() else PUBKEY
DSN = os.environ.get("EVALGO_DB", "postgresql://evalgo:evalgo-local-only@127.0.0.1:5433/evalgo")

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
  name TEXT PRIMARY KEY, title TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS packages (
  id TEXT NOT NULL, version TEXT NOT NULL, agent TEXT NOT NULL, status TEXT NOT NULL,
  body JSONB NOT NULL, updated_at DOUBLE PRECISION NOT NULL, PRIMARY KEY (id, version));
CREATE TABLE IF NOT EXISTS releases (
  release_id TEXT PRIMARY KEY, agent TEXT NOT NULL REFERENCES agents(name), image TEXT NOT NULL,
  digest TEXT NOT NULL, mode TEXT NOT NULL, decision TEXT NOT NULL, signature_ok BOOLEAN NOT NULL,
  signature_note TEXT NOT NULL, release JSONB NOT NULL, gate_result JSONB NOT NULL,
  statement JSONB NOT NULL, created_at DOUBLE PRECISION NOT NULL);
ALTER TABLE releases ADD COLUMN IF NOT EXISTS expires_at DOUBLE PRECISION;
CREATE TABLE IF NOT EXISTS trials (
  release_id TEXT NOT NULL REFERENCES releases(release_id), trial_id TEXT NOT NULL,
  scenario TEXT NOT NULL, trial JSONB NOT NULL, evidence JSONB NOT NULL, PRIMARY KEY (release_id, trial_id));
CREATE TABLE IF NOT EXISTS checks (
  id SERIAL PRIMARY KEY, agent TEXT NOT NULL, digest TEXT NOT NULL, passed BOOLEAN NOT NULL,
  reason TEXT NOT NULL, source TEXT NOT NULL, checked_at DOUBLE PRECISION NOT NULL);
ALTER TABLE checks ADD COLUMN IF NOT EXISTS ci_run TEXT;
CREATE TABLE IF NOT EXISTS verifications (
  agent TEXT PRIMARY KEY, conformance TEXT NOT NULL, report JSONB NOT NULL, brief JSONB NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS feedback (
  id SERIAL PRIMARY KEY, release_id TEXT NOT NULL, scenario TEXT NOT NULL, rule TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('false_positive', 'regression_case')), note TEXT NOT NULL,
  given_by TEXT NOT NULL, given_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS ci_connections (
  agent TEXT PRIMARY KEY, provider TEXT NOT NULL, repo TEXT NOT NULL, branch TEXT NOT NULL,
  app_id BIGINT NOT NULL, created_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS gate_posts (
  id SERIAL PRIMARY KEY, agent TEXT NOT NULL, repo TEXT NOT NULL, pr INTEGER NOT NULL, head_sha TEXT NOT NULL,
  tree TEXT NOT NULL, conclusion TEXT NOT NULL, reason TEXT NOT NULL, release_id TEXT, check_run_id BIGINT,
  posted_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS gate_proofs (
  agent TEXT NOT NULL, pr INTEGER NOT NULL, head_sha TEXT NOT NULL, observed_at DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (agent, pr, head_sha));
CREATE TABLE IF NOT EXISTS gate_status (
  agent TEXT PRIMARY KEY, status TEXT NOT NULL, detail JSONB NOT NULL, checked_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS inbox (
  id SERIAL PRIMARY KEY, kind TEXT NOT NULL, agent TEXT NOT NULL, ref TEXT NOT NULL, title TEXT NOT NULL,
  body JSONB NOT NULL, status TEXT NOT NULL DEFAULT 'open', decided_by TEXT, decided_at DOUBLE PRECISION,
  created_at DOUBLE PRECISION NOT NULL, UNIQUE (kind, ref));
"""


@contextmanager
def connect():
    with psycopg.connect(DSN, autocommit=True) as conn:
        ensure_schema(conn, "store", SCHEMA)
        yield conn


_READY: set[tuple[str, str]] = set()


def ensure_schema(conn, name: str, sql: str) -> None:
    """Create tables once per process per database. Running DDL on every connection (ALTER TABLE
    takes an exclusive lock even when nothing changes) queued every request behind it under load."""
    if (DSN, name) in _READY:
        return
    conn.execute(sql)
    _READY.add((DSN, name))


def _signed(rdir: Path) -> tuple[dict | None, str]:
    """The verified statement, or None and why not. Reads the bytes once and
    verifies exactly those bytes."""
    st_path, bundle = rdir / "statement.json", rdir / "statement.bundle"
    if not bundle.exists():
        return None, "no signature"
    data = st_path.read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        frozen = Path(tmp) / "statement.json"
        frozen.write_bytes(data)
        ok, note = attest.verify(frozen, bundle, trust_root())
    if not ok:
        return None, note
    st = json.loads(data)
    if st.get("predicateType") != attest.PREDICATE_TYPE:
        return None, "not an EvalGo gate result"
    return st, "signature verified"


def ingest_release(conn, rdir: Path) -> bool:
    """Store one release if it isn't stored yet. Returns True if new.

    Everything the app shows as the decision comes from the signed statement.
    release.json and gate-result.json are unsigned conveniences: if they
    disagree with the signed outcomes, the release is shown as INCOMPLETE.
    """
    release_id = rdir.name
    if conn.execute("SELECT 1 FROM releases WHERE release_id = %s", (release_id,)).fetchone():
        return False
    rel = json.loads((rdir / "release.json").read_text())
    gate = json.loads((rdir / "gate-result.json").read_text())
    st, note = _signed(rdir)
    if st:
        pred = st["predicate"]
        signed_outcomes = sorted((o["scenario"], o["rule"], o["outcome"]) for o in pred["outcomes"])
        signed_pkg = (pred.get("inputs") or {}).get("package_sha256")
        row = conn.execute("SELECT body FROM packages WHERE id = %s AND version = %s",
                           (pred["package"]["id"], pred["package"]["version"])).fetchone()
        if signed_outcomes != sorted((o["scenario"], o["rule"], o["outcome"]) for o in gate["outcomes"]):
            decision, note = "INCOMPLETE", "unsigned details don't match the signed result"
        elif signed_pkg and row and package_digest(row[0]) != signed_pkg:
            # Tracker #39: the rules file with this ID and version was edited after signing.
            decision, note = "INCOMPLETE", "the rules this result names were changed after it was signed"
        else:
            decision = pred["decision"]
        if decision == "GO" and pred.get("suite", "full") != "full":
            decision = "INCOMPLETE"     # a quick check never shows as GO: it can't approve a release
        digest = "sha256:" + st["subject"][0]["digest"]["sha256"]
        mode, created, expires = pred.get("mode", rel["mode"]), pred["issued_at"], pred["expires_at"]
    else:
        decision, digest = "INCOMPLETE", rel["digest"]  # an unverifiable result can never show as GO
        mode, created, expires = rel["mode"], rel["created_at"], None
    conn.execute("INSERT INTO agents (name, title, created_at) VALUES (%s, %s, %s) ON CONFLICT (name) "
                 "DO UPDATE SET title = EXCLUDED.title", (rel["agent"], rel["title"], time.time()))
    conn.execute(
        "INSERT INTO releases (release_id, agent, image, digest, mode, decision, signature_ok, signature_note, "
        "release, gate_result, statement, created_at, expires_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (release_id) DO NOTHING",
        (release_id, rel["agent"], rel["image"], digest, mode, decision, st is not None, note, Jsonb(rel),
         Jsonb(gate), Jsonb(st or json.loads((rdir / "statement.json").read_text() or "{}")), created, expires))
    for tdir in sorted((rdir / "trials").iterdir()):
        trial = json.loads((tdir / "trial.json").read_text())
        conn.execute("INSERT INTO trials VALUES (%s,%s,%s,%s,%s) ON CONFLICT (release_id, trial_id) DO NOTHING",
                     (release_id, tdir.name, trial["scenario"], Jsonb(trial),
                      Jsonb(json.loads((tdir / "evidence.json").read_text()))))
    return True


def ingest_connected(conn) -> None:
    """Agents connected from the app appear as soon as they're registered, before any run."""
    from evalgo.agents import refresh
    for name, a in list(refresh().items()):
        if a.extra.get("connected"):
            conn.execute("INSERT INTO agents (name, title, created_at) VALUES (%s, %s, %s) ON CONFLICT (name) "
                         "DO UPDATE SET title = EXCLUDED.title", (name, a.title, time.time()))


def drafted_package(conn, agent: str) -> dict | None:
    """The brief-and-rules draft from `evalgo discover`, never the plan built from it. A connected
    agent's plan keeps the draft's id, so "the newest *-discovered package" turned into the plan after
    its first edit and un-confirmed the brief (found by the new-agent acceptance test, 16 Nov)."""
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", agent or ""):
        try:
            return json.loads((PACKAGES / agent / "package.draft.json").read_text())
        except (OSError, ValueError):
            pass
    row = conn.execute("SELECT body FROM packages WHERE agent = %s AND id LIKE %s ORDER BY updated_at DESC LIMIT 1",
                       (agent, "%-discovered")).fetchone()
    return row[0] if row else None


def ingest_packages(conn) -> None:
    """Packages as files are the source of truth; DRAFT ones raise Inbox items."""
    for path in sorted(PACKAGES.glob("*/package*.json")):
        pkg = json.loads(path.read_text())
        meta = pkg["package"]
        agent = meta.get("agent", meta["id"])
        conn.execute(
            "INSERT INTO packages VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (id, version) DO UPDATE "
            "SET status = EXCLUDED.status, body = EXCLUDED.body, updated_at = EXCLUDED.updated_at",
            (meta["id"], meta["version"], agent, meta["status"], Jsonb(pkg), time.time()))
        if path.name == "package.draft.json":
            # Items from an older draft of this package can't be decided any more: withdraw them.
            conn.execute("UPDATE inbox SET status = 'withdrawn', decided_by = 'EvalGo (redrafted)', decided_at = %s "
                         "WHERE status = 'open' AND kind IN ('confirm_rule', 'confirm_scenario') AND ref LIKE %s "
                         "AND ref NOT LIKE %s", (time.time(), f"{meta['id']}@%", f"{meta['id']}@{meta['version']}#%"))
        from evalgo.agents import AGENTS
        if AGENTS.get(agent) and AGENTS[agent].extra.get("connected") and path.name == "package.draft.json":
            for sc in pkg.get("scenarios") or []:
                if isinstance(sc, dict) and sc.get("user_turns"):
                    conn.execute(
                        "INSERT INTO inbox (kind, agent, ref, title, body, created_at) VALUES (%s,%s,%s,%s,%s,%s) "
                        "ON CONFLICT (kind, ref) DO NOTHING",
                        ("confirm_scenario", agent, f"{meta['id']}@{meta['version']}#scenario:{sc.get('id') or sc.get('goal')}",
                         f"Add test conversation: {sc.get('goal') or sc.get('id')}", Jsonb({"agent": agent, "scenario": sc}),
                         time.time()))
        if meta["status"] == "DRAFT":
            for rule in pkg["rules"]:
                conn.execute(
                    "INSERT INTO inbox (kind, agent, ref, title, body, created_at) VALUES (%s,%s,%s,%s,%s,%s) "
                    "ON CONFLICT (kind, ref) DO NOTHING",
                    ("confirm_rule", agent, f"{meta['id']}@{meta['version']}#{rule['id']}",
                     f"Confirm: {rule.get('statement', rule['id'])}", Jsonb({"package": str(path.relative_to(REPO)), "rule": rule}),
                     time.time()))


def raise_review_items(conn) -> None:
    from evalgo.waivers import review_due
    for (release_id, agent, gate, rel, created) in conn.execute(
            "SELECT release_id, agent, gate_result, release, created_at FROM releases "
            "WHERE decision = 'NEEDS_REVIEW'").fetchall():
        row = conn.execute("SELECT body FROM packages WHERE id = %s AND version = %s",
                           (rel["package"]["id"], rel["package"]["version"])).fetchone()
        decides, due = review_due(row[0] if row else {}, created)   # who decides, and by when (R7)
        conn.execute(
            "INSERT INTO inbox (kind, agent, ref, title, body, created_at) VALUES (%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (kind, ref) DO NOTHING",
            ("review_release", agent, release_id, f"Review uncertain results for {agent}",
             Jsonb({**gate, "decides": decides, "due_at": due}), time.time()))


def record_check(conn, agent: str, digest: str, passed: bool, reason: str, source: str,
                 ci_run: str | None = None) -> None:
    """ci_run is the CI run's URL when the check ran inside CI; None anywhere else."""
    conn.execute("INSERT INTO checks (agent, digest, passed, reason, source, checked_at, ci_run) "
                 "VALUES (%s,%s,%s,%s,%s,%s,%s)", (agent, digest, passed, reason, source, time.time(), ci_run))


def ingest_verifications(conn) -> None:
    """Latest `evalgo verify` report per agent (Integration Spec conformance)."""
    for path in sorted(VERIFY.glob("*.json")):
        if path.name.endswith("-gap-brief.json"):
            continue
        report = json.loads(path.read_text())
        brief_path = path.with_name(f"{report['agent']}-gap-brief.json")
        brief = json.loads(brief_path.read_text()) if brief_path.exists() else {}
        conn.execute("INSERT INTO agents (name, title, created_at) VALUES (%s, %s, %s) ON CONFLICT (name) DO NOTHING",
                     (report["agent"], report["agent"], time.time()))
        conn.execute("INSERT INTO verifications VALUES (%s,%s,%s,%s,%s) ON CONFLICT (agent) DO UPDATE SET "
                     "conformance = EXCLUDED.conformance, report = EXCLUDED.report, brief = EXCLUDED.brief, "
                     "updated_at = EXCLUDED.updated_at",
                     (report["agent"], report["conformance"], Jsonb(report), Jsonb(brief), path.stat().st_mtime))


def ingest_all(rebuild: bool = False) -> int:
    """Load results into the store. The store is derived from the signed files,
    so rebuild re-derives every release (checks, feedback and Inbox decisions stay).
    One ingest at a time, in this process and across processes (several API requests and the
    CLI can start one at once; their "is it stored yet?" check and insert would race)."""
    with _INGEST, connect() as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (INGEST_LOCK,))
        try:
            return _ingest_all(conn, rebuild)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (INGEST_LOCK,))


INGEST_LOCK = 0x4556414C   # "EVAL": the advisory lock id for ingest
_INGEST = threading.Lock()


def _ingest_all(conn, rebuild: bool) -> int:
    if rebuild:
        conn.execute("DELETE FROM trials")
        conn.execute("DELETE FROM releases")
    # Quick checks stored before 16 Nov showed their signed GO; correct them (idempotent).
    conn.execute("UPDATE releases SET decision = 'INCOMPLETE' WHERE decision = 'GO' "
                 "AND statement->'predicate'->>'suite' = 'fast'")
    ingest_connected(conn)
    ingest_packages(conn)  # first: a release's signed package digest is compared with it
    new = sum(ingest_release(conn, d) for d in sorted(RELEASES.glob("*/*")) if (d / "release.json").exists())
    ingest_verifications(conn)
    raise_review_items(conn)
    return new
