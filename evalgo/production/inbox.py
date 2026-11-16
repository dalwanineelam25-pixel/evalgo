"""The Inbox's view of the decisions production and learning ask people for (the contract with
evalgo.collab): a finding to triage, a regression case to approve, a fix to verify, and a
containment request to approve. inbox_view says what's being asked; decide_inbox applies the
person's decision through the same code as the Live and Improve tabs."""

from evalgo import findings, learning
from evalgo.guard import containment
from evalgo.production import db

LINK = {"finding": "/agents/{agent}?tab=live&lview=findings&finding={id}",
        "regression_case": "/agents/{agent}?tab=improve&iview=cases&item={id}",
        "fix_verify": "/agents/{agent}?tab=improve&iview=fixes&item={id}",
        "containment": "/agents/{agent}?tab=live&lview=safeguards"}


def inbox_view(kind: str, body: dict) -> dict | None:
    with db.connect() as conn:
        learning.ensure(conn)
        if kind == "finding":
            f = findings.get(conn, int(body["finding"]))
            if not f:
                return None
            return {"question": f"Is this a real problem? {f['title']}", "severity": f["severity"],
                    "why": f"{f['count']} times · {f['confidence']} · {f['detail']}", "source": f["source"],
                    "link": LINK[kind].format(agent=f["agent"], id=f["id"])}
        if kind in ("regression_case", "fix_verify"):
            it = learning._item(conn, int(body["item"]))
            if not it:
                return None
            q = (f"Add this regression case? {it['title']}" if kind == "regression_case"
                 else f"Did the fix work? {it['title']}")
            return {"question": q, "severity": "major", "why": f"from finding {it['finding_id']}", "source": "production",
                    "link": LINK[kind].format(agent=it["agent"], id=it["id"])}
        if kind == "containment":
            containment.ensure(conn)
            c = containment._row(conn, int(body["containment"]))
            if not c:
                return None
            return {"question": f"Approve: {containment.ACTIONS[c['action']]}{' (' + c['target'] + ')' if c['target'] else ''}?",
                    "severity": "critical", "why": f"{c['reason']} · {c['preview']['blast_radius']}", "source": "production",
                    "link": LINK[kind].format(agent=c["agent"], id=c["id"])}
    return None


def decide_inbox(kind: str, body: dict, decision: str, by: str) -> None:
    with db.connect() as conn:
        learning.ensure(conn)
        if kind == "finding":
            fid = int(body["finding"])
            if decision in ("confirmed", "approved"):
                findings.act(conn, fid, "confirm", by, "confirmed in the Inbox")
            else:
                findings.act(conn, fid, "dismiss", by, "dismissed in the Inbox", dismissed_as="inconclusive")
        elif kind == "regression_case":
            learning.decide_case(conn, int(body["item"]), "approve" if decision in ("approved", "confirmed") else "reject",
                                 by, "" if decision in ("approved", "confirmed") else "rejected in the Inbox")
        elif kind == "fix_verify":
            if decision in ("approved", "confirmed"):
                learning.measure(conn, int(body["item"]), by)
            else:
                learning.reject_fix(conn, int(body["item"]), by, "rejected in the Inbox")
        elif kind == "containment":
            containment.ensure(conn)
            containment.decide(conn, int(body["containment"]), "approve" if decision in ("approved", "confirmed")
                               else "reject", by)
