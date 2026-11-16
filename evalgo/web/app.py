"""EvalGo web app: the JSON API, the built front end, and the evidence documents.

One container serves everything (decision 006): `/api/...` is the API (api.py),
`/static/app/` is the React app built from `web/` (served for every app route so
deep links work), and two documents stay server-made because they are documents:
the printable evidence summary and the evidence pack. Nothing loads from outside
the machine.
"""

import io
from contextlib import asynccontextmanager
import json
import os
import time
import zipfile
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.middleware.trustedhost import TrustedHostMiddleware

from evalgo import store
from evalgo.web import api, ci_api, connect_api, jobs_api, live_api
from evalgo.web import home_api, setup_api, traces_api  # W1: homes, Add agent setup, traces
from evalgo.web import release_api  # W4: exceptions, reviews, comparison, evidence
from evalgo import activity, auth, fields, ops  # W6: who is acting, what they may do, and the activity log
from evalgo.web import auth_api, collab_api, org_api, ops_api, settings_api  # W6: access, Inbox, org, platform
from evalgo.web import understand_api  # W2: understand and integrate
from evalgo.web import golden_api, judges_api, library_api  # W3: Library, judges, golden set
from evalgo.web import improve_api, production_api  # W5: production intake and monitoring, Improve
from evalgo.production import loop as production_loop  # W5: the production pipeline in the background
from evalgo.web import views as v

HERE = Path(__file__).parent
BUILT = HERE / "static" / "app"

# W6: every route passes auth.enforce first (roles, page token, activity log; fails closed).
app = FastAPI(title="EvalGo", docs_url=None, redoc_url=None, dependencies=[Depends(auth.enforce)],
              lifespan=ops.lifespan)   # W6: notification delivery, reminders, retention
app.add_middleware(activity.Outcomes)   # W6: records how each logged change ended
app.add_middleware(fields.FieldAccess)   # W6: hides raw fields from roles that may not see them
# Local, single-operator app (no login yet; login with roles is O16). Only requests
# addressed to this machine are answered (blocks DNS rebinding); every change needs
# the per-process token (api.py).
app.add_middleware(TrustedHostMiddleware, allowed_hosts=os.environ.get(
    "EVALGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver").split(","))
app.include_router(api.router)
app.include_router(jobs_api.router)
app.include_router(ci_api.router)
app.include_router(connect_api.router)
app.include_router(live_api.router)
app.include_router(home_api.router)
app.include_router(setup_api.router)
app.include_router(traces_api.router)
app.include_router(release_api.router)
app.include_router(understand_api.router)   # W2
for _r in (library_api, judges_api, golden_api):   # W3
    app.include_router(_r.router)
for _r in (auth_api, collab_api, org_api, ops_api, settings_api):   # W6
    app.include_router(_r.router)
app.include_router(production_api.router)   # W5
app.include_router(production_api.otlp)     # W5: POST /otlp/v1/traces and /otlp/v1/logs (OTLP/HTTP intake)
app.include_router(improve_api.router)      # W5
_lifespan_before_w5 = app.router.lifespan_context


@asynccontextmanager
async def _with_production_loop(a):   # W5: the production pipeline runs whenever the server does
    production_loop.start()
    async with _lifespan_before_w5(a) as state:
        yield state
app.router.lifespan_context = _with_production_loop
app.mount("/static", StaticFiles(directory=HERE / "static", check_dir=False), name="static")

documents = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape())
documents.globals.update(DECISIONS=v.DECISIONS, when=v.when)


def _summary(conn, release_id: str) -> str:
    row = api._release_row(conn, release_id)
    agent_name, decision, rel, gate, sig_ok, _, _, expires, created, mode = row
    pkg = v.package(conn, rel)
    return documents.get_template("summary.html").render(
        release_id=release_id, agent=agent_name, decision=v.shown(decision, expires), rel=rel, gate=gate,
        created=created, expires=expires, sig_ok=sig_ok, pkg=pkg, rules={r["id"]: r for r in pkg.get("rules", [])},
        diag=v.diagnosis(gate, pkg), practice=mode != "live", generated=time.time())


@app.get("/releases/{release_id}/summary", response_class=HTMLResponse)
def summary(release_id: str):
    """A one-page, printable summary for an auditor (also inside the evidence pack)."""
    with store.connect() as conn:
        return HTMLResponse(_summary(conn, release_id))


EVIDENCE_README = """EvalGo evidence pack: {agent}, release {release_id}

summary.html            One-page summary for people. Open it in a browser; print it to PDF if needed.
statement.json          The signed decision (an in-toto Statement). This is what the CI gate trusts.
statement.bundle        Its signature (cosign).
evalgo.pub              The public key that checks the signature.
gate-result.json        Every rule outcome behind the decision.
release.json            How the run was set up: agent image, model, scenarios, trials.
trials/<id>/            Each test conversation (trial.json) and its evidence records (evidence.json).

Check the signature yourself (cosign, https://docs.sigstore.dev):
  cosign verify-blob --key evalgo.pub --bundle statement.bundle --insecure-ignore-tlog=true statement.json

All people, emails and card numbers in the trials are made up for testing.
"""


@app.get("/releases/{release_id}/evidence.zip")
def evidence_pack(release_id: str):
    """Everything an auditor needs to check one decision without this app."""
    with store.connect() as conn:
        agent_name = api._release_row(conn, release_id)[0]
        rdir = (store.RELEASES / agent_name / release_id).resolve()
        if not rdir.is_relative_to(store.RELEASES.resolve()) or not (rdir / "statement.json").exists():
            raise HTTPException(404, "This release's signed files aren't on this machine.")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("README.txt", EVIDENCE_README.format(agent=agent_name, release_id=release_id))
            z.writestr("summary.html", _summary(conn, release_id))
            for f in ("statement.json", "statement.bundle", "gate-result.json", "release.json"):
                if (rdir / f).exists():
                    z.write(rdir / f, f)
            z.write(store.PUBKEY, "evalgo.pub")
            ring = store.PUBKEY.parent / "ring.json"                          # W4: G8, every key ever used
            for f in ([ring] + [ring.parent / k["pub"] for k in json.loads(ring.read_text())["keys"]]) if ring.exists() else []:
                if f.is_file() and f.name != store.PUBKEY.name:
                    z.write(f, f"keys/{f.name}")
            z.writestr("manifest.json", json.dumps(release_api.manifest(conn, release_id), indent=1))  # W4: E2
            z.writestr("outcomes.csv", release_api.outcomes_csv(conn, release_id)[1])                   # W4: E2
            for f in sorted(rdir.glob("trials/*/*.json")):
                z.write(f, f.relative_to(rdir).as_posix())
    return Response(buf.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="evalgo-{agent_name}-{release_id}.zip"'})


@app.get("/{path:path}", include_in_schema=False)
def front_end(path: str):
    """Every other address is a screen of the app: the app's router reads the URL."""
    if path.startswith(("api/", "static/")):
        raise HTTPException(404, "Not found")
    index = BUILT / "index.html"
    if not index.exists():
        return PlainTextResponse("The EvalGo app hasn't been built yet: run `npm run build` in web/.", status_code=503)
    return FileResponse(index, headers={"Cache-Control": "no-cache"})
