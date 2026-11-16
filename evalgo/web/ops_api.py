"""Platform operations, cost and service targets (W6; UX §13.2; Arch §15.1).

Persona: head of engineering. Jobs: "is evaluation healthy and what can't happen
if not", "where does the spend go", "are we meeting our targets, measured".
"""

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse

from evalgo import auth, db, ops

router = APIRouter(prefix="/api/ops")


@router.get("")
def overview(_: auth.Principal = Depends(auth.require("ops.view"))) -> dict:
    with db.connect() as conn:
        return {"health": ops.snapshot(conn), "slo": ops.slo(conn), "runners": ops.runners()}


@router.get("/cost")
def cost(_: auth.Principal = Depends(auth.require("cost.view"))) -> dict:
    with db.connect() as conn:
        return ops.cost(conn)


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(_: auth.Principal = Depends(auth.require("ops.view"))) -> str:
    """OpenMetrics text for a team's own Prometheus (scrape with a read-only API token)."""
    with db.connect() as conn:
        return ops.openmetrics(ops.snapshot(conn), ops.cost(conn))
