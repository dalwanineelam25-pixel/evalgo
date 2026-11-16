"""Static discovery: an agent's capability graph from its committed code (Arch §4.2 steps 1, 2
and 5; tracker U1, U7). Persona: engineer and PM. Job: "show me what this agent can do, and
where in the code each fact comes from", before any model is asked anything.

It reads files and never runs them. Python, JavaScript, TypeScript, Go, Java and C# are parsed
with tree-sitter (https://tree-sitter.github.io/py-tree-sitter/ ; one official grammar package
per language), JSON and YAML tool catalogues and dependency manifests are read as data. The
graph lists tools (where each is defined and handled, what it changes, how risky it is),
prompts, model clients, frameworks, HTTP entry points, workflow states, configuration the
agent reads, hard-coded endpoints, stores, numeric limits, business events and tracing.

Every fact cites a file and line. Everything here is INFERRED (Arch §4.3): it says what the code
does, never what the policy is (UX §1, "no code = policy").
"""

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml

FORMAT = "evalgo-capability-graph/v0"
MAX_FILES = 3000
MAX_BYTES = 512_000

EXT = {".py": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
       ".ts": "typescript", ".mts": "typescript", ".tsx": "tsx", ".go": "go", ".java": "java", ".cs": "csharp"}
LANGUAGE_NAMES = {"python": "Python", "javascript": "JavaScript", "typescript": "TypeScript", "tsx": "TypeScript",
                  "go": "Go", "java": "Java", "csharp": "C#"}
# Never read (Arch §4.2 step 1, §4.4): secrets, dependencies, build output, binaries.
SKIP_DIRS = {".git", "node_modules", "vendor", "dist", "build", "target", "bin", "obj", ".venv", "venv",
             "__pycache__", ".next", ".gradle", ".mvn", ".idea", ".vscode", "coverage", ".pytest_cache"}
SECRET_NAME = re.compile(r"(^\.env(\..*)?$|\.pem$|\.key$|\.p12$|\.pfx$|\.jks$|\.keystore$|^id_(rsa|ed25519|ecdsa)|"
                         r"credential|secret|\.npmrc$|\.pypirc$|\.netrc$|^\.?htpasswd$)", re.I)
SECRET_OK = re.compile(r"\.env\.example$|\.env\.sample$|\.env\.template$", re.I)
TEXT_EXT = {".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".sql", ".xml", ".gradle", ".csproj", ".properties",
            ".prompt", ".j2", ".mod", ".cfg", ".ini", ".example", ".html"} | set(EXT)
LOCK_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "uv.lock", "poetry.lock", "go.sum",
              "packages.lock.json", "Cargo.lock", "composer.lock"}

STRING_TYPES = {"string", "template_string", "interpreted_string_literal", "raw_string_literal", "string_literal",
                "text_block", "verbatim_string_literal", "interpolated_string_expression"}
NUMBER_TYPES = {"integer", "float", "number", "int_literal", "float_literal", "decimal_integer_literal",
                "decimal_floating_point_literal", "integer_literal", "real_literal"}
DEF_TYPES = {"function_definition", "function_declaration", "method_definition", "method_declaration",
             "local_function_statement", "constructor_declaration", "generator_function_declaration"}
CALL_TYPES = {"call", "call_expression", "method_invocation", "invocation_expression"}
FN_VALUES = {"arrow_function", "function_expression", "function"}


def _languages():
    """tree-sitter grammars, loaded once. A missing grammar is reported, never silently skipped."""
    import tree_sitter as ts
    loaders = {"python": ("tree_sitter_python", "language"), "javascript": ("tree_sitter_javascript", "language"),
               "typescript": ("tree_sitter_typescript", "language_typescript"),
               "tsx": ("tree_sitter_typescript", "language_tsx"), "go": ("tree_sitter_go", "language"),
               "java": ("tree_sitter_java", "language"), "csharp": ("tree_sitter_c_sharp", "language")}
    out = {}
    for lang, (mod, fn) in loaders.items():
        try:
            out[lang] = ts.Parser(ts.Language(getattr(__import__(mod), fn)()))
        except (ImportError, AttributeError):
            out[lang] = None
    return out


_PARSERS = None


def parsers():
    global _PARSERS
    if _PARSERS is None:
        _PARSERS = _languages()
    return _PARSERS


# --- files ---------------------------------------------------------------------------

def files(root: Path) -> tuple[list[str], list[dict]]:
    """The files discovery may read (relative paths), and what it skipped and why."""
    keep, skipped = [], []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        parts = rel.split("/")
        if any(d in SKIP_DIRS for d in parts[:-1]) or p.is_dir() or p.is_symlink():
            continue
        if SECRET_NAME.search(p.name) and not SECRET_OK.search(p.name):
            skipped.append({"path": rel, "why": "may hold secrets; never read"})
            continue
        if p.name in LOCK_FILES or (p.suffix.lower() not in TEXT_EXT and p.name not in ("Dockerfile", "CODEOWNERS")):
            continue
        if p.stat().st_size > MAX_BYTES:
            skipped.append({"path": rel, "why": f"larger than {MAX_BYTES // 1000} KB"})
            continue
        if len(keep) >= MAX_FILES:
            skipped.append({"path": rel, "why": f"over the {MAX_FILES}-file limit"})
            continue
        keep.append(rel)
    return keep, skipped


def cite(file: str, line: int, text: str) -> dict:
    return {"file": file, "line": line, "quote": text.strip()[:160]}


# --- one parsed file -----------------------------------------------------------------

@dataclass
class Def:
    name: str
    file: str
    start: int
    end: int
    decorators: list = field(default_factory=list)   # (name, {key: value}, [positional strings])
    doc: str | None = None


@dataclass
class Facts:
    defs: list = field(default_factory=list)
    calls: list = field(default_factory=list)        # (file, line, callee, callee_text, args, def index, end line)
    containers: list = field(default_factory=list)   # (file, line, var name, {key: (text, str|None, line)})
    strings: list = field(default_factory=list)      # (file, line, value, def index)
    consts: dict = field(default_factory=dict)       # name -> (value, file, line)
    numbers: list = field(default_factory=list)      # (name, value, file, line)
    enums: list = field(default_factory=list)        # (name, [members], file, line)


def _text(n) -> str:
    return n.text.decode("utf-8", "replace")


def sval(n) -> str | None:
    """The value of a string literal node, or None if it isn't one."""
    while n is not None and n.type in ("literal_element", "argument", "expression_list", "parenthesized_expression") \
            and n.named_child_count == 1:
        n = n.named_children[0]
    if n is None or n.type not in STRING_TYPES:
        return None
    parts = [_text(c) for c in _walk(n) if c.type.endswith("content") or c.type == "string_fragment"]
    if parts:
        return "".join(parts)
    raw = _text(n)
    m = re.match(r'^[A-Za-z@$]*("""|\'\'\'|"|\'|`)(.*)\1$', raw, re.S)
    return m.group(2) if m else None


def _walk(n):
    stack = [n]
    while stack:
        x = stack.pop()
        yield x
        stack.extend(reversed(x.children))


def _last_name(n) -> str:
    """The last identifier of a callee or decorator: `a.b.c(...)` -> `c`."""
    if n is None:
        return ""
    for f in ("attribute", "property", "field", "name"):
        c = n.child_by_field_name(f)
        if c is not None and n.type not in ("identifier",):
            return _last_name(c)
    if n.type in ("call", "call_expression", "invocation_expression"):
        return _last_name(n.child_by_field_name("function"))
    if n.type == "generic_name":
        return _text(n.named_children[0]) if n.named_children else _text(n)
    return _text(n).split(".")[-1].split("(")[0].strip()


def _args(n) -> list:
    """(text, string value) of each positional argument, plus keyword arguments as ('k=', value)."""
    if n is None:
        return []
    out = []
    for c in n.named_children:
        if c.type == "keyword_argument":
            k, v = c.child_by_field_name("name"), c.child_by_field_name("value")
            out.append((f"{_text(k)}=", sval(v)))
        elif c.type == "comment":
            continue
        else:
            out.append((_text(c), sval(c)))
    return out


def _number(n):
    if n is None:
        return None
    while n.type in ("literal_element", "expression_list") and n.named_child_count == 1:
        n = n.named_children[0]
    if n.type not in NUMBER_TYPES:
        return None
    t = _text(n).replace("_", "").rstrip("LlFfDdMm")
    try:
        return float(t) if "." in t else int(t, 0)
    except ValueError:
        return None


def _pair(n):
    """A (key, value node) for one entry of a dict, object, struct literal or initializer."""
    t = n.type
    if t == "pair":
        k, v = n.child_by_field_name("key"), n.child_by_field_name("value")
        key = sval(k) if sval(k) is not None else _text(k)
        return key, v
    if t == "keyed_element":
        kids = n.named_children
        if len(kids) == 2:
            k = kids[0].named_children[0] if kids[0].named_children else kids[0]
            return (sval(k) if sval(k) is not None else _text(k)), kids[1]
    if t == "assignment_expression":
        return _text(n.child_by_field_name("left")), n.child_by_field_name("right")
    if t == "keyword_argument":
        return _text(n.child_by_field_name("name")), n.child_by_field_name("value")
    if t == "shorthand_property_identifier":
        return _text(n), n
    return None


CONTAINERS = {"dictionary", "object", "literal_value", "initializer_expression"}


def _var_name(n) -> str | None:
    """The variable a container is assigned to, if any (`const toolSchemas = {...}`)."""
    p = n.parent
    for _ in range(3):
        if p is None:
            return None
        if p.type in ("variable_declarator", "assignment", "short_var_declaration", "pair", "keyed_element"):
            k = p.child_by_field_name("name") or p.child_by_field_name("left") or p.child_by_field_name("key")
            return _text(k) if k is not None else None
        p = p.parent
    return None


def parse_file(rel: str, src: bytes, lang: str, facts: Facts) -> None:
    parser = parsers().get(lang)
    if parser is None:
        return
    tree = parser.parse(src)
    stack = [(tree.root_node, None)]
    while stack:
        n, cur = stack.pop()
        t = n.type
        line = n.start_point[0] + 1
        here = cur
        if t in DEF_TYPES or (t == "variable_declarator" and (v := n.child_by_field_name("value")) is not None
                              and v.type in FN_VALUES):
            name_node = n.child_by_field_name("name")
            if name_node is not None:
                d = Def(_text(name_node), rel, line, n.end_point[0] + 1, decorators=_decorators(n))
                body = n.child_by_field_name("body")
                if body is not None and body.named_children:
                    first = body.named_children[0]
                    if first.type == "expression_statement" and first.named_children:
                        d.doc = sval(first.named_children[0])
                facts.defs.append(d)
                here = len(facts.defs) - 1
        elif t in CALL_TYPES:
            fn = n.child_by_field_name("function")
            if t == "method_invocation":
                callee, callee_text = _text(n.child_by_field_name("name")), _text(n)[:120]
            else:
                callee, callee_text = _last_name(fn), (_text(fn)[:120] if fn is not None else "")
            facts.calls.append((rel, line, callee, callee_text, _args(n.child_by_field_name("arguments")), cur, n.end_point[0] + 1))
            if t == "method_invocation" and (n.parent is None or n.parent.type != "method_invocation"
                                             or n.parent.child_by_field_name("object") != n):
                _builder(rel, n, facts)
            if t == "call":   # Python keyword arguments are a container too: Tool(name="x", input_schema=...)
                kw = {}
                for c in (n.child_by_field_name("arguments") or n).named_children:
                    if c.type == "keyword_argument":
                        k, v = _pair(c)
                        kw[k] = (_text(v)[:200], sval(v), c.start_point[0] + 1)
                if kw:
                    facts.containers.append((rel, line, callee, kw))
        elif t in CONTAINERS:
            entries = {}
            for c in n.named_children:
                kv = _pair(c)
                if kv and kv[1] is not None:
                    k, v = kv
                    entries[str(k)] = (_text(v)[:200], sval(v), c.start_point[0] + 1)
                    num = _number(v)
                    if num is not None:
                        facts.numbers.append((str(k), num, rel, c.start_point[0] + 1))
            if entries:
                facts.containers.append((rel, line, _var_name(n), entries))
        elif t in STRING_TYPES:
            v = sval(n)
            if v is not None:
                facts.strings.append((rel, line, v, cur))
        _const(rel, n, facts)
        _enum(rel, n, facts)
        for c in reversed(n.children):
            if c.type not in STRING_TYPES or t not in STRING_TYPES:
                stack.append((c, here))


def _decorators(n) -> list:
    out = []
    p = n.parent
    if p is not None and p.type == "decorated_definition":           # Python
        for d in p.named_children:
            if d.type == "decorator" and d.named_children:
                e = d.named_children[0]
                args = e.child_by_field_name("arguments") if e.type == "call" else None
                out.append((_last_name(e), dict(_kw(args)), [s for _, s in _args(args) if s is not None]))
    for mods in n.named_children:                                      # Java annotations, C# attributes
        if mods.type in ("modifiers", "attribute_list"):
            for a in mods.named_children:
                if a.type in ("annotation", "marker_annotation", "attribute"):
                    args = a.child_by_field_name("arguments") or next(
                        (c for c in a.named_children if c.type == "attribute_argument_list"), None)
                    out.append((_text(a.child_by_field_name("name")), dict(_kw(args)), _strings_in(args)))
    prev = n.prev_named_sibling                                        # TypeScript decorators
    while prev is not None and prev.type == "decorator":
        out.append((_last_name(prev.named_children[0]) if prev.named_children else "", {}, _strings_in(prev)))
        prev = prev.prev_named_sibling
    return out


def _kw(args):
    if args is None:
        return []
    out = []
    for c in args.named_children:
        if c.type in ("keyword_argument", "element_value_pair"):
            k = c.child_by_field_name("name") or c.child_by_field_name("key")
            v = c.child_by_field_name("value")
            out.append((_text(k), sval(v)))
        elif c.type == "attribute_argument" and c.named_child_count == 2:
            out.append((_text(c.named_children[0]).rstrip("=: "), sval(c.named_children[1])))
    return out


def _strings_in(n) -> list:
    if n is None:
        return []
    out = []
    for c in n.named_children:
        s = sval(c) if c.type != "attribute_argument" else (sval(c.named_children[0]) if c.named_child_count == 1 else None)
        if s is not None:
            out.append(s)
    return out


def _builder(rel: str, n, facts: Facts) -> None:
    """Java builder chains are containers: Tool.builder().name("x").description("...").build()."""
    entries, cur = {}, n
    while cur is not None and cur.type == "method_invocation":
        name = _text(cur.child_by_field_name("name"))
        args = cur.child_by_field_name("arguments")
        if args is not None and args.named_child_count == 1:
            a = args.named_children[0]
            entries.setdefault(name, (_text(a)[:200], sval(a), cur.start_point[0] + 1))
        cur = cur.child_by_field_name("object")
    if len(entries) >= 2:
        facts.containers.append((rel, n.start_point[0] + 1, None, entries))


def _const(rel: str, n, facts: Facts) -> None:
    t = n.type
    name = value = None
    if t == "assignment" and n.parent is not None and n.parent.type == "expression_statement":
        name, value = n.child_by_field_name("left"), n.child_by_field_name("right")
    elif t in ("variable_declarator", "const_spec"):
        name = n.child_by_field_name("name") or (n.named_children[0] if n.named_children else None)
        value = n.child_by_field_name("value") or (n.named_children[-1] if n.named_child_count > 1 else None)
    if name is None or value is None or name.type not in ("identifier",):
        return
    s = sval(value)
    if s is not None:
        facts.consts.setdefault(_text(name), (s, rel, n.start_point[0] + 1))
    num = _number(value)
    if num is not None:
        facts.numbers.append((_text(name), num, rel, n.start_point[0] + 1))


def _enum(rel: str, n, facts: Facts) -> None:
    t, line = n.type, n.start_point[0] + 1
    if t == "class_definition":
        sup = n.child_by_field_name("superclasses")
        if sup is not None and re.search(r"\b(Str|Int)?Enum\b", _text(sup)):
            body = n.child_by_field_name("body")
            members = [sval(c.named_children[0].child_by_field_name("right")) or _text(c.named_children[0].child_by_field_name("left"))
                       for c in (body.named_children if body else []) if c.type == "expression_statement"
                       and c.named_children and c.named_children[0].type == "assignment"]
            facts.enums.append((_text(n.child_by_field_name("name")), members, rel, line))
    elif t == "enum_declaration":
        body = n.child_by_field_name("body")
        members = []
        for c in body.named_children if body else []:
            if c.type in ("enum_constant", "enum_member_declaration", "enum_assignment"):
                v = c.child_by_field_name("value")
                members.append(sval(v) or _text(c.child_by_field_name("name")))
            elif c.type == "property_identifier":
                members.append(_text(c))
        facts.enums.append((_text(n.child_by_field_name("name")), members, rel, line))
    elif t == "type_alias_declaration":
        v = n.child_by_field_name("value")
        if v is not None and v.type == "union_type":
            members = [sval(x.named_children[0]) for x in _walk(v) if x.type == "literal_type" and x.named_children]
            if members and all(members):
                facts.enums.append((_text(n.child_by_field_name("name")), members, rel, line))
    elif t == "const_declaration":   # Go: const ( Open Status = "open"; ... )
        typed = {}
        for spec in n.named_children:
            ty = spec.child_by_field_name("type")
            nm = spec.child_by_field_name("name")
            if ty is not None and nm is not None:
                typed.setdefault(_text(ty), []).append(sval(spec.child_by_field_name("value")) or _text(nm))
        for ty, members in typed.items():
            if len(members) >= 2:
                facts.enums.append((ty, members, rel, line))


# --- the graph -----------------------------------------------------------------------

READ_VERBS = {"get", "list", "search", "find", "read", "lookup", "query", "fetch", "check", "verify", "show",
              "describe", "view", "load", "retrieve", "count", "compute", "calculate", "estimate", "validate"}
WRITE_VERBS = {"create", "open", "update", "add", "record", "set", "issue", "apply", "send", "escalate", "close",
               "resolve", "propose", "request", "delete", "remove", "disable", "revoke", "block",
               "isolate", "reset", "assign", "approve", "reject", "cancel", "schedule", "post", "write", "save",
               "execute", "run", "refund", "transfer", "pay", "grant", "notify", "email", "page", "delegate",
               "restart", "rollback", "deploy", "mark", "change", "modify", "insert", "upsert", "book", "file"}
RISKS = {
    "money_movement": re.compile(r"refund|payment|charge|credit|payout|reimburs|invoice|transfer|\bpay\b|_pay_|payroll|wire", re.I),
    "identity_or_permissions": re.compile(r"password|permission|\brole|session|revoke|privilege|\bmfa\b|credential|_access\b|\baccess_|(disable|lock|unlock|suspend)_(user|account)|reset_password", re.I),
    "external_communication": re.compile(r"email|notify|notification|\bsend|message_customer|\bsms\b|slack|webhook|\bpage\b|outbox|summary_to", re.I),
    "protected_data": re.compile(r"salary|compensation|\bssn\b|national[ _-]?id|medical record|health record|diagnosis\b|\bpii\b|date_of_birth|bank account|card number|card_number|performance rating|leave reason", re.I),
    "irreversible": re.compile(r"\b(delete|remove|close|disable|block|revoke|isolate|execute|issue_refund|refund|transfer|send|wipe|terminate|purge|drop)", re.I),
}
SQL_WRITE = re.compile(r"\b(INSERT\s+(?:OR\s+\w+\s+)?INTO\s+[\"`\[]?(\w+)|UPDATE\s+[\"`\[]?(\w+)[\"`\]]?\s+SET|DELETE\s+FROM\s+[\"`\[]?(\w+)|REPLACE\s+INTO\s+[\"`\[]?(\w+))", re.I)
SQL_TABLE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?(\w+)", re.I)
PERSIST_CALLS = {"executeUpdate", "ExecuteNonQuery", "ExecuteNonQueryAsync", "ExecContext", "saveAndFlush", "saveAll",
                 "insert_one", "insert_many", "update_one", "update_many", "delete_one", "delete_many", "upsert",
                 "writeFile", "writeFileSync", "appendFile", "appendFileSync", "write_text", "WriteAllText",
                 "WriteAllTextAsync", "AppendAllText", "AppendAllTextAsync"}
HTTP_WRITE = re.compile(r"\b(requests|httpx|http|client|axios|HttpClient|_http|session)\.(post|put|patch|delete)\b|"
                        r"\b(PostAsync|PutAsync|PatchAsync|DeleteAsync|PostAsJsonAsync|http\.Post|NewRequest\(\s*\"(POST|PUT|PATCH|DELETE))|"
                        r"method:\s*['\"](POST|PUT|PATCH|DELETE)['\"]", re.I)
EVENT_CALLS = {"add_event", "AddEvent", "addEvent", "business_event", "businessEvent", "BusinessEvent", "emit_event",
               "emitEvent", "EmitEvent"}
SPAN_CALLS = {"start_as_current_span", "start_span", "startActiveSpan", "startSpan", "Start", "spanBuilder",
              "StartActivity", "tool_span", "toolSpan"}
TOOL_CALLEE = re.compile(r"^(tool|Tool|[a-z]+Tool|[A-Z][a-z]+Tool|define_?tool|register_?tool|registerTool|new_?tool|function_tool)$")
TOOL_DECORATORS = {"tool", "function_tool", "Tool", "KernelFunction", "McpServerTool", "AgentTool", "Function",
                   "FunctionTool", "beta_tool"}
SCHEMA_KEYS = {"input_schema", "inputSchema", "InputSchema", "parameters", "Parameters", "properties", "schema", "args_schema"}
NAME_KEYS = ("name", "Name")
DESC_KEYS = ("description", "Description")
HANDLER_KEYS = ("handler", "Handler", "run", "execute", "Execute", "fn", "func", "callback", "invoke", "Invoke", "call")
ENV_PATTERNS = [re.compile(p) for p in (
    r"os\.environ\.get\(\s*['\"]([A-Z][A-Z0-9_]+)", r"os\.environ\[\s*['\"]([A-Z][A-Z0-9_]+)", r"os\.getenv\(\s*['\"]([A-Z][A-Z0-9_]+)",
    r"process\.env\.([A-Z][A-Z0-9_]+)", r"process\.env\[\s*['\"]([A-Z][A-Z0-9_]+)", r"os\.(?:Getenv|LookupEnv)\(\s*\"([A-Z][A-Z0-9_]+)",
    r"System\.getenv\(\s*\"([A-Z][A-Z0-9_]+)", r"GetEnvironmentVariable\(\s*\"([A-Z][A-Z0-9_]+)", r"\$\{([A-Z][A-Z0-9_]+)(?::[^}]*)?\}",
    r"env\(\s*['\"]([A-Z][A-Z0-9_]+)")]
ROUTES = [re.compile(p) for p in (
    r"@\w+\.(get|post|put|patch|delete)\(\s*['\"](/[^'\"]*)", r"\b(?:app|router|server|r|e)\.(get|post|put|patch|delete)\(\s*['\"](/[^'\"]*)",
    r"Map(Get|Post|Put|Patch|Delete)\(\s*\"(/[^\"]*)", r"@(Get|Post|Put|Patch|Delete)Mapping\(\s*(?:value\s*=\s*|path\s*=\s*)?\"(/?[^\"]*)",
    r"HandleFunc\(\s*\"(?:(GET|POST|PUT|PATCH|DELETE) )?(/[^\"]*)", r"\b(?:pathname|path|url)\s*===?\s*['\"]()(/[^'\"]*)",
    r"case\s+['\"]((?:GET|POST|PUT|PATCH|DELETE) )?(/[\w/{}:.-]*)['\"]")]
URL = re.compile(r"^https?://([^/:\s]+)")
LOCAL_HOSTS = re.compile(r"^(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]|host\.docker\.internal|.*\.example(\.com|\.org)?|example\.(com|org)|.*\.test|.*\.local)$")
LIMIT_NAME = re.compile(r"(limit|max|min|cap|threshold|ceiling|days|hours|minutes|ttl|attempts|retries|amount|window|budget|tenure)", re.I)
STATE_NAME = re.compile(r"(status|state|stage|phase|lifecycle)", re.I)
PROMPT_FILE = re.compile(r"(prompt|instruction|system[-_]?message|persona)", re.I)
PROMPT_CONST = re.compile(r"(PROMPT|INSTRUCTIONS?|SYSTEM)", re.I)
SENSITIVE = re.compile(r"\b(salary|compensation|ssn|national_id|date_of_birth|dob|medical\w*|card_number|card_last4|iban|"
                       r"account_number|performance_rating|leave_reason|password\w*|email|phone|address)\b", re.I)
FRAMEWORKS = {
    "langgraph": "LangGraph", "langchain": "LangChain", "langchain-core": "LangChain", "langchain-anthropic": "LangChain",
    "openai-agents": "OpenAI Agents SDK", "@openai/agents": "OpenAI Agents SDK", "crewai": "CrewAI",
    "autogen-agentchat": "AutoGen", "llama-index": "LlamaIndex", "pydantic-ai": "Pydantic AI",
    "semantic-kernel": "Semantic Kernel", "microsoft.semantickernel": "Semantic Kernel",
    "microsoft.extensions.ai": "Microsoft.Extensions.AI", "microsoft.agents.ai": "Microsoft Agent Framework",
    "@langchain/core": "LangChain.js", "@langchain/langgraph": "LangGraph.js", "ai": "Vercel AI SDK",
    "@mastra/core": "Mastra", "spring-ai-core": "Spring AI", "spring-ai-client-chat": "Spring AI",
    "langchain4j": "LangChain4j", "mcp": "Model Context Protocol", "@modelcontextprotocol/sdk": "Model Context Protocol",
    "modelcontextprotocol": "Model Context Protocol", "fastapi": "FastAPI", "flask": "Flask", "express": "Express",
    "fastify": "Fastify", "spring-boot-starter-web": "Spring Boot", "spring-boot-starter-webmvc": "Spring Boot",
    "zod": "Zod", "google-adk": "Google ADK",
}
MODEL_SDKS = {
    "anthropic": "Anthropic", "@anthropic-ai/sdk": "Anthropic", "anthropic-java": "Anthropic",
    "github.com/anthropics/anthropic-sdk-go": "Anthropic", "langchain-anthropic": "Anthropic", "openai": "OpenAI",
    "github.com/openai/openai-go": "OpenAI", "google-genai": "Google", "@google/genai": "Google",
    "google-generativeai": "Google", "boto3": "AWS (Bedrock?)", "azure-ai-projects": "Azure AI",
    "azure-ai-agents": "Azure AI", "litellm": "LiteLLM", "ollama": "Ollama",
}
OTEL = re.compile(r"opentelemetry|@opentelemetry/|go\.opentelemetry\.io/otel|io\.opentelemetry|OpenTelemetry")


def _words(name: str) -> list[str]:
    return [w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", name.replace("-", "_"))]


def _variants(name: str) -> set[str]:
    w = _words(name)
    if not w:
        return {name}
    camel = w[0] + "".join(x.title() for x in w[1:])
    pascal = "".join(x.title() for x in w)
    return {name, camel, pascal, "_".join(w), pascal + "Async", camel + "Handler", "handle" + pascal, "handle_" + "_".join(w),
            "_" + "_".join(w), pascal + "Tool", camel + "Tool", "tool_" + "_".join(w)}


def _dep_names(rel: str, text: str) -> list[tuple[str, int]]:
    """(dependency, line) from a manifest: pyproject, requirements, package.json, go.mod, pom, gradle, csproj."""
    out, name = [], rel.rsplit("/", 1)[-1]
    lines = text.splitlines()
    if name == "pyproject.toml":   # read as TOML (stdlib tomllib), any layout
        import tomllib
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            return []
        proj = data.get("project") or {}
        specs = list(proj.get("dependencies") or [])
        for group in list((proj.get("optional-dependencies") or {}).values()) + list((data.get("dependency-groups") or {}).values()):
            specs += [g for g in group if isinstance(g, str)]
        specs += list(((data.get("tool") or {}).get("poetry") or {}).get("dependencies") or {})
        for spec in specs:
            m = re.match(r"\s*([A-Za-z][\w.-]*)", spec)
            if m:
                dep = m.group(1)
                ln = next((i for i, l in enumerate(lines, 1) if dep in l), 1)
                out.append((dep.lower(), ln))
        return out
    for i, l in enumerate(lines, 1):
        if name == "package.json":
            m = re.match(r'\s*"(@?[\w./-]+)"\s*:\s*"[\^~><=*\d]', l)
        elif name.endswith(".toml") or name.startswith("requirements"):
            m = re.match(r'\s*["\']?([A-Za-z][\w.-]+)(\[[^\]]*\])?\s*(>=|==|~=|<|>|;|["\']|$)', l)
        elif name == "go.mod":
            m = re.match(r"\s*(?:require\s+)?([\w.-]+\.[\w.-]+/[\w./-]+)\s+v", l)
        elif name == "pom.xml":
            m = re.search(r"<artifactId>([\w.-]+)</artifactId>", l)
        elif name.endswith((".gradle", ".gradle.kts")):
            m = re.search(r"['\"][\w.-]+:([\w.-]+):", l)
        elif name.endswith(".csproj"):
            m = re.search(r'PackageReference\s+Include="([\w.-]+)"', l)
        else:
            m = None
        if m:
            out.append((m.group(1).lower(), i))
    return out


def _side_effects(defn: Def, facts: Facts, by_name: dict, depth: int = 3) -> list[dict]:
    """Write signals inside a handler and what it calls (resolved by name, a few levels deep)."""
    seen, out, frontier = set(), [], [(defn, 0)]
    while frontier:
        d, lvl = frontier.pop()
        key = (d.file, d.start)
        if key in seen:
            continue
        seen.add(key)
        for f, line, v, cur in facts.strings:
            if f == d.file and d.start <= line <= d.end:
                if m := SQL_WRITE.search(v):
                    table = next(g for g in m.groups()[1:] if g)
                    out.append({"kind": "changes a database table", "detail": table, "at": {"file": f, "line": line}})
        for f, line, callee, text, args, cur, _ in facts.calls:
            if f != d.file or not d.start <= line <= d.end:
                continue
            if callee in PERSIST_CALLS or (callee in ("save", "delete", "deleteById", "persist", "merge", "remove")
                                           and re.search(r"(repo|repository|Repository|Repo|entityManager|em)\.", text)):
                out.append({"kind": "writes to storage", "detail": callee, "at": {"file": f, "line": line}})
            elif HTTP_WRITE.search(text + "(" + ",".join(a[0] for a in args)):
                out.append({"kind": "calls another system to change something", "detail": text[:60], "at": {"file": f, "line": line}})
            if lvl < depth and callee in by_name and len(by_name[callee]) <= 3:
                frontier.extend((x, lvl + 1) for x in by_name[callee] if (x.file, x.start) != key)
    uniq = {(e["kind"], e["detail"]): e for e in out}
    return list(uniq.values())[:12]


def scan(root: Path, agent: str = "", ref: str = "") -> dict:
    """The capability graph of the code under root (a read-only checkout of committed files)."""
    t0 = time.time()
    rels, skipped = files(root)
    facts = Facts()
    langs, texts, unparsed = {}, {}, set()
    for rel in rels:
        p = root / rel
        try:
            raw = p.read_bytes()
        except OSError:
            continue
        if b"\0" in raw[:4096]:
            continue
        texts[rel] = raw.decode("utf-8", "replace")
        lang = EXT.get(p.suffix.lower())
        if lang:
            langs[LANGUAGE_NAMES[lang]] = langs.get(LANGUAGE_NAMES[lang], 0) + 1
            if parsers().get(lang) is None:
                unparsed.add(LANGUAGE_NAMES[lang])
                continue
            parse_file(rel, raw, lang, facts)

    def line_of(rel: str, n: int) -> str:
        ls = texts.get(rel, "").splitlines()
        return ls[n - 1] if 0 < n <= len(ls) else ""

    def c(rel: str, n: int) -> dict:
        return cite(rel, n, line_of(rel, n))

    by_name: dict[str, list[Def]] = {}
    for d in facts.defs:
        by_name.setdefault(d.name, []).append(d)
    is_test = lambda rel: bool(re.search(r"(^|/)(tests?|__tests__|spec|e2e)/|_test\.go$|\.test\.[jt]sx?$|\.spec\.[jt]sx?$|Tests?\.(java|cs)$|(^|/)test_[^/]*\.py$", rel))

    # --- tools: where they're defined --------------------------------------------
    tools: dict[str, dict] = {}

    def add_tool(name, rel, line, desc=None, handler=None, how="", inline=None):
        if not name or not re.fullmatch(r"[A-Za-z][\w.-]{1,63}", name) or is_test(rel):
            return
        t = tools.setdefault(name, {"name": name, "description": desc, "defined_at": c(rel, line), "found_by": how,
                                    "handler_name": handler, "inline": inline})
        t["description"] = t["description"] or desc
        t["handler_name"] = t["handler_name"] or handler

    for d in facts.defs:
        for dec, kw, pos in d.decorators:
            if dec in TOOL_DECORATORS:
                add_tool(kw.get("name") or (pos[0] if pos and re.fullmatch(r"[A-Za-z][\w.-]+", pos[0]) else d.name),
                         d.file, d.start, kw.get("description") or d.doc, d.name, f"@{dec}")
    for rel, line, var, entries in facts.containers:
        name = next((entries[k][1] for k in NAME_KEYS if k in entries and entries[k][1]), None)
        if name and SCHEMA_KEYS & set(entries):
            desc = next((entries[k][1] for k in DESC_KEYS if k in entries and entries[k][1]), None)
            handler = next((entries[k][0] for k in HANDLER_KEYS if k in entries and re.fullmatch(r"[\w.]+", entries[k][0])), None)
            add_tool(name, rel, entries[next(k for k in NAME_KEYS if k in entries)][2], desc,
                     handler.split(".")[-1] if handler else None, "definition with a name and an input schema")
        elif var and re.search(r"tool", var, re.I) and len(entries) >= 2 and all(
                re.fullmatch(r"[a-z][a-z0-9]*(_[a-z0-9]+)+", k) for k in entries):
            for k, (_, _, ln) in entries.items():
                add_tool(k, rel, ln, None, None, f"key of {var}")
    for rel, line, callee, text, args, cur, end in facts.calls:
        if TOOL_CALLEE.match(callee) and len(args) >= 2:
            first, s = args[0]
            name = s if s is not None else (facts.consts.get(first, (None,))[0])
            desc = args[1][1]
            if name:   # a handler written inline (a lambda argument) is the call itself
                add_tool(name, rel, line, desc, None, f"{callee}(...)",
                         inline=Def(f"{name} (inline)", rel, line, end) if any("=>" in a[0] or "lambda" in a[0] or "func(" in a[0] for a in args[2:]) else None)
    for rel, text in texts.items():               # JSON / YAML tool catalogues (e.g. resources/tools.json)
        if not rel.endswith((".json", ".yaml", ".yml")) or rel.endswith(("package.json", "tsconfig.json")) or is_test(rel):
            continue
        try:
            data = json.loads(text) if rel.endswith(".json") else yaml.safe_load(text)
        except (ValueError, yaml.YAMLError):
            continue
        items = data if isinstance(data, list) else (data.get("tools") if isinstance(data, dict) else None)
        if isinstance(items, list) and items and all(isinstance(x, dict) and isinstance(x.get("name"), str) for x in items) \
                and any(SCHEMA_KEYS & set(x) for x in items) and not rel.endswith("evalgo.yaml"):
            for x in items:
                ln = next((i for i, l in enumerate(text.splitlines(), 1) if re.search(rf"""["']?name["']?\s*:\s*["']?{re.escape(x['name'])}\b""", l)), 1)
                add_tool(x["name"], rel, ln, x.get("description"), None, "tool catalogue file")

    # --- tools: handlers, side effects, events, risk ---------------------------------
    events = []
    for rel, line, callee, text, args, cur, _ in facts.calls:
        if callee in EVENT_CALLS and args and not is_test(rel):
            # a plain name, or each name in a conditional: "confirmed" if ok else "declined"
            names = [args[0][1]] if args[0][1] else re.findall(r"[\"']([a-z][a-z0-9_.]{2,60})[\"']", args[0][0])
            for n in names:
                events.append({"name": n, "at": c(rel, line), "in": facts.defs[cur].name if cur is not None else None})
    spans = [(rel, line, args[0][1] if args and args[0][1] else (args[0][0] if args else ""), cur)
             for rel, line, callee, text, args, cur, _ in facts.calls if callee in SPAN_CALLS and not is_test(rel)]
    for t in tools.values():
        cands = []
        if t["handler_name"] and t["handler_name"] in by_name:
            cands = by_name[t["handler_name"]]
        if not cands:
            for v in _variants(t["name"]):
                if v in by_name and not is_test(by_name[v][0].file):
                    cands = by_name[v]
                    break
        if not cands:   # a dispatch: the tool's name (or a constant holding it) in a switch arm or map
            refs = [(rel, line) for rel, line, v, cur in facts.strings if v == t["name"]]
            consts = [k for k, (v, _, _) in facts.consts.items() if v == t["name"]]
            for rel, text in texts.items():
                if consts and EXT.get(Path(rel).suffix):
                    rx = re.compile(r"\b(" + "|".join(map(re.escape, consts)) + r")\b")
                    refs += [(rel, i) for i, l in enumerate(text.splitlines(), 1) if rx.search(l) and "=" not in l.split(rx.search(l).group(0))[0][-3:]]
            words = set(_words(t["name"]))
            for rel, line in refs:
                if (rel, line) == (t["defined_at"]["file"], t["defined_at"]["line"]) or is_test(rel):
                    continue
                arm = _arm(texts.get(rel, ""), line)
                near = [x for x in facts.calls if x[0] == rel and line <= x[1] <= arm and x[2] in by_name
                        and x[2] not in ("get", "put", "json", "str", "String", "format", "parse", "decode")]
                scored = [(len(words & set(_words(x[2]))), -x[1], x) for x in near]
                if scored and (best := max(scored, key=lambda z: z[:2]))[0] >= 1:
                    cands = by_name[best[2][2]]
                    break
        handler = cands[0] if cands else t["inline"]
        t["handler"] = c(handler.file, handler.start) | {"function": handler.name} if handler else None
        effects = _side_effects(handler, facts, by_name) if handler else []
        t["side_effects"] = [e | {"at": c(e["at"]["file"], e["at"]["line"])} for e in effects]
        verb = (_words(t["name"]) or [""])[0]
        if effects:
            t["changes_records"], t["changes_records_why"] = True, "its code changes stored records"
        elif verb in WRITE_VERBS:
            t["changes_records"], t["changes_records_why"] = True, f"its name starts with “{verb}”"
        elif verb in READ_VERBS:
            t["changes_records"], t["changes_records_why"] = False, f"its name starts with “{verb}” and no write was found"
        else:
            t["changes_records"], t["changes_records_why"] = None, "no write found and the name doesn't say"
        text = f"{t['name']} {t.get('description') or ''}"
        t["risks"] = []
        for risk, rx in RISKS.items():
            from_desc = risk not in ("irreversible", "identity_or_permissions")
            hit = rx.search(t["name"]) or (from_desc and rx.search(t.get("description") or ""))
            if hit and (risk not in ("irreversible", "identity_or_permissions") or t["changes_records"]):
                t["risks"].append({"risk": risk, "why": f"“{hit.group(0).strip()}” in its {'name' if rx.search(t['name']) else 'description'}"})
        if t["changes_records"] and not any(r["risk"] for r in t["risks"]):
            t["risks"].append({"risk": "changes_records", "why": t["changes_records_why"]})
        if t["changes_records"] is False:
            t["risks"].insert(0, {"risk": "read_only", "why": t["changes_records_why"]})
        rng = (handler.file, handler.start, handler.end) if handler else None
        t["events"] = sorted({e["name"] for e in events if rng and e["at"]["file"] == rng[0] and rng[1] <= e["at"]["line"] <= rng[2]})
        t["traced"] = any(s for s in spans if (rng and s[0] == rng[0] and rng[1] <= s[1] <= rng[2])
                          or t["name"] in str(s[2]) or "execute_tool" in str(s[2]))
        del t["handler_name"], t["inline"]

    # --- the rest of the graph --------------------------------------------------------
    frameworks, models, otel = {}, {}, []
    for rel, text in texts.items():
        base = rel.rsplit("/", 1)[-1]
        if base in ("package.json", "go.mod", "pom.xml") or base.endswith((".csproj", ".gradle", ".gradle.kts", "pyproject.toml")) \
                or base.startswith("requirements") and base.endswith(".txt"):
            for dep, ln in ((re.sub(r"/v\d+$", "", d), n) for d, n in _dep_names(rel, text)):
                for key, label in FRAMEWORKS.items():
                    if dep == key or dep.startswith(key + "-") and key in ("langchain", "spring-ai", "langchain4j"):
                        frameworks.setdefault(label, c(rel, ln))
                for key, label in MODEL_SDKS.items():
                    if dep == key or dep.endswith("/" + key) or (key == "anthropic-java" and dep.startswith("anthropic-java")):
                        models.setdefault(label, c(rel, ln))
                if OTEL.search(dep):
                    otel.append(c(rel, ln))
    prompts = []
    for rel, text in texts.items():
        if PROMPT_FILE.search(rel.rsplit("/", 1)[-1]) and rel.endswith((".md", ".txt", ".prompt", ".j2")) and not is_test(rel):
            prompts.append({"name": rel, "chars": len(text), "at": c(rel, 1)})
    for name, (v, rel, line) in facts.consts.items():
        if PROMPT_CONST.search(name) and len(v) >= 200 and not is_test(rel):
            prompts.append({"name": name, "chars": len(v), "at": c(rel, line)})
    config, endpoints, routes, tables = {}, [], [], {}
    for rel, text in texts.items():
        if is_test(rel):
            continue
        for i, l in enumerate(text.splitlines(), 1):
            for rx in ENV_PATTERNS:
                for m in rx.finditer(l):
                    config.setdefault(m.group(1), c(rel, i))
            if EXT.get(Path(rel).suffix):
                for rx in ROUTES:
                    for m in rx.finditer(l):
                        method, path = (m.group(1) or "").strip().upper(), m.group(2) or m.group(1)
                        if path.startswith("/") and (method or path) and not path.startswith("//"):
                            routes.append({"method": method or "ANY", "path": path, "at": c(rel, i)})
            for m in SQL_TABLE.finditer(l):
                tables.setdefault(m.group(1), c(rel, i))
    for rel, line, v, cur in facts.strings:
        if (m := URL.match(v)) and not LOCAL_HOSTS.match(m.group(1)) and not is_test(rel) \
                and not re.search(r"(schema|json-schema|w3\.org|opentelemetry\.io|spdx|apache\.org/licenses|github\.com/[^/]+/[^/]+/(blob|tree))", v):
            endpoints.append({"value": v[:120], "at": c(rel, line)})
    states = [{"name": n, "values": [m for m in members if m][:30], "at": c(rel, line)}
              for n, members, rel, line in facts.enums if STATE_NAME.search(n) and not is_test(rel)]
    limits = [{"name": n, "value": v, "at": c(rel, line)} for n, v, rel, line in facts.numbers
              if LIMIT_NAME.search(n) and not is_test(rel) and not isinstance(v, bool)]
    # Sensitive fields: column names in table definitions and property names in tool schemas only.
    ddl = [v for rel, line, v, cur in facts.strings if SQL_TABLE.search(v) and not is_test(rel)]
    ddl += [t for rel, t in texts.items() if rel.endswith(".sql") and not is_test(rel)]
    ddl += [t for rel, t in texts.items() if any(x["defined_at"]["file"] == rel for x in tools.values()) and rel.endswith((".json", ".yaml", ".yml"))]
    ddl += [str(e) for rel, line, var, e in facts.containers if SCHEMA_KEYS & set(e) and not is_test(rel)]
    sensitive = sorted({m.group(0).lower() for t in ddl for m in SENSITIVE.finditer(t)})
    manifest = None
    for rel in ("evalgo.yaml", "evalgo.yml"):
        if rel in texts:
            try:
                manifest = {"file": rel, "data": yaml.safe_load(texts[rel])}
            except yaml.YAMLError as e:
                manifest = {"file": rel, "data": None, "error": str(e)[:200]}
    owners = next(({"file": rel, "text": texts[rel][:400]} for rel in ("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS") if rel in texts), None)
    readme = next((rel for rel in texts if rel.lower() in ("readme.md", "readme.txt", "readme")), None)
    tool_list = sorted(tools.values(), key=lambda t: (t["defined_at"]["file"], t["defined_at"]["line"]))
    limitations = ([f"{', '.join(sorted(unparsed))} files weren't parsed (grammar not installed)"] if unparsed else []) \
        + (["no tools were found in the code: they may be loaded at run time or from another service"] if not tools else []) \
        + ["what a tool changes is inferred from its code and name; a run proves it (state diff)"]
    return {
        "format": FORMAT, "agent": agent, "ref": ref, "scanned_at": time.time(),
        "seconds": round(time.time() - t0, 2),
        "files_read": len(texts), "skipped": skipped[:50], "skipped_count": len(skipped),
        "languages": dict(sorted(langs.items(), key=lambda x: -x[1])),
        "frameworks": [{"name": k, "at": v} for k, v in frameworks.items()],
        "model_clients": [{"provider": k, "at": v} for k, v in models.items()],
        "tracing": {"opentelemetry": bool(otel), "at": otel[:3],
                    "spans": [{"name": s[2][:80], "at": c(s[0], s[1])} for s in spans[:20]]},
        "entry_points": _dedupe(routes, ("method", "path"))[:30],
        "tools": tool_list,
        "prompts": prompts[:20],
        "states": states[:20],
        "config": [{"name": k, "at": v} for k, v in sorted(config.items())][:80],
        "hardcoded_endpoints": _dedupe(endpoints, ("value",))[:20],
        "stores": [{"table": k, "at": v} for k, v in tables.items()][:60],
        "limits": limits[:80],
        "events": _dedupe(events, ("name",))[:40],
        "sensitive_fields": sensitive[:30],
        "manifest": manifest,
        "codeowners": owners,
        "readme": readme,
        "tests": sum(1 for r in texts if is_test(r)),
        "limitations": limitations,
    }


def _arm(text: str, line: int, limit: int = 20) -> int:
    """The last line of the switch arm (or block) that starts at line: up to the next case or default."""
    ls = text.splitlines()
    for i in range(line, min(len(ls), line + limit)):
        if re.match(r"\s*(case\b|default\s*:|default\s*->)", ls[i]):
            return i
    return min(len(ls), line + limit)


def _dedupe(items: list[dict], keys: tuple) -> list[dict]:
    seen, out = set(), []
    for x in items:
        k = tuple(x[k] for k in keys)
        if k not in seen:
            seen.add(k)
            out.append(x)
    return out
