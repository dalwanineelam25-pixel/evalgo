"""What EvalGo knows about an agent before it tests it: documents and consent (tracker C4, C5).

Persona: engineer and PM. Jobs: "attach our requirements so EvalGo checks against them, not
against the code" (UX §1 item 1, §5) and "agree to exactly what's read and what's sent to a
model before anything is sent" (UX §5 stage 1, §13.3; Arch §4.4).

Everything lives in results/understand/<agent>/, which the app writes and the harness reads:
  docs.json, docs/<id>      attached documents, and which documents a person marked approved
  consent.json              each consent: the exact plan agreed to (its hash), who, when
  reviews.jsonl             answers to brief claims (brief.py), append-only
  mappings.jsonl            source-mapping confirmations (coverage.py), append-only
  graph.json                the latest static scan (scan.py)

Fail closed: discovery refuses to call a model unless a consent matches the plan it is about
to send, byte for byte (discover.discover).
"""

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

from evalgo.agents import REPO

ROOT = REPO / "results" / "understand"
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,38}[a-z0-9]$")
DOC_NAME = re.compile(r"^[\w .()-]{1,80}\.(md|markdown|txt)$", re.I)
MAX_DOC_BYTES = 1_000_000
MAX_DOCS = 10
MODEL_DESTINATION = {"model": "gemini-2.5-flash-lite", "provider": "Google",
                     "route": "EvalGo's gateway in the isolated machine (the only holder of the model key)",
                     "max_cost_usd": 0.02}


class Refused(ValueError):
    """Shown to the person as is."""


def folder(agent: str) -> Path:
    if not NAME_RE.fullmatch(agent or ""):
        raise Refused("that isn't an agent name")
    return ROOT / agent


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def append(path: Path, record: dict) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(record) + "\n")
    return record


def records(path: Path) -> list[dict]:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []
    out = []
    for l in lines:
        try:
            out.append(json.loads(l))
        except ValueError:
            continue
    return out


def sha256(data: bytes | str) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


# --- documents (C4) --------------------------------------------------------------------

def _docs_index(agent: str) -> list[dict]:
    return read_json(folder(agent) / "docs.json", [])


def attach(agent: str, name: str, data: bytes, approved: bool, by: str) -> dict:
    """Keep a requirement document for discovery. Markdown or text, up to 1 MB, 10 per agent."""
    if not DOC_NAME.fullmatch(name or ""):
        raise Refused("attach a Markdown or text file (.md, .txt) with a plain name")
    if len(data) > MAX_DOC_BYTES:
        raise Refused("the document is larger than 1 MB")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("the document isn't UTF-8 text") from None
    index = _docs_index(agent)
    digest = sha256(data)
    if any(d.get("sha256") == digest for d in index):
        raise Refused("that document is already attached")
    if sum(1 for d in index if d["origin"] == "attached") >= MAX_DOCS:
        raise Refused(f"an agent can have up to {MAX_DOCS} attached documents")
    doc_id = f"doc-{digest[:12]}"
    path = folder(agent) / "docs" / f"{doc_id}.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    entry = {"id": doc_id, "origin": "attached", "name": name, "sha256": digest, "size": len(data),
             "attached_by": by, "attached_at": time.time(),
             "approved": {"by": by, "at": time.time()} if approved else None}
    write_json(folder(agent) / "docs.json", index + [entry])
    return entry


def documents(agent: str, profile=None) -> list[dict]:
    """Every document discovery reads, with its text and whether a person marked it approved.
    An approval holds only for the exact text that was approved (its SHA-256)."""
    index = _docs_index(agent)
    out = []
    for d in index:
        if d["origin"] == "attached":
            try:
                text = (folder(agent) / "docs" / f"{d['id']}.txt").read_text(errors="replace")
            except OSError:
                continue
            out.append({**d, "text": text})
    if profile is not None:
        from evalgo.sources import requirement_doc
        found = requirement_doc(profile)
        if found:
            path, text = found
            digest = sha256(text)
            approval = next((d.get("approved") for d in index if d["origin"] == "repository" and d.get("path") == path
                             and d.get("sha256") == digest), None)
            out.append({"id": f"repo-{sha256(path)[:12]}", "origin": "repository", "name": path.rsplit("/", 1)[-1],
                        "path": path, "sha256": digest, "size": len(text.encode()), "approved": approval, "text": text})
    return out


def approve(agent: str, doc_id: str, approved: bool, by: str, profile=None) -> dict:
    """Mark a document as an approved requirement or policy (or take that back). Claims that
    cite approved text can be VERIFIED; claims from anything else stay INFERRED (Arch §4.3)."""
    docs = {d["id"]: d for d in documents(agent, profile)}
    if doc_id not in docs:
        raise Refused("there's no such document")
    doc = docs[doc_id]
    stamp = {"by": by, "at": time.time()} if approved else None
    index = [d for d in _docs_index(agent) if not (d["origin"] == "repository" and d.get("path") == doc.get("path"))]
    if doc["origin"] == "attached":
        index = [({**d, "approved": stamp} if d["id"] == doc_id else d) for d in index]
    else:
        index.append({"id": doc_id, "origin": "repository", "path": doc["path"], "name": doc["name"],
                      "sha256": doc["sha256"], "approved": stamp})
    write_json(folder(agent) / "docs.json", index)
    append(folder(agent) / "reviews.jsonl", {"kind": "document", "doc": doc_id, "sha256": doc["sha256"],
                                            "decision": "approved" if approved else "not approved", "by": by, "at": time.time()})
    return {k: v for k, v in {**doc, "approved": stamp}.items() if k != "text"}


def remove(agent: str, doc_id: str) -> None:
    index = _docs_index(agent)
    if not any(d["id"] == doc_id and d["origin"] == "attached" for d in index):
        raise Refused("there's no such attached document")
    (folder(agent) / "docs" / f"{doc_id}.txt").unlink(missing_ok=True)
    write_json(folder(agent) / "docs.json", [d for d in index if d["id"] != doc_id])


# --- consent (C5) ----------------------------------------------------------------------

def plan_hash(commit: str, parts: list[tuple[str, str]], destination: dict) -> str:
    """The exact thing a person agrees to: which commit, which text from which file, sent where."""
    return sha256(json.dumps({"commit": commit, "parts": [(n, sha256(t)) for n, t in parts],
                              "destination": destination}, sort_keys=True))


def consents(agent: str) -> list[dict]:
    return read_json(folder(agent) / "consent.json", [])


def record_consent(agent: str, plan: str, by: str, summary: dict) -> dict:
    if not re.fullmatch(r"[0-9a-f]{64}", plan or ""):
        raise Refused("that isn't a plan EvalGo showed")
    entry = {"plan": plan, "by": by, "at": time.time(), "summary": summary}
    write_json(folder(agent) / "consent.json", consents(agent) + [entry])
    return entry


def consented(agent: str, plan: str) -> dict | None:
    return next((c for c in reversed(consents(agent)) if c.get("plan") == plan), None)
