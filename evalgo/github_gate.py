"""EvalGo's own merge check on GitHub (decision 008a).

Runs on the trusted side (the `gate` service), never in the VM. Every POLL_S seconds,
for each connected agent, it:
  1. re-reads the protected branch's rules: is "EvalGo release gate" required, from
     EvalGo's App specifically, with branches kept up to date?
  2. judges each open pull request: takes the tree of the merge commit GitHub would land,
     finds EvalGo's own signed result for exactly that tree, and checks it (signed,
     current, real model, GO, decided with the rules approved now);
  3. posts "EvalGo release gate" as success or failure on the pull request's head commit;
  4. records proof (a failed pull request that GitHub shows as blocked) and watches the
     branch for commits whose code never got a success.

Its only writes to GitHub are that check run and asking for a short-lived installation
token. Nothing is written into the repository. Every error is "Can't check", never
Enforced. No webhooks: it polls api.github.com, its only outbound host.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import jwt

from evalgo import attest, newest, store

API = "https://api.github.com"
CHECK = "EvalGo release gate"
POLL_S = 60
PROOF_DAYS = 30
KEY_FILE = Path("/run/secrets/github-app.pem")


class GitHubError(Exception):
    """GitHub didn't answer, refused, or answered something unexpected."""


def _http(method: str, url: str, headers: dict, body=None, timeout: float = 15) -> tuple[int, object]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise GitHubError(f"GitHub didn't answer: {e}") from None


def _when(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


class GitHub:
    """A minimal client for one EvalGo GitHub App. Every request but two is a GET."""

    def __init__(self, app_id: int, key: str, http=_http, clock=time.time):
        self.app_id, self._key, self.http, self.clock = int(app_id), key, http, clock
        self._tokens: dict[str, tuple[str, float]] = {}

    def __repr__(self) -> str:  # never print the key
        return f"GitHub(app_id={self.app_id})"

    def _app_jwt(self) -> str:
        now = int(self.clock())
        return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(self.app_id)}, self._key, algorithm="RS256")

    def _call(self, method: str, path: str, token: str, body=None, params: dict | None = None):
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "evalgo-gate", "Authorization": f"Bearer {token}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        status, data = self.http(method, url, headers, body)
        if status >= 400:
            msg = data.get("message") if isinstance(data, dict) else None
            raise GitHubError(f"{method} {path}: GitHub answered {status}" + (f" ({msg})" if msg else ""))
        return data

    def token(self, repo: str) -> str:
        """A short-lived installation token, limited to this one repository."""
        cached = self._tokens.get(repo)
        if cached and cached[1] - 120 > self.clock():
            return cached[0]
        inst = self._call("GET", f"/repos/{repo}/installation", self._app_jwt())
        tok = self._call("POST", f"/app/installations/{inst['id']}/access_tokens", self._app_jwt(),
                         body={"repositories": [repo.split("/", 1)[1]]})
        self._tokens[repo] = (tok["token"], _when(tok["expires_at"]))
        return tok["token"]

    def get(self, repo: str, path: str, **params):
        return self._call("GET", f"/repos/{repo}{path}", self.token(repo), params=params or None)

    def post_check(self, repo: str, head_sha: str, conclusion: str, title: str, summary: str) -> dict:
        return self._call("POST", f"/repos/{repo}/check-runs", self.token(repo), body={
            "name": CHECK, "head_sha": head_sha, "status": "completed", "conclusion": conclusion,
            "output": {"title": title, "summary": summary}})


# --- judging one pull request -------------------------------------------------------

def current_rules_digest(agent: str) -> str | None:
    """The digest of the rules the next release must be judged with: the package file now."""
    from evalgo.agents import rules_digest
    return rules_digest(agent)


def current_scenarios(agent: str) -> dict | None:
    """Digests of the golden set as it is now; None if any file can't be read (then nothing passes)."""
    from evalgo.agents import golden_digests
    return golden_digests(agent)


def judge(conn, agent: str, tree: str, rules_digest: str | None) -> tuple[bool, str, str | None]:
    """Success only for EvalGo's own signed GO for exactly this code, these rules and the golden set now,
    and only if it is the newest full real-model result for them (decision 011)."""
    if not rules_digest:
        return False, "EvalGo can't read the rules approved for this agent", None
    golden = current_scenarios(agent)
    if golden is None:
        return False, "EvalGo can't read this agent's golden set, so it can't confirm a GO covers it", None
    from evalgo.agents import standards_problem
    if (problem := standards_problem(agent)):      # decision 012: required org standards
        return False, problem, None
    rows = conn.execute(
        "SELECT release_id, statement->'predicate'->>'mode' = 'live' "
        "AND coalesce(statement->'predicate'->>'suite', 'full') = 'full' FROM releases "
        "WHERE agent = %s AND statement->'subject' @> %s::jsonb ORDER BY created_at DESC, release_id DESC",
        (agent, json.dumps([{"digest": {"gitTree": tree}}]))).fetchall()
    if not rows:
        return False, "EvalGo has no signed result for this exact code. Run the evaluation on it first.", None
    try:
        s = newest.standing([store.RELEASES / agent / rid for rid, _ in rows], tree=tree, rules=rules_digest,
                            scenarios=golden)
    except newest.Unclear as e:
        return False, f"Nothing passes until this is sorted out: {e}.", None
    # No full real-model run of exactly these inputs: explain with the newest real-model run of this code
    # (a practice run's reason misled: it can never approve), else the newest result.
    explain = next((rid for rid, real in rows if real), rows[0][0])
    rdir = s.decides if s else store.RELEASES / agent / explain
    from evalgo.readiness import live_model
    ok, why = attest.check(rdir / "statement.json", rdir / "statement.bundle", store.trust_root(),
                           candidate_tree=tree, package_sha256=rules_digest, scenarios=golden, model=live_model())
    if ok:
        return True, f"Signed GO for this exact code and the approved rules (release {rdir.name}).", rdir.name
    if s and (s.earlier_go or s.decision == "GO"):
        return False, newest.superseded(s, why), rdir.name
    return False, f"No valid GO for this code: {why} (release {rdir.name}).", rdir.name


def _post_if_changed(gh: GitHub, conn, c: dict, pr: int, head: str, tree: str, ok: bool, reason: str, rid) -> None:
    conclusion = "success" if ok else "failure"
    last = conn.execute("SELECT conclusion, reason FROM gate_posts WHERE agent = %s AND head_sha = %s AND tree = %s "
                        "ORDER BY posted_at DESC LIMIT 1", (c["agent"], head, tree)).fetchone()
    if last and last == (conclusion, reason):
        return
    run = gh.post_check(c["repo"], head, conclusion, "GO for this exact code" if ok else "Not approved by EvalGo", reason)
    conn.execute("INSERT INTO gate_posts (agent, repo, pr, head_sha, tree, conclusion, reason, release_id, "
                 "check_run_id, posted_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                 (c["agent"], c["repo"], pr, head, tree, conclusion, reason, rid, run.get("id"), time.time()))


# --- is it enforced? --------------------------------------------------------------------

def rule_problems(gh: GitHub, c: dict) -> list[str]:
    """What's missing from the branch rule for EvalGo's check to be enforced. Empty means
    the check is required, only EvalGo's App may post it, and branches must be up to date."""
    rules = gh.get(c["repo"], f"/rules/branches/{urllib.parse.quote(c['branch'], safe='')}")
    ours = [r for r in rules if r.get("type") == "required_status_checks"
            and any(x.get("context") == CHECK for x in (r.get("parameters") or {}).get("required_status_checks", []))]
    if not ours:
        return [f"the branch rule doesn't require the “{CHECK}” check"]
    problems = []
    if not any(x.get("context") == CHECK and x.get("integration_id") == c["app_id"]
               for r in ours for x in r["parameters"]["required_status_checks"]):
        problems.append("the rule accepts the check from any source, so a workflow could post it; "
                        "set its source to EvalGo's App")
    if not any(r["parameters"].get("strict_required_status_checks_policy") for r in ours):
        problems.append("the rule doesn't require branches to be up to date, so what lands may not be what EvalGo judged")
    return problems


def unexplained_commits(gh: GitHub, conn, c: dict, since: float) -> list[str]:
    """Commits on the protected branch since `since` whose code never got EvalGo's success."""
    passed = {t for (t,) in conn.execute("SELECT tree FROM gate_posts WHERE agent = %s AND conclusion = 'success'",
                                         (c["agent"],)).fetchall()}
    iso = datetime.fromtimestamp(since).astimezone().isoformat()
    commits = gh.get(c["repo"], "/commits", sha=c["branch"], since=iso, per_page=100)
    return [x["sha"][:7] for x in commits if x["commit"]["tree"]["sha"] not in passed]


def status(gh: GitHub, conn, c: dict, rule_issues: list[str]) -> dict:
    """008a §3. Enforced needs the rule, a proof from the last 30 days, and no commit on the
    branch since the proof whose code lacked EvalGo's success. Losing the rule or such a
    commit after being Enforced is Broken; an old proof just drops back to not enforced."""
    now = time.time()
    proof = conn.execute("SELECT pr, observed_at FROM gate_proofs WHERE agent = %s AND observed_at > %s "
                         "ORDER BY observed_at DESC LIMIT 1", (c["agent"], now - PROOF_DAYS * 86400)).fetchone()
    was = conn.execute("SELECT status FROM gate_status WHERE agent = %s", (c["agent"],)).fetchone()
    was_enforced = bool(was and was[0] in ("Enforced at merge", "Broken"))
    stray = unexplained_commits(gh, conn, c, proof[1]) if proof else []
    shown = {"pr": proof[0], "at": proof[1]} if proof else None
    if not rule_issues and proof and not stray:
        return {"status": "Enforced at merge", "plain": "A pull request can't merge without EvalGo's GO for its exact code.",
                "proof": shown, "problems": [], "rule_issues": [], "deploy": "not checked"}
    problems = list(rule_issues)
    if stray:
        problems.append(f"commit(s) reached {c['branch']} without EvalGo's GO for their code: {', '.join(stray[:5])}")
    if not proof:
        problems.append("no proof yet: open a pull request EvalGo hasn't approved and check that GitHub blocks it")
    if was_enforced and (rule_issues or stray):
        return {"status": "Broken", "plain": "Something changed since EvalGo proved the gate; a release could skip it.",
                "proof": shown, "problems": problems, "rule_issues": rule_issues, "deploy": "not checked"}
    return {"status": "Connected, not enforced", "plain": "EvalGo posts its check, but blocking isn't proven yet.",
            "proof": shown, "problems": problems, "rule_issues": rule_issues, "deploy": "not checked"}


def _save_status(conn, agent: str, st: dict) -> None:
    conn.execute("INSERT INTO gate_status (agent, status, detail, checked_at) VALUES (%s,%s,%s,%s) "
                 "ON CONFLICT (agent) DO UPDATE SET status = EXCLUDED.status, detail = EXCLUDED.detail, "
                 "checked_at = EXCLUDED.checked_at", (agent, st["status"], json.dumps(st), time.time()))


# --- one pass over every connection ------------------------------------------------------

def poll_once(gh: GitHub, conn) -> None:
    store.ingest_all()
    rows = conn.execute("SELECT agent, repo, branch, app_id FROM ci_connections WHERE provider = 'github'").fetchall()
    for agent, repo, branch, app_id in rows:
        c = {"agent": agent, "repo": repo, "branch": branch, "app_id": int(app_id)}
        try:
            if c["app_id"] != gh.app_id:
                raise GitHubError(f"this agent is connected to App {c['app_id']}, but the key is for App {gh.app_id}")
            problems = rule_problems(gh, c)
            rules = current_rules_digest(agent)
            for p in gh.get(repo, "/pulls", state="open", base=branch, per_page=50):
                pull = gh.get(repo, f"/pulls/{p['number']}")
                if not pull.get("merge_commit_sha"):
                    continue  # GitHub hasn't computed the merge yet; with no check, it can't merge
                tree = gh.get(repo, f"/git/commits/{pull['merge_commit_sha']}")["tree"]["sha"]
                ok, reason, rid = judge(conn, agent, tree, rules)
                _post_if_changed(gh, conn, c, p["number"], pull["head"]["sha"], tree, ok, reason, rid)
                if not ok and not problems and pull.get("mergeable_state") == "blocked":
                    conn.execute("INSERT INTO gate_proofs (agent, pr, head_sha, observed_at) VALUES (%s,%s,%s,%s) "
                                 "ON CONFLICT (agent, pr, head_sha) DO NOTHING",
                                 (agent, p["number"], pull["head"]["sha"], time.time()))
            _save_status(conn, agent, status(gh, conn, c, problems))
        except (GitHubError, KeyError, TypeError, ValueError) as e:
            was = conn.execute("SELECT status FROM gate_status WHERE agent = %s", (agent,)).fetchone()
            last = was[0] if was and was[0] != "Can't check" else None
            _save_status(conn, agent, {"status": "Can't check", "plain": f"EvalGo couldn't read GitHub: {e}",
                                       "last_known": last, "problems": [str(e)], "proof": None, "deploy": "not checked"})


def _cant_check(plain: str, problem: str) -> None:
    with store.connect() as conn:
        for (agent,) in conn.execute("SELECT agent FROM ci_connections WHERE provider = 'github'").fetchall():
            _save_status(conn, agent, {"status": "Can't check", "plain": plain, "problems": [problem],
                                       "proof": None, "deploy": "not checked"})


def serve(key_file: Path = KEY_FILE, once: bool = False) -> None:
    """The gate service's loop. The App ID comes from the connection; the key from a file. An error in
    one pass is shown as "Can't check" and the loop goes on: it once crashed the service, and the app
    kept showing the last "Enforced at merge" while nothing was watching (16 Nov)."""
    while True:
        try:
            with store.connect() as conn:
                row = conn.execute("SELECT app_id FROM ci_connections WHERE provider = 'github' LIMIT 1").fetchone()
            if row and key_file.exists():
                with store.connect() as conn:
                    poll_once(GitHub(row[0], key_file.read_text()), conn)
            elif row:
                _cant_check("The EvalGo App's private key isn't installed yet.", f"no key file at {key_file}")
        except Exception as e:  # noqa: BLE001 - one bad pass mustn't stop the gate; it says it can't check
            try:
                _cant_check("EvalGo's gate hit an error and couldn't check GitHub.", f"{type(e).__name__}: {e}"[:300])
            except Exception as again:  # noqa: BLE001 - the store itself is down; the app shows silence as "Can't check"
                print(f"gate: {type(again).__name__}: {again}", flush=True)
        if once:
            return
        time.sleep(POLL_S)
