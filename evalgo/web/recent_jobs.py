"""The app's recent jobs, read once and shared for a moment (W1).

Screens ask "what's this agent's latest connect, draft, check or run?" many times per page
(the home asks for every agent). Reading every job folder each time made those pages slow,
so the list is read at most once every two seconds. Progress is informational anyway; a
decision only ever comes from a signed result.
"""

import threading
import time

from evalgo import jobs

TTL_S = 2.0
SCAN = 300
_lock = threading.Lock()
_cache: tuple[float, list[dict]] = (0.0, [])


def recent() -> list[dict]:
    """Newest first: {"id", "request", "status"} for the latest jobs."""
    global _cache
    with _lock:
        at, rows = _cache
        if time.monotonic() - at < TTL_S:
            return rows
        rows = []
        for jid in jobs.list_ids()[:SCAN]:
            job = jobs.read(jid)
            if job:
                rows.append({"id": jid, **job})
        _cache = (time.monotonic(), rows)
        return rows


def latest_by_kind(agent: str) -> dict[str, dict]:
    """The latest job of each kind for this agent, as {"id", **status}."""
    out: dict[str, dict] = {}
    for j in recent():
        if j["request"].get("agent") == agent:
            out.setdefault(j["request"].get("kind", "release"), {"id": j["id"], **j["status"]})
    return out

