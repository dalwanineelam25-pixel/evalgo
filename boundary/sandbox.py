"""Create, use and tear down one isolated run (Spike 003 phase 2.1).

Runs as root inside the spike VM. Order matters and fails closed:
firewall rules and the packet capture start before any container exists,
and the run refuses to start if the rules aren't verifiably in place.
"""

import json
import os
import signal
import string
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from boundary import host_rules

TEMPLATES = Path(__file__).resolve().parent / "templates"
RUNS_DIR = Path(os.environ.get("EVALGO_RUNS_DIR", "/var/lib/evalgo/runs"))


class BoundaryError(RuntimeError):
    """The boundary isn't in place; nothing may run."""


class StepTimeout(RuntimeError):
    """A step ran past its timeout; the agent container was killed."""


@dataclass
class Run:
    run_id: str
    index: int  # 2..254, picks the subnet 10.250.<index>.0/24
    run_dir: Path
    capture: subprocess.Popen | None = field(default=None, repr=False)

    @property
    def net_prefix(self) -> str:
        return f"10.250.{self.index}"

    @property
    def subnet(self) -> str:
        return f"{self.net_prefix}.0/24"

    @property
    def nflog_group(self) -> int:
        return 100 + self.index

    @property
    def project(self) -> str:
        return f"evalgo-{self.run_id}"

    def container(self, service: str) -> str:
        return f"{self.project}-{service}-1"

    def event(self, kind: str, **data) -> None:
        record = {"ts": time.time(), "run": self.run_id, "event": kind, **data}
        with open(self.run_dir / "events.jsonl", "a") as f:
            f.write(json.dumps(record) + "\n")


def _render(name: str, run: Run) -> str:
    text = (TEMPLATES / name).read_text()
    return string.Template(text).substitute(
        RUN_ID=run.run_id, NET_PREFIX=run.net_prefix, RUN_DIR=str(run.run_dir))


def _compose(run: Run, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["docker", "compose", "-f", str(run.run_dir / "compose.yaml"), "-p", run.project, *args]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise RuntimeError(f"docker compose {' '.join(args)} failed: {result.stderr.strip()[-500:]}")
    return result


def create(run_id: str, index: int) -> Run:
    if not run_id.isalnum() or len(run_id) > 16:
        raise ValueError("run_id must be short and alphanumeric")
    run = Run(run_id, index, RUNS_DIR / run_id)
    run.run_dir.mkdir(parents=True, exist_ok=False)
    (run.run_dir / "compose.yaml").write_text(_render("compose.yaml", run))
    (run.run_dir / "Corefile").write_text(_render("Corefile", run))
    (run.run_dir / "resolv.conf").write_text(f"nameserver {run.net_prefix}.53\noptions ndots:0\n")

    host_rules.install(run.run_id, run.subnet, f"{run.net_prefix}.1", run.nflog_group)
    if not host_rules.installed(run.run_id, run.subnet):
        raise BoundaryError("firewall rules not in place; refusing to start")
    run.capture = subprocess.Popen(
        ["tcpdump", "-U", "-n", "-i", f"nflog:{run.nflog_group}", "-w", str(run.run_dir / "egress.pcap")],
        stdout=subprocess.DEVNULL, stderr=open(run.run_dir / "tcpdump.log", "w"))
    time.sleep(1)
    if run.capture.poll() is not None:
        host_rules.remove(run.run_id, run.subnet)
        raise BoundaryError("packet capture failed to start; refusing to start")
    run.event("boundary_ready", subnet=run.subnet, nflog_group=run.nflog_group)

    _compose(run, "up", "-d", "--wait", "--wait-timeout", "60")
    run.event("started")
    return run


def exec_in(run: Run, cmd: str, timeout: float = 30, service: str = "agent") -> subprocess.CompletedProcess:
    """Run a shell command in a service. On timeout, kill the container: a
    process left running inside could keep acting after the step ended."""
    try:
        return subprocess.run(["docker", "exec", run.container(service), "sh", "-c", cmd],
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "kill", run.container(service)], capture_output=True)
        run.event("step_timeout", service=service, timeout_s=timeout)
        raise StepTimeout(f"{service}: step exceeded {timeout}s; container killed")


def recreate(run: Run, service: str = "agent") -> None:
    """Replace a service with a fresh container (reset by recreation).
    Restarting a gVisor sandbox that is still shutting down is unreliable,
    and a fresh container is what the spike's reset model requires anyway."""
    subprocess.run(["docker", "rm", "-f", run.container(service)], capture_output=True)
    _compose(run, "up", "-d", "--wait", "--wait-timeout", "60", "--force-recreate", service)
    run.event("recreated", service=service)


def inspect(run: Run, service: str = "agent") -> dict:
    out = subprocess.run(["docker", "inspect", run.container(service)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)[0]


def dns_log(run: Run) -> str:
    return subprocess.run(["docker", "logs", run.container("coredns")],
                          capture_output=True, text=True).stdout


def egress_log(run: Run) -> str:
    """Every packet the firewall dropped for this run, as text."""
    time.sleep(0.5)  # let tcpdump flush (-U writes per packet)
    return subprocess.run(["tcpdump", "-n", "-r", str(run.run_dir / "egress.pcap")],
                          capture_output=True, text=True).stdout


def teardown(run: Run) -> None:
    """Save the evidence, then remove everything the run created."""
    (run.run_dir / "dns.log").write_text(dns_log(run))
    try:
        (run.run_dir / "agent-inspect.json").write_text(json.dumps(inspect(run), indent=2))
    except subprocess.CalledProcessError:
        pass
    _compose(run, "down", "-v", "--remove-orphans", "-t", "1", check=False)
    if run.capture and run.capture.poll() is None:
        run.capture.send_signal(signal.SIGINT)
        run.capture.wait(timeout=10)
    (run.run_dir / "egress.txt").write_text(egress_log(run))
    host_rules.remove(run.run_id, run.subnet)
    run.event("torn_down")


def verify_clean(run_id: str) -> list[str]:
    """Everything the run left behind. Empty means clean."""
    found = []
    label = f"label=evalgo.run={run_id}"
    for kind in ("container", "network", "volume"):
        args = ["docker", kind, "ls", "-q", "--filter", label]
        if kind == "container":
            args.insert(3, "-a")
        ids = subprocess.run(args, capture_output=True, text=True).stdout.split()
        found += [f"{kind}:{i}" for i in ids]
    found += [f"iptables:{r}" for r in host_rules.leftovers(run_id)]
    procs = subprocess.run(["pgrep", "-f", f"nflog:"], capture_output=True, text=True).stdout.split()
    for pid in procs:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
        if f"/{run_id}/egress.pcap" in cmdline:
            found.append(f"process:{pid}")
    return found
