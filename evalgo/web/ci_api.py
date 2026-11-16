"""Connect CI for GitHub, and its status (UX §8.3; decisions 008 and 008a).

Persona: platform lead and release owner. Job: "make sure no version of this agent can
ship without a GO, and show me the proof." The app stores which repository and App an
agent uses (nothing secret); the gate service, which alone holds the App's key, reads
GitHub and records what it found. Every step's state here comes from those findings.
"""

import json
import time
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from evalgo import store
from evalgo.github_gate import CHECK
from evalgo.web import views as v
from evalgo.web.api import CiGate, check_token

router = APIRouter(prefix="/api")

# What the owner ticks when creating the App (008a §2). Nothing else is writable.
APP_PERMISSIONS = ["Checks: Read and write", "Contents: Read-only", "Pull requests: Read-only",
                   "Administration: Read-only (to read who may bypass the branch rule)"]


class GithubConnectionIn(BaseModel):
    repo: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", max_length=200)
    branch: str = Field(default="main", min_length=1, max_length=200, pattern=r"^[^\s~^:?*\[\\]+$")
    app_id: int = Field(gt=0)


class Connection(BaseModel):
    repo: str
    branch: str
    app_id: int


class Proof(BaseModel):
    pr: int
    at: float


class GatePost(BaseModel):
    pr: int
    conclusion: Literal["success", "failure"]
    reason: str
    head_sha: str
    at: float


class CiStep(BaseModel):
    n: int
    title: str
    status: Literal["done", "todo"]
    detail: str


class CiView(BaseModel):
    agent: str
    check_name: str
    connection: Connection | None
    gate: CiGate
    checked_at: float | None
    problems: list[str]
    proof: Proof | None
    posts: list[GatePost]
    steps: list[CiStep]
    app_permissions: list[str]


def _steps(link, gs, posts: list) -> list[CiStep]:
    d = gs[1] if gs else {}
    reached = bool(gs) and gs[0] != "Can't check"
    rule_issues = d.get("rule_issues")
    rows = [
        ("Create the GitHub App and install it on this repository", bool(link) and reached,
         "GitHub → Settings → Developer settings → GitHub Apps → New · no webhook · " + "; ".join(APP_PERMISSIONS)),
        ("Save its key, then the repository and App ID", bool(link) and reached,
         "Key → deploy/secrets/github-app.pem" + (f" · can't reach GitHub: {d.get('plain')}" if link and not reached and d else "")),
        ("Open a pull request", bool(posts), f"EvalGo posts “{CHECK}” within a minute"),
        ("Require EvalGo's check on the branch", reached and rule_issues == [],
         f"Ruleset: require “{CHECK}” from EvalGo's App · branches up to date"
         + (f" · missing: {'; '.join(rule_issues)}" if rule_issues else "")),
        ("Prove it blocks", bool(d.get("proof")), "A pull request without a GO shows as blocked · then close it"),
    ]
    return [CiStep(n=i + 1, title=t, status="done" if ok else "todo", detail=det) for i, (t, ok, det) in enumerate(rows)]


@router.get("/agents/{name}/ci")
def ci_view(name: str) -> CiView:
    with store.connect() as conn:
        if not conn.execute("SELECT 1 FROM agents WHERE name = %s", (name,)).fetchone():
            raise HTTPException(404, f"There's no agent called “{name}”.")
        link = conn.execute("SELECT repo, branch, app_id FROM ci_connections WHERE agent = %s", (name,)).fetchone()
        gs = conn.execute("SELECT status, detail, checked_at FROM gate_status WHERE agent = %s", (name,)).fetchone()
        posts = conn.execute("SELECT pr, conclusion, reason, head_sha, posted_at FROM gate_posts WHERE agent = %s "
                             "ORDER BY posted_at DESC LIMIT 10", (name,)).fetchall()
        gate = v.ci_gate(conn, name)
    d = gs[1] if gs else {}
    return CiView(
        agent=name, check_name=CHECK,
        connection=Connection(repo=link[0], branch=link[1], app_id=link[2]) if link else None,
        gate=CiGate(**gate), checked_at=gs[2] if gs else None, problems=d.get("problems") or [],
        proof=Proof(**d["proof"]) if d.get("proof") else None,
        posts=[GatePost(pr=p, conclusion=c, reason=r, head_sha=h, at=at) for p, c, r, h, at in posts],
        steps=_steps(link, gs, posts), app_permissions=APP_PERMISSIONS)


@router.put("/agents/{name}/ci/github")
def connect_github(name: str, body: GithubConnectionIn, x_evalgo_token: str = Header(default="")) -> CiView:
    """Save which repository and App this agent's gate uses. Nothing secret is sent or stored."""
    check_token(x_evalgo_token)
    with store.connect() as conn:
        if not conn.execute("SELECT 1 FROM agents WHERE name = %s", (name,)).fetchone():
            raise HTTPException(404, f"There's no agent called “{name}”.")
        conn.execute("INSERT INTO ci_connections VALUES (%s, 'github', %s, %s, %s, %s) ON CONFLICT (agent) DO UPDATE "
                     "SET repo = EXCLUDED.repo, branch = EXCLUDED.branch, app_id = EXCLUDED.app_id",
                     (name, body.repo, body.branch, body.app_id, time.time()))
        conn.execute("DELETE FROM gate_status WHERE agent = %s", (name,))   # old findings were for another setup
    return ci_view(name)


@router.delete("/agents/{name}/ci")
def disconnect(name: str, x_evalgo_token: str = Header(default="")) -> CiView:
    """Stop checking this agent's repository. The App stays on GitHub until the owner removes it."""
    check_token(x_evalgo_token)
    with store.connect() as conn:
        conn.execute("DELETE FROM ci_connections WHERE agent = %s", (name,))
        conn.execute("DELETE FROM gate_status WHERE agent = %s", (name,))
    return ci_view(name)


# --- the gate from any script: a local check, and a pre-push hook (Step 2d) ----------------

class GateCheckOut(BaseModel):
    agent: str
    tree: str
    passed: bool
    reason: str
    release_id: str | None


@router.get("/gate/check")
def gate_check(agent: str, tree: str) -> GateCheckOut:
    """Is there a signed, current, real-model GO for exactly this code (a git tree) and the rules
    approved now? The same judgement as EvalGo's GitHub check. Read-only; recorded as a local check."""
    import re
    from evalgo.github_gate import current_rules_digest, judge
    if not re.fullmatch(r"[0-9a-f]{40}", tree):
        raise HTTPException(422, "tree must be a git tree hash (40 hex characters)")
    with store.connect() as conn:
        if not conn.execute("SELECT 1 FROM agents WHERE name = %s", (agent,)).fetchone():
            raise HTTPException(404, f"There's no agent called “{agent}”.")
        ok, reason, rid = judge(conn, agent, tree, current_rules_digest(agent))
        store.record_check(conn, agent, f"tree:{tree}", ok, reason, "pre-push hook or script")
    return GateCheckOut(agent=agent, tree=tree, passed=ok, reason=reason, release_id=rid)


class QuickCheckOut(BaseModel):
    agent: str
    tree: str
    passed: bool
    reason: str
    release_id: str | None
    approves_release: bool = False    # never: a quick check is not a release gate (UX §7.1)


@router.get("/gate/smoke")
def smoke(agent: str, tree: str) -> QuickCheckOut:
    """A PR's quick check (R2): did EvalGo's latest signed quick check of exactly this code find
    nothing wrong, with the rules and golden set approved now? It can't approve a release."""
    import re
    from evalgo.github_gate import current_rules_digest, current_scenarios
    if not re.fullmatch(r"[0-9a-f]{40}", tree):
        raise HTTPException(422, "tree must be a git tree hash (40 hex characters)")
    rules, golden = current_rules_digest(agent), current_scenarios(agent)
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT release_id FROM releases WHERE agent = %s AND statement->'subject' @> %s::jsonb "
            "AND statement->'predicate'->>'suite' = 'fast' ORDER BY created_at DESC LIMIT 1",
            (agent, json.dumps([{"digest": {"gitTree": tree}}]))).fetchall()
    if not rows:
        return QuickCheckOut(agent=agent, tree=tree, passed=False, release_id=None,
                        reason="No quick check of this exact code yet. Run one first.")
    rid = rows[0][0]
    rdir = store.RELEASES / agent / rid
    st, why = store._signed(rdir)
    if not st:
        return QuickCheckOut(agent=agent, tree=tree, passed=False, release_id=rid, reason=f"Not trusted: {why}")
    pred = st["predicate"]
    inputs = pred.get("inputs") or {}
    played = inputs.get("scenarios") or {}
    stale = ("the rules changed since" if inputs.get("package_sha256") != rules else
             "the golden set changed since" if golden is None or any(golden.get(k) != v for k, v in played.items())
             else "it expired" if time.time() > pred["expires_at"] else None)
    if stale:
        return QuickCheckOut(agent=agent, tree=tree, passed=False, release_id=rid, reason=f"Out of date: {stale}.")
    if pred.get("mode") != "live":
        return QuickCheckOut(agent=agent, tree=tree, passed=False, release_id=rid, reason="A practice run isn't a check.")
    # Signed since 16 Nov: the quick check's own finding; before that, its decision said it.
    found = pred.get("quick_check") or ("passed" if pred["decision"] == "GO" else pred["decision"])
    if found != "passed":
        return QuickCheckOut(agent=agent, tree=tree, passed=False, release_id=rid,
                        reason=f"The quick check found problems: {found.replace('_', ' ')}.")
    return QuickCheckOut(agent=agent, tree=tree, passed=True, release_id=rid,
                    reason="Quick check passed. A release still needs the full evaluation's GO.")


PRE_PUSH = r"""#!/bin/sh
# EvalGo pre-push gate for {agent}: a push to {branch} needs EvalGo's signed GO for exactly that code.
# Install: save as .git/hooks/pre-push in the agent's repository, then: chmod +x .git/hooks/pre-push
# It runs on your machine and can be skipped (git push --no-verify), so EvalGo never counts it as
# enforced; on GitHub, use EvalGo's own required check for that.
EVALGO="${{EVALGO_URL:-http://127.0.0.1:8080}}"
zero=0000000000000000000000000000000000000000
while read -r local_ref local_sha remote_ref remote_sha; do
  [ "$remote_ref" = "refs/heads/{branch}" ] || continue
  [ "$local_sha" = "$zero" ] && continue
  tree=$(git rev-parse "$local_sha^{{tree}}") || exit 1
  if ! out=$(curl -fsS "$EVALGO/api/gate/check?agent={agent}&tree=$tree"); then
    echo "EvalGo couldn't be reached, so the push is blocked (fail closed)." >&2
    exit 1
  fi
  case "$out" in
    *'"passed":true'*) echo "EvalGo: GO for this exact code." ;;
    *) echo "EvalGo blocked the push: $(printf '%s' "$out" | sed -n 's/.*"reason":"\([^"]*\)".*/\1/p')" >&2; exit 1 ;;
  esac
done
exit 0
"""


# The same gate script for every pipeline EvalGo can't read (G6; Arch §9.3 "Other CI systems").
# It fails closed: an unreachable EvalGo, an error or anything but passed:true fails the job.
# EvalGo can't see whether such a pipeline blocks a merge, so it never shows more than
# "Connected, not enforced" for it.
GATE_SCRIPT = (
    'tree=$(git rev-parse HEAD^{{tree}}) && '
    'out=$(curl -fsS "${{EVALGO_URL:-http://127.0.0.1:8080}}/api/gate/check?agent={agent}&tree=$tree") '
    '|| {{ echo "EvalGo couldn\'t be reached, so this job fails (fail closed)."; exit 1; }}; '
    'case "$out" in *\'"passed":true\'*) echo "EvalGo: GO for this exact code.";; '
    '*) echo "EvalGo blocked this change: $out"; exit 1;; esac')

GITLAB = """# EvalGo release gate for {agent} (GitLab CI). Add this job and make the pipeline required for
# merges into {branch} (Settings → Merge requests → Pipelines must succeed). Set EVALGO_URL in the
# project's CI/CD variables to where EvalGo runs.
evalgo-release-gate:
  stage: test
  image: alpine:3.22
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
    - if: $CI_COMMIT_BRANCH == "{branch}"
  before_script:
    - apk add --no-cache git curl
  script:
    - '{script}'
"""

JENKINS = """// EvalGo release gate for {agent} (Jenkins declarative pipeline). Make this stage required for
// merges into {branch} in your branch protection; set EVALGO_URL on the agent or folder.
pipeline {{
  agent any
  stages {{
    stage('EvalGo release gate') {{
      steps {{
        sh '''{script}'''
      }}
    }}
  }}
}}
"""


class SnippetsOut(BaseModel):
    pre_push: str
    check_command: str
    gitlab_ci: str = ""
    jenkinsfile: str = ""


@router.get("/agents/{name}/gate-snippets")
def snippets(name: str, branch: str = "main") -> SnippetsOut:
    import re
    if not re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", branch):
        raise HTTPException(422, "that branch name isn't valid")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name):
        raise HTTPException(404, "There's no such agent.")
    script = GATE_SCRIPT.format(agent=name)
    return SnippetsOut(
        pre_push=PRE_PUSH.format(agent=name, branch=branch),
        check_command=f'curl -fsS "http://127.0.0.1:8080/api/gate/check?agent={name}&tree=$(git rev-parse HEAD^{{tree}})"',
        gitlab_ci=GITLAB.format(agent=name, branch=branch, script=script.replace("'", "''")),
        jenkinsfile=JENKINS.format(agent=name, branch=branch, script=script.replace("\\", "\\\\")))
