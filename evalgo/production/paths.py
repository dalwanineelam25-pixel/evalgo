"""Where production files live, importable on both sides: the app (which has the store) and the
VM harness (which has no database driver and must not need one)."""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def root() -> Path:
    """results/production/ under the store's repo folder when the store is loaded (the app, and
    tests that point it elsewhere), else under this checkout (the VM)."""
    store = sys.modules.get("evalgo.store")
    return (store.REPO if store is not None else REPO) / "results" / "production"


def reload_w5() -> dict:
    """The VM worker is one long-lived process that keeps every module it imported. A job's entry
    point calls this so it runs the code on disk now, not the code of the worker's first job."""
    import importlib
    names = ("evalgo.production.paths", "evalgo.production.exporter", "evalgo.production.judging",
             "evalgo.production.tasks", "evalgo.live")
    return {n: importlib.reload(sys.modules[n]) for n in names if n in sys.modules}
