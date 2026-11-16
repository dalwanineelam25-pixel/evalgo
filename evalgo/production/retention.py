"""Retention and deletion for production traffic (X4, with W6's evalgo.privacy).

Removing a conversation keeps its outcomes, redaction counts and metrics (the history findings
and decisions rest on) and replaces everything that could hold content or a person's data with a
tombstone: message content, span attributes beyond model, tokens and tool names, span events,
log bodies, and the user's turns in a proposed regression case.
"""

import json

KEEP_ATTRS = ("gen_ai.operation.name", "gen_ai.request.model", "gen_ai.response.model", "gen_ai.usage.input_tokens",
              "gen_ai.usage.output_tokens", "gen_ai.tool.name", "evalgo.cost_usd")


def _tombstone(span: dict) -> dict:
    return {**{k: span.get(k) for k in ("trace_id", "span_id", "parent_span_id", "name", "start_ns", "end_ns", "status",
                                         "redactions")},
            "attributes": {k: v for k, v in (span.get("attributes") or {}).items() if k in KEEP_ATTRS},
            "resource": {k: v for k, v in (span.get("resource") or {}).items() if k in ("service.name", "service.version")},
            "events": [{"name": e.get("name"), "time_ns": e.get("time_ns"), "attributes": {}} for e in span.get("events") or []],
            "leaks": [{"in": x.get("in"), "kind": x.get("kind")} for x in span.get("leaks") or []], "content_removed": True}


def purge(conn, older_than: float | None, agent: str | None, dry_run: bool) -> int:
    """How many conversations would be (dry_run) or were emptied of content."""
    where, args = ["content <> 'removed'"], []
    if older_than is not None:
        where.append("last_received < %s")
        args.append(older_than)
    if agent:
        where.append("agent = %s")
        args.append(agent)
    if older_than is None and not agent:
        return 0          # never "everything": a deletion names an agent, retention a date
    rows = conn.execute(f"SELECT agent, id FROM prod_conversations WHERE {' AND '.join(where)}", args).fetchall()
    if dry_run:
        return len(rows)
    for a, cid in rows:
        for trace_id, span_id, body in conn.execute("SELECT trace_id, span_id, body FROM prod_spans WHERE agent = %s "
                                                    "AND conversation = %s", (a, cid)).fetchall():
            conn.execute("UPDATE prod_spans SET body = %s WHERE agent = %s AND trace_id = %s AND span_id = %s",
                         (json.dumps(_tombstone(body)), a, trace_id, span_id))
        conn.execute("UPDATE prod_logs SET body = jsonb_build_object('event_name', body->'event_name', 'content_removed', true) "
                     "WHERE agent = %s AND conversation = %s", (a, cid))
        conn.execute("UPDATE prod_conversations SET content = 'removed', cohort = '{}' WHERE agent = %s AND id = %s", (a, cid))
        conn.execute("UPDATE learning_items SET body = body || jsonb_build_object('user_turns', '[]'::jsonb, "
                     "'content_removed', true) WHERE agent = %s AND body->'lineage'->>'trace_id' = %s",
                     (a, cid)) if conn.execute("SELECT to_regclass('learning_items')").fetchone()[0] else None
    return len(rows)


def register() -> None:
    try:
        from evalgo import privacy
        privacy.register_class("production_traffic", "Production traffic", purge)
    except Exception:  # noqa: BLE001 - the privacy module isn't installed: nothing to register with
        pass
