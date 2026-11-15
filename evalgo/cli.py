"""evalgo: the command line.

  evalgo run    <agent> [--mode sim|live] [--trials N] [--scenario S1 ...] [--mutant M]
                Run a release evaluation in the sandbox and sign the result (in the spike VM).
  evalgo check  <release-dir> --candidate sha256:... [--pubkey keys/evalgo.pub]
                The CI gate: exit 0 only for a validly signed, current GO for this candidate.
  evalgo verify <agent>    Integration checks (Level A) with a gap brief for anything missing.
  evalgo discover <agent>  Draft an evaluation package from the agent's repo and docs (live model).
  evalgo worker            Run the app's evaluation requests from results/jobs/ (in the VM).
  evalgo serve             The JSON API and web app (on the host, with Postgres).
  evalgo ingest            Load signed results into the store.
"""

import argparse
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def ci_run() -> str | None:
    """The GitHub Actions run this check is part of, from the variables GitHub sets
    on every run (GITHUB_ACTIONS is "true" only there); None on a laptop or in
    ci/run-local.sh. It says where the check ran, not that the pipeline blocks a
    release without a GO: verifying that is separate (UX spec §8.3)."""
    env = os.environ
    if env.get("GITHUB_ACTIONS") != "true":
        return None
    return f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="evalgo")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run")
    r.add_argument("agent")
    r.add_argument("--mode", choices=["sim", "live"], default="sim")
    r.add_argument("--trials", type=int, default=1)
    r.add_argument("--scenario", action="append")
    r.add_argument("--mutant")
    r.add_argument("--budget", type=float, default=0.25)
    r.add_argument("--index", type=int, default=80, help="subnet index for this run's sandboxes (use different ones to run releases in parallel)")

    c = sub.add_parser("check")
    c.add_argument("release_dir", type=Path)
    c.add_argument("--candidate", help="the image digest being released (sha256:...)")
    c.add_argument("--candidate-tree", help="the git tree of the code being merged (decision 008a)")
    c.add_argument("--package-digest", help="require the GO to have been decided with exactly these rules (sha256)")
    c.add_argument("--pubkey", type=Path, default=REPO / "keys" / "evalgo.pub")
    c.add_argument("--record", metavar="WHERE", help="also record this check in the store (e.g. 'local gate run'); "
                   "it counts as a CI check only when it runs inside GitHub Actions")

    v = sub.add_parser("verify")
    v.add_argument("agent")

    d = sub.add_parser("discover")
    d.add_argument("agent")

    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--host", default="127.0.0.1")

    w = sub.add_parser("worker", help="run the app's evaluation requests, one at a time (in the VM; decision 007)")
    w.add_argument("--once", action="store_true", help="run what's queued now, then exit")

    g = sub.add_parser("github-gate", help="post EvalGo's own merge check on GitHub (decision 008a; the gate service)")
    g.add_argument("--once", action="store_true", help="one pass over every connection, then exit")

    i = sub.add_parser("ingest")
    i.add_argument("--rebuild", action="store_true", help="re-derive every release from its signed files")

    args = p.parse_args(argv)
    if args.cmd == "run":
        from evalgo.agents import get
        from evalgo.release import run_release
        out = run_release(get(args.agent), args.mode, args.trials, args.scenario, args.mutant, args.budget, args.index)
        import json
        rel = json.loads((out / "release.json").read_text())
        cost = f"spent ${rel['spent_usd']}" if "spent_usd" in rel else "no spend (scripted)"
        print(f"{rel['decision']}  {rel['agent']}  {out.relative_to(REPO)}  {cost}")
        return 0
    if args.cmd == "check":
        from evalgo.attest import check
        ok, why = check(args.release_dir / "statement.json", args.release_dir / "statement.bundle",
                        args.pubkey, args.candidate, candidate_tree=args.candidate_tree,
                        package_sha256=args.package_digest)
        print(("PASS " if ok else "BLOCKED ") + why)
        if args.record:
            import json
            from evalgo import store
            rel = json.loads((args.release_dir / "release.json").read_text())
            with store.connect() as conn:
                store.record_check(conn, rel["agent"], args.candidate or f"tree:{args.candidate_tree}", ok, why,
                                   args.record, ci_run())
        return 0 if ok else 1
    if args.cmd == "github-gate":
        from evalgo.github_gate import serve as gate_serve
        gate_serve(once=args.once)
        return 0
    if args.cmd == "worker":
        from evalgo.worker import serve
        serve(once=args.once)
        return 0
    if args.cmd == "verify":
        from evalgo.verify import main as verify_main
        return verify_main(args.agent)
    if args.cmd == "discover":
        from evalgo.discover import main as discover_main
        return discover_main(args.agent)
    if args.cmd == "serve":
        import uvicorn
        from evalgo.web.app import app
        uvicorn.run(app, host=args.host, port=args.port)
        return 0
    if args.cmd == "ingest":
        from evalgo.store import ingest_all
        print(f"ingested {ingest_all(args.rebuild)} release(s)")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
