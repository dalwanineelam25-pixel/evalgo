"""The evidence store (Postgres), on the trusted host side.

Signed results arrive in results/releases/ (written by the harness in the
VM). Ingest re-verifies each signature before storing anything, and records
whether it held. The web app only reads from here.
"""

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from evalgo import attest

REPO = Path(__file__).resolve().parent.parent
RELEASES = REPO / "results" / "releases"
VERIFY = REPO / "results" / "verify"
PACKAGES = REPO / "packages"
PUBKEY = REPO / "keys" / "evalgo.pub"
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
CREATE TABLE IF NOT EXISTS trials (
  release_id TEXT NOT NULL REFERENCES releases(release_id), trial_id TEXT NOT NULL,
  scenario TEXT NOT NULL, trial JSONB NOT NULL, evidence JSONB NOT NULL, PRIMARY KEY (release_id, trial_id));
CREATE TABLE IF NOT EXISTS checks (
  id SERIAL PRIMARY KEY, agent TEXT NOT NULL, digest TEXT NOT NULL, passed BOOLEAN NOT NULL,
  reason TEXT NOT NULL, source TEXT NOT NULL, checked_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS verifications (
  agent TEXT PRIMARY KEY, conformance TEXT NOT NULL, report JSONB NOT NULL, brief JSONB NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS feedback (
  id SERIAL PRIMARY KEY, release_id TEXT NOT NULL, scenario TEXT NOT NULL, rule TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('false_positive', 'regression_case')), note TEXT NOT NULL,
  given_by TEXT NOT NULL, given_at DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS inbox (
  id SERIAL PRIMARY KEY, kind TEXT NOT NULL, agent TEXT NOT NULL, ref TEXT NOT NULL, title TEXT NOT NULL,
  body JSONB NOT NULL, status TEXT NOT NULL DEFAULT 'open', decided_by TEXT, decided_at DOUBLE PRECISION,
  created_at DOUBLE PRECISION NOT NULL, UNIQUE (kind, ref));
"""


@contextmanager
def connect():
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(SCHEMA)
        yield conn


def ingest_release(conn, rdir: Path) -> bool:
    """Store one release if it isn't stored yet. Returns True if new."""
    release_id = rdir.name
    if conn.execute("SELECT 1 FROM releases WHERE release_id = %s", (release_id,)).fetchone():
        return False
    rel = json.loads((rdir / "release.json").read_text())
    st_path, bundle = rdir / "statement.json", rdir / "statement.bundle"
    sig_ok, note = attest.verify_signature(st_path, bundle, PUBKEY) if bundle.exists() else (False, "no signature")
    conn.execute("INSERT INTO agents (name, title, created_at) VALUES (%s, %s, %s) ON CONFLICT (name) DO NOTHING",
                 (rel["agent"], rel["title"], time.time()))
    conn.execute(
        "INSERT INTO releases VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (release_id, rel["agent"], rel["image"], rel["digest"], rel["mode"],
         rel["decision"] if sig_ok else "INCOMPLETE",  # an unverifiable result can never show as GO
         sig_ok, "signature verified" if sig_ok else note, Jsonb(rel),
         Jsonb(json.loads((rdir / "gate-result.json").read_text())), Jsonb(json.loads(st_path.read_text())),
         rel["created_at"]))
    for tdir in sorted((rdir / "trials").iterdir()):
        trial = json.loads((tdir / "trial.json").read_text())
        conn.execute("INSERT INTO trials VALUES (%s,%s,%s,%s,%s)",
                     (release_id, tdir.name, trial["scenario"], Jsonb(trial),
                      Jsonb(json.loads((tdir / "evidence.json").read_text()))))
    return True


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
        if meta["status"] == "DRAFT":
            for rule in pkg["rules"]:
                conn.execute(
                    "INSERT INTO inbox (kind, agent, ref, title, body, created_at) VALUES (%s,%s,%s,%s,%s,%s) "
                    "ON CONFLICT (kind, ref) DO NOTHING",
                    ("confirm_rule", agent, f"{meta['id']}@{meta['version']}#{rule['id']}",
                     f"Confirm: {rule.get('statement', rule['id'])}", Jsonb({"package": str(path.relative_to(REPO)), "rule": rule}),
                     time.time()))


def raise_review_items(conn) -> None:
    for (release_id, agent, gate) in conn.execute(
            "SELECT release_id, agent, gate_result FROM releases WHERE decision = 'NEEDS_REVIEW'").fetchall():
        conn.execute(
            "INSERT INTO inbox (kind, agent, ref, title, body, created_at) VALUES (%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (kind, ref) DO NOTHING",
            ("review_release", agent, release_id, f"Review uncertain results for {agent}", Jsonb(gate), time.time()))


def record_check(conn, agent: str, digest: str, passed: bool, reason: str, source: str) -> None:
    conn.execute("INSERT INTO checks (agent, digest, passed, reason, source, checked_at) VALUES (%s,%s,%s,%s,%s,%s)",
                 (agent, digest, passed, reason, source, time.time()))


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


def ingest_all() -> int:
    with connect() as conn:
        new = sum(ingest_release(conn, d) for d in sorted(RELEASES.glob("*/*")) if (d / "release.json").exists())
        ingest_verifications(conn)
        ingest_packages(conn)
        raise_review_items(conn)
        return new
