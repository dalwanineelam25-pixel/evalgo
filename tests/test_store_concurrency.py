"""Ingest is safe when several requests start it at once (reported by W6: duplicate-key 500s)."""

import threading

from evalgo import store
from tests.test_app import env  # noqa: F401  (the shared database fixture)


def test_concurrent_ingests_store_each_release_once_and_never_fail(env):  # noqa: F811
    errors = []

    def go():
        try:
            store.ingest_all()
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=go) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    with store.connect() as conn:
        assert conn.execute("SELECT count(*) FROM releases").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM trials").fetchone()[0] == 1
