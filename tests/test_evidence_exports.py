"""Release evidence exports (E2) and the audit evidence pack (E4)."""

import csv
import hashlib
import io
import json
import zipfile

from evalgo import attest, audit_pack, jobs, store, worker
from tests.test_app import client, env  # noqa: F401  (the shared database fixture)


def test_a_release_exports_a_manifest_and_a_csv_of_every_outcome(env):  # noqa: F811
    store.ingest_all()
    rid = env["release"].name
    c = client()
    m = c.get(f"/api/releases/{rid}/manifest.json")
    assert m.status_code == 200 and "attachment" in m.headers["content-disposition"]
    body = m.json()
    assert body["decision"] == "GO" and body["kind"] == "release evaluation" and body["signature"]["verified"]
    assert body["inputs"]["package_sha256"] and "not a regulatory certification" in body["not_certified"]
    rows = list(csv.DictReader(io.StringIO(c.get(f"/api/releases/{rid}/outcomes.csv").text)))
    assert rows and rows[0]["outcome"] == "PASS" and rows[0]["trial"] == "S1-1"
    z = zipfile.ZipFile(io.BytesIO(c.get(f"/releases/{rid}/evidence.zip").content))
    assert {"manifest.json", "outcomes.csv", "statement.json", "statement.bundle"} <= set(z.namelist())
    assert c.get("/api/releases/nope/manifest.json").status_code == 404


def test_the_audit_pack_is_the_whole_history_signed_by_the_harness(env, test_keys, tmp_path, monkeypatch):  # noqa: F811
    key, pub = test_keys
    store.ingest_all()
    monkeypatch.setattr(jobs, "JOBS", tmp_path / "jobs")
    c = client()
    from tests.test_app import TOKEN
    assert c.post("/api/agents/itsm-agent/audit-packs").status_code == 403         # no token, no pack
    made = c.post("/api/agents/itsm-agent/audit-packs", headers=TOKEN).json()
    assert made["signed"] is False and made["files"] > 5
    # The harness signs the file list (job attest_pack) after re-hashing every file.
    import evalgo.agents
    import evalgo.release
    monkeypatch.setattr(evalgo.agents, "REPO", store.REPO)
    monkeypatch.setattr(evalgo.release, "SIGNING_KEY", key)
    queued = next((tmp_path / "jobs" / "queue").glob("*.json"))
    assert worker.run_job(jobs.claim(queued, tmp_path / "jobs"), tmp_path / "jobs") == "completed"
    assert c.get("/api/agents/itsm-agent/audit-packs").json()[0]["signed"] is True
    z = zipfile.ZipFile(io.BytesIO(c.get(f"/api/agents/itsm-agent/audit-packs/{made['pack']}.zip").content))
    names = set(z.namelist())
    assert {"README.txt", "history.json", "decisions.json", "checks.json", "coverage.json", "rules/package.json",
            "pack.statement.json", "pack.statement.bundle", "evalgo.pub", "manifest.json"} <= names
    assert f"releases/{env['release'].name}/statement.bundle" in names
    # Anyone can check it: the signature, then each file against its signed hash.
    out = tmp_path / "check"
    z.extractall(out)
    ok, why = attest.verify_signature(out / "pack.statement.json", out / "pack.statement.bundle", pub)
    assert ok, why
    st = json.loads((out / "pack.statement.json").read_text())
    for s in st["subject"]:
        assert hashlib.sha256((out / s["name"]).read_bytes()).hexdigest() == s["digest"]["sha256"], s["name"]
    history = json.loads((out / "history.json").read_text())
    assert history[0]["previous"] is None and history[0]["statement_sha256"]
    assert "not a regulatory certification" in (out / "README.txt").read_text()


def test_a_file_that_changed_after_the_pack_was_made_is_refused(env, test_keys, monkeypatch):  # noqa: F811
    import evalgo.agents
    key, _ = test_keys
    monkeypatch.setattr(evalgo.agents, "REPO", store.REPO)     # the harness sees the same repository
    store.ingest_all()
    with store.connect() as conn:
        pack, folder = audit_pack.build(conn, "itsm-agent")
    (env["release"] / "release.json").write_text((env["release"] / "release.json").read_text() + " ")
    try:
        audit_pack.sign_pack(folder, key)
        raise AssertionError("a changed file was signed")
    except ValueError as e:
        assert "changed since the pack was made" in str(e)
    assert not (folder / "pack.statement.bundle").exists()
