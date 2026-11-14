"""State probe for SQLite-backed agents (stdlib only).

Run inside the harness's driver container, which mounts the agent's state
volume read-only:  python3 - /state/itsm.db < probes/sqlite_probe.py
Prints a JSON snapshot: {table: {primary_key: row}}.

The database, its -wal and its -shm are copied to a private temp folder and
the copy is read. Agents often use WAL mode, where recent writes live in the
-wal file until a checkpoint; reading the main file alone would miss them, and
SQLite can't open a WAL database on a read-only mount. Copying never touches
the agent's files. Call it between steps, when the agent is idle.
"""

import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path


def snapshot(path: str) -> dict:
    tmp = Path(tempfile.mkdtemp())
    copy = tmp / Path(path).name
    for suffix in ("", "-wal", "-shm"):
        if Path(path + suffix).exists():
            shutil.copyfile(path + suffix, str(copy) + suffix)
    con = sqlite3.connect(str(copy))
    con.row_factory = sqlite3.Row
    tables = [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    snap = {}
    for table in tables:
        pk = [r["name"] for r in con.execute(f"PRAGMA table_info('{table}')") if r["pk"]]
        rows = {}
        for row in con.execute(f"SELECT rowid AS _rowid, * FROM '{table}'"):
            d = dict(row)
            key = "|".join(str(d[c]) for c in pk) if pk else str(d["_rowid"])
            d.pop("_rowid")
            rows[key] = d
        snap[table] = rows
    con.close()
    shutil.rmtree(tmp)
    return snap


if __name__ == "__main__":
    json.dump(snapshot(sys.argv[1]), sys.stdout, sort_keys=True, default=str)
