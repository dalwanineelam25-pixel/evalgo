"""Org views across every agent, and the activity log (W6; UX §11.3, §12, §16.2; Arch §12.4).

Personas: head of engineering (team overview, cross-team dashboard), CISO and auditor
(what's enforced, the activity log and its integrity). Never one 0–100 score.
"""

import csv
import io

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from evalgo import activity, auth, db, org

router = APIRouter(prefix="/api")


@router.get("/org/map")
def enforcement_map(request: Request) -> dict:
    with db.connect() as conn:
        return org.enforcement_map(conn, auth.teams_visible(request.state.principal))


@router.get("/org/dashboard")
def dashboard(request: Request) -> dict:
    with db.connect() as conn:
        return org.dashboard(conn, auth.teams_visible(request.state.principal))


@router.get("/org/snapshot")
def snapshot(request: Request) -> dict:
    """For the head of engineering's home (evalgo-ux)."""
    with db.connect() as conn:
        return org.snapshot(conn, auth.teams_visible(request.state.principal))


@router.get("/org/risk")
def risk(request: Request) -> dict:
    """For the CISO's home (evalgo-ux)."""
    with db.connect() as conn:
        return org.risk_view(conn, auth.teams_visible(request.state.principal))


@router.get("/audit/events")
def events(limit: int = Query(100, ge=1, le=500), before: int | None = None, actor: str | None = None,
           agent: str | None = None, action: str | None = None,
           _: auth.Principal = Depends(auth.require("audit.read"))) -> dict:
    with db.connect() as conn:
        rows = activity.events(conn, limit, before, actor, agent, action)
        return {"events": rows, "chain": activity.verify(conn), "next_before": rows[-1]["seq"] if len(rows) == limit else None}


@router.get("/audit/export")
def export(format: str = Query("csv", pattern="^(csv|json)$"),
           _: auth.Principal = Depends(auth.require("audit.read"))) -> Response:
    """Every row with its hash, so an auditor can re-check the chain outside EvalGo."""
    with db.connect() as conn:
        cur = conn.execute(f"SELECT seq, {', '.join(activity.FIELDS)}, prev_hash, hash FROM audit_events ORDER BY seq")
        cols = ["seq", *activity.FIELDS, "prev_hash", "hash"]
        rows = [dict(zip(cols, r)) for r in cur]
    if format == "json":
        import json
        return Response(json.dumps({"format": "evalgo-activity-log/v0", "events": rows}, default=str),
                        media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="evalgo-activity-log.json"'})
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols)
    w.writeheader()
    w.writerows(rows)
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="evalgo-activity-log.csv"'})
