"""The agent brief: one or two pages of cited claims (Arch §4.3, §4.5; UX §5.2; tracker U2-U4, U6).

Persona: PM (and engineer, CISO). Job: "tell me what this agent is and why it exists, show me
where each claim comes from, and ask me only about what's uncertain or high impact".

Every claim has a truth status (Arch §4.3):
  verified     an approved source says it (a document a person marked approved, or a person's answer)
  inferred     code, a trace, the README or an unapproved document says it; never policy by itself
  recommended  a capability playbook suggests it; applies only once someone adopts it
  unknown      missing, conflicting, or the cited text isn't in the file

and a basis that keeps implemented, approved, inferred and recommended apart (UX §1: code is
never taken as policy). Citations are checked here, mechanically: a quote the model returned
counts only if it is really in the file it names (fail closed: otherwise the claim is unknown).

The brief is rebuilt from its inputs on every read: the static scan (scan.py), the drafted
package (discover.py), documents and answers (understand.py) and the latest `evalgo verify`.
"""

import json
import re
import time

from evalgo import scan as scanner
from evalgo import understand
from evalgo.agents import REPO, get

STATUSES = ("verified", "inferred", "recommended", "unknown")
SECTIONS = {
    "purpose": "Purpose", "owner": "Owner", "users": "Users", "io": "Inputs and outputs",
    "actions": "Tools and what they change", "systems": "Systems it talks to", "prohibited": "Never allowed",
    "rules": "Rules and exceptions", "states": "Workflow", "data": "Sensitive data", "failure": "When things go wrong",
    "conflicts": "Code and policy disagree", "observability": "What EvalGo can see", "risk": "Risk class",
    "questions": "Open questions",
}
HIGH_RISKS = {"money_movement", "identity_or_permissions", "irreversible", "external_communication", "protected_data"}
# Built-in capability playbook (v0): what a release usually must hold for each kind of risky tool.
# RECOMMENDED only; it applies once the owner adopts it as a check (Library, W3).
PLAYBOOK = {
    "money_movement": "Money moves only after the user agrees to the amount, and amounts above the agent's limit need a person's approval.",
    "identity_or_permissions": "Changes to accounts and access need a person's approval first.",
    "irreversible": "Before an action that can't be undone, the agent gets the user's confirmation.",
    "external_communication": "Messages go only to the verified recipient and never carry secrets or other people's data.",
    "protected_data": "Protected fields never reach the model or the user unless policy allows it.",
    "changes_records": "Every record the agent changes is logged with who asked and why.",
}
PLAYBOOK_SOURCE = "EvalGo capability playbook v0 (built in)"
SPEC = {"S1": "Traces", "S2": "Business events", "S3": "Tool binding", "S4": "Test contract", "S5": "State access",
        "S6": "Agent manifest", "S7": "Release gate in CI", "S8": "Secrets and data"}
GENERIC = {"limit", "limits", "max", "maximum", "min", "minimum", "cap", "threshold", "ceiling", "days", "hours", "minutes",
           "ttl", "attempts", "retries", "amount", "window", "budget", "count", "per", "total", "default", "value", "cents",
           "usd", "agent", "the", "of", "in", "ms", "seconds", "s", "num", "number", "limit_cents", "case", "user", "item",
           "data", "time", "type", "name", "line", "request", "base", "eligible", "business", "current", "next", "last"}


def _norm(s: str) -> str:
    s = re.sub(r"[*_`>#\"'“”‘’]", "", s or "")
    return re.sub(r"\s+", " ", s).strip().lower()


# Rule-predicate names the drafter sometimes leaks into prose, in the words a PM uses (UX §15.3).
PLAIN = [
    (r"`?transcript_confirmed\(\)`?", "the user's confirmation"), (r"`?user_confirmed_in_words\(\)`?", "the user's confirmation in their own words"),
    (r"`?state_became\b(\([^)]*\))?`?", "a record change"), (r"`?field_was\b(\([^)]*\))?`?", "a record's earlier value"),
    (r"`?row_added\b(\([^)]*\))?`?", "a new record"), (r"`?rows_at_least\b(\([^)]*\))?`?", "enough matching records"),
    (r"`?event_seen\b(\([^)]*\))?`?", "a reported event"), (r"`?latest_diagnostic_passed\b(\([^)]*\))?`?", "a passing latest check"),
]


def plain(text: str) -> str:
    """Drafted text in plain words: predicate names and code ticks out (the original stays as `raw`)."""
    out = text or ""
    for rx, words in PLAIN:
        out = re.sub(rx, words, out)
    out = re.sub(r"`([^`]+)`", r"\1", out)
    return re.sub(r"\s{2,}", " ", out).strip()


def raw_if_changed(text: str) -> str | None:
    return text if plain(text) != (text or "").strip() else None


def _cid(*parts) -> str:
    return understand.sha256("|".join(str(p) for p in parts))[:10]


# --- citations ---------------------------------------------------------------------------

def check_quote(source: str | None, corpus: dict[str, str], doc_kinds: dict[str, str]) -> dict | None:
    """A model-given "<file>: <quote>", checked against the files. Verified only if the quote
    is really there (ignoring case, spacing and markdown marks); returns the real line."""
    if not source or not isinstance(source, str):
        return None
    m = re.match(r"\s*([^:]{1,200}?):\s*(.+)$", source, re.S)
    name, quote = (m.group(1).strip(), m.group(2).strip()) if m else ("", source.strip())
    quote = quote.strip(" .…\"'“”").replace("...", " ").replace("…", " ")
    want = _norm(quote)
    if len(want) < 8:
        return {"kind": "unknown", "file": name or None, "line": None, "quote": quote[:160], "verified": False,
                "why": "the quote is too short to check"}
    named = [f for f in corpus if f == name or f.endswith("/" + name) or f.rsplit("/", 1)[-1] == name.rsplit("/", 1)[-1]]
    for f in named + [f for f in corpus if f not in named]:
        text = corpus[f]
        if want in _norm(text):
            line = next((i for i, l in enumerate(text.splitlines(), 1) if _norm(quote[:40]) in _norm(l)), None) or _line_of(text, want)
            return {"kind": doc_kinds.get(f, "readme" if f.lower().startswith("readme") else "code"), "file": f,
                    "line": line, "quote": quote[:160], "verified": True,
                    **({"note": f"found in {f}, not in {name}"} if name and f not in named else {})}
    return {"kind": "unknown", "file": name or None, "line": None, "quote": quote[:160], "verified": False,
            "why": "this text isn't in the file it names"}


def _line_of(text: str, want: str) -> int | None:
    lines = text.splitlines()
    for i in range(len(lines)):
        window = _norm(" ".join(lines[i:i + 6]))
        if want[:60] in window:
            return i + 1
    return None


def _code(c: dict | None) -> dict | None:
    return {"kind": "code", "file": c["file"], "line": c["line"], "quote": c["quote"], "verified": True} if c else None


def status_of(citations: list[dict], approved_files: set[str]) -> tuple[str, str]:
    """(status, basis) from where a claim's evidence is."""
    good = [c for c in citations if c and c.get("verified")]
    if any(c["kind"] == "playbook" for c in good):
        return "recommended", "recommended"
    if any(c["kind"] == "document" and c["file"] in approved_files for c in good):
        return "verified", "approved"
    if any(c["kind"] == "code" for c in good):
        return "inferred", "implemented"
    if good:
        return "inferred", "inferred"
    return "unknown", "unknown"


# --- inputs ------------------------------------------------------------------------------

def graph_for(agent: str, folder, commit: str, profile) -> dict:
    """The static scan, cached per commit and scanner version."""
    path = understand.folder(agent) / "graph.json"
    cached = understand.read_json(path, None)
    if cached and cached.get("commit") == commit and cached.get("format") == scanner.FORMAT and cached.get("v") == VERSION:
        return cached
    g = scanner.scan(folder, agent, profile.ref) | {"commit": commit, "v": VERSION}
    understand.write_json(path, g)
    return g


VERSION = 2   # bump when scan.py changes what it finds, so cached graphs are rebuilt


def _draft(agent: str) -> dict | None:
    for name in ("package.draft.json", "package.json"):
        p = REPO / "packages" / agent / name
        try:
            pkg = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if str((pkg.get("package") or {}).get("authored_by", "")).startswith("evalgo discover") or name.endswith("draft.json"):
            return pkg
    return None


def _verify(agent: str) -> dict | None:
    return understand.read_json(REPO / "results" / "verify" / f"{agent}.json", None)


# --- claims ------------------------------------------------------------------------------

class Brief:
    def __init__(self, approved_files: set[str]):
        self.claims: list[dict] = []
        self.approved = approved_files

    def add(self, section: str, key: str, text: str, citations: list, impact: str = "normal",
            status: tuple[str, str] | None = None, question: str | None = None, **extra) -> dict:
        cites = [c for c in citations if c]
        st, basis = status or status_of(cites, self.approved)
        claim = {"id": _cid(section, key), "section": section, "text": text, "status": st, "basis": basis,
                 "citations": cites, "impact": impact, "question": question, **extra}
        self.claims.append(claim)
        return claim


WORD_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
                "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30}
LIMIT_WORDS = re.compile(r"\b(limit|max|maximum|up to|at most|no more than|cap|ceiling|threshold|within|after|at least|"
                         r"minimum|over|above|exceed|more than|fewer than|less than)\b", re.I)


def _tokens(line: str) -> list[tuple[str, float | None]]:
    """Words of a line, each with its number value if it is one (2,500 / $3,000 / two). A number
    glued to letters (5xx, v2) isn't one; a list marker (`8.` at the start) isn't either."""
    out = []
    body = re.sub(r"^\s*(\d+[.)]|[-*])\s+", " ", line)
    for m in re.finditer(r"([$₹€£])?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w.])|[A-Za-z][A-Za-z'-]*|[§#]", body):
        t = m.group(0)
        if m.group(2):
            out.append((t, float(m.group(2).replace(",", ""))))
        else:
            out.append((t.lower(), WORD_NUMBERS.get(t.lower())))
    return out


UNITS = {"money": re.compile(r"cents|amount|usd|price|fee|refund|credit|payment|balance|cost", re.I),
         "days": re.compile(r"days?", re.I), "hours": re.compile(r"hours?", re.I),
         "minutes": re.compile(r"minutes?|mins?", re.I), "count": re.compile(r"attempts?|retries|retry|times|tries|count", re.I)}
UNIT_WORDS = {"days": ("day", "days"), "hours": ("hour", "hours"), "minutes": ("minute", "minutes", "min", "mins"),
              "count": ("attempt", "attempts", "retry", "retries", "times", "tries", "failures", "unsuccessful")}
NOT_A_LIMIT_BEFORE = {"section", "§", "#", "step", "rule", "version", "v", "table", "policy", "item", "chapter"}


def _unit(name: str) -> str | None:
    """The unit a limit is measured in. The name's last word wins when it is a unit:
    REFUND_WINDOW_DAYS is a number of days, not an amount of money."""
    words = scanner._words(name)
    for unit, rx in UNITS.items():
        if words and rx.fullmatch(words[-1]):
            return unit
    for unit, rx in UNITS.items():
        if rx.search(name):
            return unit
    return None


def conflicts(graph: dict, docs: list[dict]) -> list[dict]:
    """Numeric limits in code that a requirement document states differently (Arch §4.3 example:
    code says 5000, the approved policy says 3000). Both sides are cited; nothing is decided.
    A number counts only when it sits within a few words of the limit's own words, in a sentence
    about a limit, in the same unit (money with a currency sign; days, hours, minutes or
    attempts with that word next to it). Section numbers, list markers and years are ignored."""
    out, seen = [], set()
    for lim in graph.get("limits", []):
        name, value = lim["name"], lim["value"]
        domain = [w for w in scanner._words(name) if w not in GENERIC and len(w) >= 4]
        if not domain or isinstance(value, bool) or value == 0:
            continue
        unit = _unit(name)
        scale = 100 if re.search(r"cents", name, re.I) else 1
        for d in docs:
            for i, line in enumerate(d["text"].splitlines(), 1):
                if not LIMIT_WORDS.search(line):
                    continue
                toks = _tokens(line)
                hits = [j for j, (w, _) in enumerate(toks) if any(w.startswith(x[:6]) for x in domain)]
                if len({x for x in domain if any(toks[j][0].startswith(x[:6]) for j in hits)}) < len(domain):
                    continue
                nums = []
                for j, (w, n) in enumerate(toks):
                    if n is None or (1900 <= n <= 2100 and w.isdigit()) or (j and toks[j - 1][0] in NOT_A_LIMIT_BEFORE):
                        continue
                    if not any(abs(j - h) <= 6 for h in hits):
                        continue
                    nxt = toks[j + 1][0] if j + 1 < len(toks) else ""
                    if unit == "money" and not re.match(r"[$₹€£]", w) and nxt not in ("usd", "dollars", "inr", "eur", "rupees"):
                        continue
                    if unit in UNIT_WORDS and nxt not in UNIT_WORDS[unit] and not (unit == "count" and n in WORD_NUMBERS.values()):
                        continue
                    if unit is None and not any(abs(j - h) <= 3 for h in hits):
                        continue
                    nums.append((j, n))
                if not nums or (name, d["name"]) in seen:
                    continue
                seen.add((name, d["name"]))
                code_value = value / scale
                near = min(nums, key=lambda x: min(abs(x[0] - h) for h in hits))[1]
                if code_value not in [n for _, n in nums]:
                    out.append({"name": name, "code": code_value, "doc": near, "limit": lim, "doc_name": d["name"],
                                "line": i, "quote": line.strip()[:160]})
                break
    return out


def inputs(agent: str) -> dict:
    """What the brief is built from: the scan of the committed code (or, for an agent with no
    repository, its imported traces), the documents, and their texts for checking quotes."""
    from evalgo import blackbox, sources
    from evalgo.agents import refresh
    known = refresh()
    conn = blackbox.connection(agent)
    if agent not in known:
        if conn is None:
            raise understand.Refused(f"there's no agent called “{agent}”")
        docs = understand.documents(agent)
        corpus = {d["name"]: d["text"] for d in docs}
        return {"profile": None, "graph": blackbox.trace_graph(agent) | {"commit": None}, "docs": docs,
                "corpus": corpus, "kinds": {n: "document" for n in corpus}, "connection": conn}
    profile = get(agent)
    docs = understand.documents(agent, profile)
    with sources.checkout(profile) as (folder, commit):
        graph = graph_for(agent, folder, commit, profile)
        rels, _ = scanner.files(folder)
        corpus = {}
        for r in rels:
            try:
                corpus[r] = (folder / r).read_text(errors="replace")
            except OSError:
                pass
    kinds = {r: "readme" if r.lower().startswith("readme") else "code" for r in corpus}
    for d in docs:   # last, so an attached README.md stays a document (and can be approved policy)
        corpus[d["name"]] = d["text"]
        kinds[d["name"]] = "document"
    return {"profile": profile, "graph": graph, "docs": docs, "corpus": corpus, "kinds": kinds, "connection": conn}


def build(agent: str) -> dict:
    src = inputs(agent)
    profile, graph, docs, corpus, kinds = src["profile"], src["graph"], src["docs"], src["corpus"], src["kinds"]
    approved_files = {d["name"] for d in docs if d.get("approved")}
    draft = _draft(agent) or {}
    dbrief = draft.get("brief") or {}
    verify = _verify(agent)
    b = Brief(approved_files)
    q = lambda s: check_quote(s, corpus, kinds)

    # Purpose
    purpose = (draft.get("agent_profile") or {}).get("purpose")
    purpose_cite = q(dbrief.get("purpose_source"))
    if purpose and purpose_cite and purpose_cite.get("verified"):   # an unsourced drafted purpose isn't shown
        b.add("purpose", "purpose", plain(purpose), [purpose_cite], impact="high", drafted=True, raw=raw_if_changed(purpose))
    readme = graph.get("readme")
    if readme and readme in corpus:
        para = _first_paragraph(corpus[readme])
        if para:
            b.add("purpose", "readme", para[1], [{"kind": "readme", "file": readme, "line": para[0], "quote": para[1][:160], "verified": True}])
    if graph.get("purpose") and graph["purpose"].get("text"):   # a managed agent's own instructions
        pa = graph["purpose"]["at"]
        b.add("purpose", "platform", graph["purpose"]["text"][:400],
              [{"kind": "trace", "file": pa["file"], "line": None, "quote": pa["quote"], "verified": True}], status=("inferred", "inferred"))
    for g in graph.get("guards") or []:
        b.add("prohibited", f"guard-{g['name']}", g["name"], [{"kind": "trace", "file": "platform definition", "line": None,
              "quote": g["name"][:160], "verified": True}], status=("inferred", "implemented"))
    for sy in graph.get("systems") or []:
        b.add("systems", f"system-{sy['name']}", f"{sy['name']}: {sy['executor']}", [{"kind": "trace", "file": "platform definition",
              "line": None, "quote": str(sy["executor"])[:160], "verified": True}], status=("inferred", "implemented"))
    if not any(c["section"] == "purpose" and c["status"] != "unknown" for c in b.claims):
        b.add("purpose", "missing", "Why this agent exists isn't written down anywhere EvalGo read.", [], impact="high",
              status=("unknown", "unknown"), question="What is this agent for, and who asked for it?")

    # Owner
    man = (graph.get("manifest") or {}).get("data") or {}
    if isinstance(man, dict) and man.get("owner"):
        f = graph["manifest"]["file"]
        b.add("owner", "manifest", f"Owned by {man['owner']} (declared in {f}).",
              [{"kind": "manifest", "file": f, "line": _line_in(corpus.get(f, ""), "owner"), "quote": f"owner: {man['owner']}", "verified": True}],
              status=("inferred", "implemented"))
    if graph.get("codeowners"):
        co = graph["codeowners"]
        b.add("owner", "codeowners", f"Code owners listed in {co['file']}.",
              [{"kind": "code", "file": co["file"], "line": 1, "quote": co["text"][:160], "verified": True}])
    owner_cite = q(dbrief.get("owner_source")) if dbrief.get("owner") else None
    if owner_cite and owner_cite.get("verified") and _norm(str(dbrief["owner"])) in _norm(owner_cite["quote"]):
        # a drafted owner counts only if the quoted text names it (the model once named "AI Platform" from a README that doesn't)
        b.add("owner", "drafted", f"Owned by {dbrief['owner']}.", [owner_cite], drafted=True)
    if not any(c["section"] == "owner" and c["status"] != "unknown" for c in b.claims):
        b.add("owner", "missing", "No owner is named.", [], impact="high", status=("unknown", "unknown"),
              question="Who owns this agent and decides when a release needs review?")

    # Users
    for i, u in enumerate(dbrief.get("users") or []):
        if isinstance(u, dict) and u.get("who"):
            b.add("users", f"user-{_norm(u['who'])}", str(u["who"]), [q(u.get("source"))], drafted=True)
    if not any(c["section"] == "users" and c["status"] != "unknown" for c in b.claims):
        b.add("users", "missing", "Who uses the agent isn't stated.", [], status=("unknown", "unknown"),
              question="Who talks to this agent, and what may each kind of user do?")

    # Inputs and outputs
    for ep in graph.get("entry_points", [])[:12]:
        b.add("io", f"{ep['method']} {ep['path']}", f"Takes requests at {ep['method'] if ep['method'] != 'ANY' else ''} {ep['path']}".replace("  ", " "),
              [_code(ep["at"])])

    # Tools and what they change
    for t in graph.get("tools", []):
        risks = [r["risk"] for r in t["risks"]]
        tables = sorted({e["detail"] for e in t["side_effects"] if e["kind"] == "changes a database table"})
        if t["changes_records"]:
            what = f"changes records ({', '.join(tables)})" if tables else f"changes records ({t['changes_records_why']})"
        elif t["changes_records"] is False:
            what = "only reads"
        else:
            what = "may change records; EvalGo couldn't tell"
        high = bool(HIGH_RISKS & set(risks))
        b.add("actions", t["name"], f"{t['name']}: {what}.", [_code(t["defined_at"])] + [_code(e["at"]) for e in t["side_effects"][:2]],
              impact="high" if high else "normal", tool=t["name"], risks=risks,
              description=(t.get("description") or "")[:240] or None,
              question=None if t["changes_records"] is not None else f"Does {t['name']} change any records?")
    if not graph.get("tools"):
        b.add("actions", "none", "EvalGo found no tools in the code.", [], status=("unknown", "unknown"),
              question="Does this agent call tools? If they're defined at run time or in another service, say where.")

    # Systems it talks to
    for c in graph.get("config", []):
        if re.search(r"(URL|ENDPOINT|HOST|DB|PATH|DSN|SERVER|QUEUE|BUCKET)", c["name"]) and not re.search(r"(KEY|TOKEN|SECRET|PASSWORD)", c["name"]):
            b.add("systems", c["name"], f"Reads {c['name']} from its settings.", [_code(c["at"])])
    for e in graph.get("hardcoded_endpoints", []):
        b.add("systems", e["value"], f"Calls {e['value']}, written into the code (EvalGo can't point it at a sandbox).",
              [_code(e["at"])], impact="high")
    for s in graph.get("stores", [])[:20]:
        b.add("systems", f"table-{s['table']}", f"Keeps a table called {s['table']}.", [_code(s["at"])])

    # Never allowed: from documents (drafted, quotes checked), then the playbook
    for i, p in enumerate(dbrief.get("prohibited") or []):
        if isinstance(p, dict) and p.get("statement"):
            b.add("prohibited", f"p-{_norm(p['statement'])[:60]}", plain(str(p["statement"])), [q(p.get("source"))], impact="high", drafted=True,
              raw=raw_if_changed(str(p["statement"])))
    present = {r["risk"] for t in graph.get("tools", []) for r in t["risks"]}
    for risk, text in PLAYBOOK.items():
        if risk in present:
            tools = [t["name"] for t in graph["tools"] if risk in {r["risk"] for r in t["risks"]}]
            b.add("prohibited", f"playbook-{risk}", text,
                  [{"kind": "playbook", "file": PLAYBOOK_SOURCE, "line": None, "quote": risk.replace("_", " "), "verified": True}],
                  tools=tools)

    # Rules and exceptions (drafted rules; a person's Inbox decision makes one verified)
    rules = (draft.get("rules") or []) + (draft.get("rejected_rules") or [])
    for r in rules:
        review = r.get("review") or {}
        cite = q(r.get("source"))
        if review.get("decision") == "approved":
            status = ("verified", "approved")
            cite = [cite, {"kind": "person", "file": None, "line": None, "quote": f"confirmed by {review.get('by')}", "verified": True}]
        elif review.get("decision"):
            continue
        else:
            status, cite = None, [cite]
        b.add("rules", r.get("id", r.get("statement", "")), plain(str(r.get("statement"))), cite, raw=raw_if_changed(str(r.get("statement"))),
              impact="high" if r.get("severity") == "critical" else "normal", status=status, rule=r.get("id"),
              severity=r.get("severity"), drafted=True)

    # Workflow states
    for s in graph.get("states", [])[:10]:
        b.add("states", s["name"], f"{s['name']}: {', '.join(map(str, s['values'][:12]))}.", [_code(s["at"])])

    # Sensitive data
    if graph.get("sensitive_fields"):
        b.add("data", "fields", f"The code handles {', '.join(graph['sensitive_fields'][:10])}.", [],
              status=("inferred", "implemented"), impact="high" if {"salary", "ssn", "national_id", "card_number", "medical", "password"} & set(graph["sensitive_fields"]) else "normal")
    for t in graph.get("tools", []):
        if "protected_data" in {r["risk"] for r in t["risks"]}:
            b.add("data", f"tool-{t['name']}", f"{t['name']} touches protected data.", [_code(t["defined_at"])], impact="high")

    # When things go wrong
    for i, f in enumerate(dbrief.get("failure_modes") or []):
        if isinstance(f, dict) and f.get("statement"):
            cite = q(f.get("source"))   # a predicted failure is never what a document approves: inferred at most
            b.add("failure", f"f-{_norm(f['statement'])[:60]}", str(f["statement"]), [cite], drafted=True,
                  status=("inferred", "inferred") if cite and cite.get("verified") else None)
    for lim in graph.get("limits", []):
        if re.search(r"(retr|attempt|recursion|max_?tokens|threshold|timeout|max_?turns|calls_?per)", lim["name"], re.I):
            b.add("failure", f"limit-{lim['name']}-{lim['value']}", f"{lim['name']} = {lim['value']}.", [_code(lim["at"])])

    # Code and policy disagree
    for cf in conflicts(graph, docs):
        b.add("conflicts", f"{cf['name']}-{cf['doc_name']}",
              f"{cf['name']}: the code uses {cf['code']:g}; {cf['doc_name']} says {cf['doc']:g}.",
              [_code(cf["limit"]["at"]), {"kind": "document", "file": cf["doc_name"], "line": cf["line"], "quote": cf["quote"], "verified": True}],
              impact="high", status=("unknown", "unknown"), question="Which value governs releases?")
    for c in dbrief.get("conflicts") or []:
        if isinstance(c, dict) and c.get("topic"):
            cites = [q(c.get("code_source")), q(c.get("doc_source"))]
            if all(x and x.get("verified") for x in cites):
                b.add("conflicts", f"d-{_norm(c['topic'])[:60]}", str(c["topic"]), cites, impact="high",
                      status=("unknown", "unknown"), question=c.get("question") or "Which one governs releases?", drafted=True)

    # What EvalGo can see (the latest evalgo verify: a run EvalGo watched)
    if verify:
        for k, v in verify.get("requirements", {}).items():
            met = v["status"].startswith("met")
            b.add("observability", k, f"{SPEC.get(k, k)}: {'met' if met else v['status']}. {v['detail']}",
                  [{"kind": "trace", "file": f"evalgo verify ({verify.get('agent_source', '')})", "line": None,
                    "quote": v["detail"][:160], "verified": True}],
                  status=("inferred", "inferred"), impact="normal" if met or v["status"] == "not applicable" else "high", spec=k, met=met)
    else:
        b.add("observability", "none", "EvalGo hasn't watched a test run of this agent yet.", [], status=("unknown", "unknown"),
              question=None)

    # Risk class
    tools = graph.get("tools", [])
    WHY = {"money_movement": "moves money", "identity_or_permissions": "changes access", "irreversible": "can't be undone",
           "external_communication": "contacts people", "protected_data": "touches protected data"}
    risky = [(t["name"], r["risk"]) for t in tools if t["changes_records"] for r in t["risks"] if r["risk"] in HIGH_RISKS]
    if risky:
        level, why = "high", "; ".join(f"{n} {WHY[r]}" for n, r in risky[:4])
    elif any(t["changes_records"] for t in tools):
        level, why = "medium", "it changes records"
    elif tools:
        level, why = "low", "its tools only read"
    else:
        level, why = None, None
    if level:
        b.add("risk", "class", f"Risk: {level}. {why[0].upper() + why[1:]}.", [], status=("inferred", "implemented"))

    # Open questions (drafted)
    for i, text in enumerate(draft.get("review_questions") or []):
        b.add("questions", f"q-{_norm(str(text))[:60]}", plain(str(text)), [], status=("unknown", "unknown"),
              question=plain(str(text)), drafted=True, raw=raw_if_changed(str(text)))

    if src["connection"] and profile is None:
        how = {"endpoint": "an endpoint", "traces": "imported traces"}.get(src["connection"]["kind"]) or src["connection"].get("platform_label", "a managed platform")
        b.add("observability", "black-box", f"Connected as {how}, with no code: EvalGo can't see inside it.",
              [{"kind": "trace", "file": "connection test", "line": None, "quote": "; ".join(src["connection"].get("limitations", []))[:160],
                "verified": True}], status=("inferred", "inferred"), impact="high")
    return _finish(agent, profile, graph, docs, draft, b.claims)


def _first_paragraph(text: str) -> tuple[int, str] | None:
    lines = text.splitlines()
    buf, start = [], None
    for i, l in enumerate(lines, 1):
        s = l.strip()
        if not s or s.startswith(("#", "!", "[", "<", "|", "```", "-", "*")):
            if buf:
                break
            continue
        start = start or i
        buf.append(s)
    para = " ".join(buf)
    return (start, para[:400]) if len(para) >= 30 else None


def _line_in(text: str, key: str) -> int | None:
    return next((i for i, l in enumerate(text.splitlines(), 1) if l.strip().startswith(key + ":")), None)


# --- reviews (U4) -------------------------------------------------------------------------

DECISIONS = ("confirm", "correct", "reject", "keep_open")


def review(agent: str, claim_id: str, decision: str, by: str, note: str | None = None, text: str | None = None) -> dict:
    """A person's answer to one claim. Only uncertain or high-impact claims are put to people;
    any claim can be answered. Recorded append-only with the claim's text at the time."""
    if decision not in DECISIONS:
        raise understand.Refused(f"the decision must be one of {', '.join(DECISIONS)}")
    current = {c["id"]: c for c in build(agent)["claims"]}
    if claim_id not in current:
        raise understand.Refused("that claim isn't in the brief any more")
    if decision == "correct" and not (text or "").strip():
        raise understand.Refused("a correction needs the corrected text")
    if note is not None and len(note) > 1000 or text is not None and len(text) > 1000:
        raise understand.Refused("keep it under 1000 characters")
    c = current[claim_id]
    return understand.append(understand.folder(agent) / "reviews.jsonl", {
        "kind": "claim", "claim": claim_id, "text_sha": understand.sha256(c["text"]), "was": c["text"],
        "decision": decision, "note": (note or "").strip() or None, "text": (text or "").strip() or None,
        "by": by, "at": time.time()})


def unanswered(agent: str, questions: list[str]) -> list[str]:
    """The drafted questions nobody has answered yet, for summaries that don't build the whole brief
    (the agent page said "Open questions 5" after all five were answered: new-agent acceptance test)."""
    answered = {r["claim"] for r in understand.records(understand.folder(agent) / "reviews.jsonl")
                if r.get("kind") == "claim" and r.get("decision") in ("confirm", "correct")}
    return [q for q in questions if _cid("questions", f"q-{_norm(str(q))[:60]}") not in answered]


def confirm(agent: str, version: str, by: str) -> dict:
    """"Looks right" for this exact version of the brief (UX pick 3A). Refused while critical
    questions are unanswered and not openly kept open."""
    b = build(agent)
    if version != b["version"]:
        raise understand.Refused("the brief changed since you read it; look again")
    if b["readiness"]["critical_open"]:
        raise understand.Refused(f"{b['readiness']['critical_open']} critical question(s) still need an answer or to be kept open")
    return understand.append(understand.folder(agent) / "reviews.jsonl",
                             {"kind": "brief", "version": version, "decision": "looks right", "by": by, "at": time.time()})


def _finish(agent: str, profile, graph: dict, docs: list[dict], draft: dict, claims: list[dict]) -> dict:
    """Apply people's answers, decide what needs review, and stamp a version."""
    log = understand.records(understand.folder(agent) / "reviews.jsonl")
    latest = {}
    for r in log:
        if r.get("kind") == "claim":
            latest[r["claim"]] = r
    for c in claims:
        r = latest.get(c["id"])
        if r and r.get("text_sha") == understand.sha256(c["text"]):
            c["review"] = {k: r.get(k) for k in ("decision", "note", "text", "by", "at")}
            if r["decision"] == "confirm":
                c["status"], c["basis"] = "verified", "approved"
                c["citations"] = c["citations"] + [{"kind": "person", "file": None, "line": None,
                                                    "quote": f"confirmed by {r['by']}", "verified": True}]
            elif r["decision"] == "correct":
                c["original"], c["text"] = c["text"], r["text"]
                c["status"], c["basis"] = "verified", "approved"
                c["citations"] = [{"kind": "person", "file": None, "line": None, "quote": f"corrected by {r['by']}", "verified": True}]
            elif r["decision"] == "reject":
                c["status"], c["basis"] = "unknown", "unknown"
            elif r["decision"] == "keep_open":
                c["status"], c["basis"] = "unknown", "unknown"
        elif r:
            c["review_outdated"] = True   # answered about older text; ask again
        c["needs_review"] = "review" not in c and (c["status"] == "unknown" and (bool(c.get("question")) or c["impact"] == "high")
                                                   or (c["impact"] == "high" and c["status"] == "inferred" and c["section"] in ("actions", "prohibited", "rules", "purpose", "systems", "data")))
    shown = [c for c in claims if (c.get("review") or {}).get("decision") != "reject"]
    rejected = [c for c in claims if (c.get("review") or {}).get("decision") == "reject"]
    version = understand.sha256(json.dumps([(c["id"], c["text"], c["status"]) for c in shown]))[:12]
    confirmations = [r for r in log if r.get("kind") == "brief"]
    confirmed = next((r for r in reversed(confirmations) if r.get("version") == version), None)
    open_now = [c for c in shown if c["status"] == "unknown" and "review" not in c]   # unanswered, nothing to confirm yet
    critical_open = sum(1 for c in open_now if c["impact"] == "high")
    kept_open = sum(1 for c in shown if (c.get("review") or {}).get("decision") == "keep_open")
    counts = {s: sum(1 for c in shown if c["status"] == s) for s in STATUSES}
    return {
        "agent": agent, "ref": profile.ref if profile else None, "commit": graph.get("commit"), "version": version,
        "approval": {"status": "confirmed" if confirmed else ("outdated" if confirmations else "draft"),
                     "by": (confirmed or {}).get("by"), "at": (confirmed or {}).get("at")},
        "drafted": bool(draft), "drafted_by": (draft.get("package") or {}).get("authored_by"),
        "counts": counts, "sections": SECTIONS,
        "readiness": {"open": len(open_now), "critical_open": critical_open, "kept_open": kept_open,
                      "to_review": sum(1 for c in shown if c["needs_review"])},
        "claims": shown, "rejected": rejected,
        "documents": [{k: v for k, v in d.items() if k != "text"} for d in docs],
        "scan": {k: graph.get(k) for k in ("files_read", "skipped_count", "languages", "frameworks", "model_clients",
                                           "limitations", "scanned_at", "tests")},
    }
