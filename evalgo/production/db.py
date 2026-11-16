"""Production tables, kept in this module and created on first use (tracker rule 1).

Spans arrive from the intake; a conversation is the unit EvalGo scores (gen_ai.conversation.id,
else session.id, else the trace). Results are per conversation and check.
"""

from contextlib import contextmanager
from pathlib import Path

from evalgo import store
from evalgo.production import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS prod_keys (
  id TEXT PRIMARY KEY, agent TEXT NOT NULL, environment TEXT NOT NULL CHECK (environment IN ('simulated', 'production')),
  key_sha256 TEXT NOT NULL UNIQUE, label TEXT NOT NULL, created_by TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL,
  revoked_at DOUBLE PRECISION, last_used_at DOUBLE PRECISION);
CREATE TABLE IF NOT EXISTS prod_spans (
  agent TEXT NOT NULL, trace_id TEXT NOT NULL, span_id TEXT NOT NULL, conversation TEXT NOT NULL,
  source TEXT NOT NULL, body JSONB NOT NULL, start_ns BIGINT NOT NULL, end_ns BIGINT NOT NULL,
  received_at DOUBLE PRECISION NOT NULL, PRIMARY KEY (agent, trace_id, span_id));
CREATE INDEX IF NOT EXISTS prod_spans_conv ON prod_spans (agent, conversation);
CREATE TABLE IF NOT EXISTS prod_logs (
  id SERIAL PRIMARY KEY, agent TEXT NOT NULL, conversation TEXT NOT NULL, body JSONB NOT NULL,
  time_ns BIGINT NOT NULL, received_at DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS prod_logs_conv ON prod_logs (agent, conversation);
CREATE TABLE IF NOT EXISTS prod_conversations (
  agent TEXT NOT NULL, id TEXT NOT NULL, environment TEXT NOT NULL, version TEXT NOT NULL,
  cohort JSONB NOT NULL DEFAULT '{}', first_ns BIGINT NOT NULL, last_ns BIGINT NOT NULL,
  last_received DOUBLE PRECISION NOT NULL, state TEXT NOT NULL DEFAULT 'open',
  metrics JSONB NOT NULL DEFAULT '{}', redactions INTEGER NOT NULL DEFAULT 0,
  content TEXT NOT NULL DEFAULT 'kept', sampled BOOLEAN, sample_reason TEXT, judged_at DOUBLE PRECISION,
  scored_at DOUBLE PRECISION, PRIMARY KEY (agent, id));
CREATE INDEX IF NOT EXISTS prod_conversations_state ON prod_conversations (state, last_received);
CREATE TABLE IF NOT EXISTS prod_results (
  agent TEXT NOT NULL, conversation TEXT NOT NULL, check_id TEXT NOT NULL, kind TEXT NOT NULL,
  outcome TEXT NOT NULL, severity TEXT NOT NULL, blocking BOOLEAN NOT NULL, why TEXT NOT NULL,
  evidence JSONB NOT NULL DEFAULT '[]', judge_version TEXT, cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
  at DOUBLE PRECISION NOT NULL, PRIMARY KEY (agent, conversation, check_id, kind));
CREATE TABLE IF NOT EXISTS prod_policies (
  agent TEXT NOT NULL, version INTEGER NOT NULL, body JSONB NOT NULL, status TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (agent, version));
CREATE TABLE IF NOT EXISTS prod_judge_batches (
  id TEXT PRIMARY KEY, agent TEXT NOT NULL, state TEXT NOT NULL, conversations JSONB NOT NULL,
  job_id TEXT, cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0, error TEXT,
  created_at DOUBLE PRECISION NOT NULL, finished_at DOUBLE PRECISION);
CREATE TABLE IF NOT EXISTS prod_intake (
  id SERIAL PRIMARY KEY, agent TEXT, key_id TEXT, signal TEXT NOT NULL, accepted INTEGER NOT NULL,
  rejected INTEGER NOT NULL, status INTEGER NOT NULL, note TEXT NOT NULL, via TEXT NOT NULL,
  at DOUBLE PRECISION NOT NULL);
"""

_ready: set[tuple[str, str]] = set()


def ensure(conn, name: str, schema: str) -> None:
    """Create a module's tables once per database (each module owns its own tables)."""
    if (store.DSN, name) not in _ready:
        conn.execute(schema)
        _ready.add((store.DSN, name))


@contextmanager
def connect():
    with store.connect() as conn:
        ensure(conn, "production", SCHEMA)
        yield conn


def root() -> Path:
    """results/production/: the spool, judge batches and deployment control files."""
    return paths.root()
