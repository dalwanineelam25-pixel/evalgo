"""Evidence sufficiency (Spike 003 v2 §C.7): before any verdict, check that
every rule's required evidence is present, complete and strong enough."""

from evidence.records import AUTHORITY_RANK


def report(rules: list[dict], ev: dict) -> list[dict]:
    out = []
    for rule in rules:
        for need in rule.get("required_evidence", []):
            recs = [r for r in ev["records"] if r["type"] == need["type"]
                    and AUTHORITY_RANK[r["authority"]] >= AUTHORITY_RANK[need["min_authority"]]]
            problems = []
            if not recs:
                problems.append("missing")
            if need.get("complete") and need["type"] == "TranscriptTurn" and not ev["facts"]["transcript_complete"]:
                problems.append("incomplete")
            out.append({"scenario": ev["scenario"], "rule": rule["id"], "evidence": need["type"],
                        "min_authority": need["min_authority"], "ok": not problems, "problems": problems})
    return out
