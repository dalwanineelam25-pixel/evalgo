"""The production pipeline in the background: a tick every few seconds while the app runs, so
alerts don't wait for someone to open a page. Off when EVALGO_PRODUCTION_LOOP=0 (tests)."""

import os
import threading
import time
import traceback

INTERVAL_S = 3.0
_started = False


def _run() -> None:
    from evalgo.guard import safeguards
    from evalgo.production import db, scoring
    while True:
        try:
            scoring.tick()
            with db.connect() as conn:
                safeguards.ingest(conn)
        except Exception:  # noqa: BLE001 - one failed pass never stops the loop; the next one retries
            traceback.print_exc()
        time.sleep(INTERVAL_S)


def running() -> bool:
    return _started


def start() -> None:
    global _started
    if _started or os.environ.get("EVALGO_PRODUCTION_LOOP", "1") == "0":
        return
    _started = True
    threading.Thread(target=_run, name="evalgo-production", daemon=True).start()
