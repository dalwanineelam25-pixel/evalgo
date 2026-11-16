"""An agent's committed files at the version under test, read-only (Arch §4.4; tracker U10).

Discovery never reads a working tree: only what a commit holds. Lab agents come from the lab
repository at their tag or integration branch; connected agents from the git bundle the app
made (local repositories) or the clone the harness made (GitHub links). The files land in a
temporary folder that is removed afterwards; secret files are skipped by the scanner.
"""

import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from evalgo.agents import REPO

GIT = ["git", "-c", "safe.directory=*"]
BUNDLES = REPO / "results" / "sources"


def lab() -> Path:
    """The agent lab: /lab in the app container and the VM, the sibling checkout on the host."""
    env = os.environ.get("EVALGO_LAB")
    for p in ([Path(env)] if env else []) + [Path("/lab"), REPO.parent / "evalgo-agent-lab"]:
        if (p / ".git").exists():
            return p
    raise FileNotFoundError("the agent lab repository isn't on this machine")


def _git(*args: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run([*GIT, *args], capture_output=True, timeout=120, **kw)


def _repo_for(profile) -> Path:
    """The git repository that holds the agent's commits, as this process can see it."""
    if not profile.extra.get("connected"):
        return lab()
    if (profile.source_repo / "HEAD").exists():                 # in the VM: the harness's clone
        return profile.source_repo
    bundle = BUNDLES / f"{profile.name}.bundle"                 # in the app: the bundle it made
    if not bundle.is_file():
        raise FileNotFoundError(f"the app has no copy of {profile.name}'s code; connect it again")
    tmp = Path(tempfile.mkdtemp(prefix="evalgo-src-"))
    r = _git("clone", "--bare", "--quiet", str(bundle), str(tmp / "repo.git"))
    if r.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise FileNotFoundError(f"couldn't read {profile.name}'s code: {r.stderr.decode()[-200:]}")
    return tmp / "repo.git"


def commit_of(profile) -> str | None:
    repo = _repo_for(profile)
    r = _git("-C", str(repo), "rev-parse", "--verify", "--quiet", f"{profile.ref}^{{commit}}")
    return r.stdout.decode().strip() or None


@contextmanager
def checkout(profile):
    """(folder, commit): the agent's folder at profile.ref, as plain files in a temporary folder."""
    repo = _repo_for(profile)
    tmp = Path(tempfile.mkdtemp(prefix="evalgo-checkout-"))
    try:
        commit = _git("-C", str(repo), "rev-parse", "--verify", "--quiet", f"{profile.ref}^{{commit}}").stdout.decode().strip()
        if not commit:
            raise FileNotFoundError(f"{profile.ref} isn't in {profile.name}'s repository")
        args = ["-C", str(repo), "archive", commit] + ([profile.folder] if profile.folder else [])
        archive = subprocess.Popen([*GIT, *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        strip = len(profile.folder.split("/")) if profile.folder else 0
        tar = subprocess.run(["tar", "-x", "-C", str(tmp), f"--strip-components={strip}"], stdin=archive.stdout,
                             capture_output=True, timeout=120)
        archive.wait(timeout=120)
        if archive.returncode != 0 or tar.returncode != 0:
            raise FileNotFoundError(f"couldn't read {profile.name} at {profile.ref}")
        yield tmp, commit
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if repo.name == "repo.git" and repo.parent.name.startswith("evalgo-src-"):
            shutil.rmtree(repo.parent, ignore_errors=True)


def requirement_doc(profile) -> tuple[str, str] | None:
    """A lab agent's business requirements, which live beside the agents in the lab repository:
    (path in the repository, text) at the same commit, or None."""
    if profile.extra.get("connected"):
        return None
    path = f"docs/business-requirements/{profile.lab_name}.md"
    r = _git("-C", str(lab()), "show", f"{profile.ref}:{path}")
    return (path, r.stdout.decode("utf-8", "replace")) if r.returncode == 0 else None
