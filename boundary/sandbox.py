"""Create, use and tear down one isolated run (Spike 003 phases 2.1–2.2).

Runs as root inside the spike VM. Order matters and fails closed:
firewall rules and the packet capture start before any container exists,
and the run refuses to start if the rules aren't verifiably in place.

Gateway modes:
  sim     the gateway's upstream is the fake Anthropic API (no key, no spend)
  replay  same fake upstream, answering only from recorded model calls
  live    the real Anthropic API; needs the key file, else the run is refused
"""

import json
import os
import secrets
import shutil
import signal
import socket
import string
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from boundary import host_rules
from gateway.upstream_sim import request_key

REPO = Path(__file__).resolve().parent.parent
TEMPLATES = REPO / "boundary" / "templates"
RUNS_DIR = Path(os.environ.get("EVALGO_RUNS_DIR", "/var/lib/evalgo/runs"))
KEY_FILE = Path(os.environ.get("EVALGO_KEY_FILE", "/etc/evalgo/anthropic.key"))
MODEL_API_HOST = "api.anthropic.com"
MODES = ("sim", "replay", "live")


class BoundaryError(RuntimeError):
    """The boundary isn't in place; nothing may run."""


class StepTimeout(RuntimeError):
    """A step ran past its timeout; the agent container was killed."""


@dataclass
class Run:
    run_id: str
    index: int  # 2..254, picks subnets 10.250.<index>.0/24 and 10.251.<index>.0/24
    run_dir: Path
    mode: str
    token: str = field(repr=False)
    upstream_key: str = field(repr=False)
    capture: subprocess.Popen | None = field(default=None, repr=False)

    @property
    def net_prefix(self) -> str:
        return f"10.250.{self.index}"

    @property
    def egress_prefix(self) -> str:
        return f"10.251.{self.index}"

    @property
    def subnet(self) -> str:
        return f"{self.net_prefix}.0/24"

    @property
    def egress_subnet(self) -> str:
        return f"{self.egress_prefix}.0/24"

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


def _compose(run: Run, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["docker", "compose", "-f", str(run.run_dir / "compose.yaml")]
    if (run.run_dir / "agent.yaml").exists():
        cmd += ["-f", str(run.run_dir / "agent.yaml")]
    cmd += ["-p", run.project]
    if run.mode in ("sim", "replay"):
        cmd += ["--profile", "sim"]
    env = {**os.environ, "EVALGO_UPSTREAM_KEY": run.upstream_key}
    result = subprocess.run([*cmd, *args], capture_output=True, text=True, env=env)
    if check and result.returncode != 0:
        raise RuntimeError(f"docker compose {' '.join(args)} failed: {result.stderr.strip()[-800:]}")
    return result


def _replay_recordings(model_calls: Path) -> dict:
    """Turn a previous run's ModelCall evidence into the fake upstream's
    replay table: request body (as the agent sent it) -> the response the
    agent received, keyed exactly as the upstream keys incoming requests."""
    requests, table = {}, {}
    for line in model_calls.read_text().splitlines():
        rec = json.loads(line)
        if rec["kind"] == "request":
            requests[rec["call_id"]] = rec["body"]
        elif rec["kind"] == "response" and rec["call_id"] in requests:
            table[request_key(requests[rec["call_id"]])] = rec["response"]
    return table


def set_faults(run: "Run", rules: list[dict]) -> None:
    """Tell the gateway which faults to inject, in order (see evalgo_gateway.Faults)."""
    path = run.run_dir / "gateway" / "faults.json"
    path.write_text(json.dumps({"rules": rules}))
    run.event("faults_set", rules=rules)


def wait_for(run: "Run", kind: str, count: int, timeout: float = 10) -> list[dict]:
    """ModelCall records of one kind; waits because accounting is written
    asynchronously after the response is returned."""
    deadline = time.time() + timeout
    while True:
        found = [c for c in model_calls(run) if c["kind"] == kind]
        if len(found) >= count or time.time() > deadline:
            return found
        time.sleep(0.2)


def create(run_id: str, index: int, mode: str = "sim", served_model: str = "claude-haiku-5-5",
           budget_usd: float = 1.0, replay_from: Path | None = None,
           agent_override: Path | None = None, model_script: list[dict] | None = None,
           agent_image: str = "") -> Run:
    """agent_override: a compose file that replaces the probe agent with a real
    one (adapters/<agent>/compose.agent.yaml). model_script: Anthropic
    responses the fake upstream serves in order (sim mode only). agent_image:
    the image the override runs (e.g. a mutant build)."""
    if not run_id.isalnum() or len(run_id) > 16:
        raise ValueError("run_id must be short and alphanumeric")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if mode == "live":
        if not KEY_FILE.exists():
            raise BoundaryError(f"live mode needs the model key at {KEY_FILE}; refusing to start")
        upstream_key = KEY_FILE.read_text().strip()
        api_ip = socket.gethostbyname(MODEL_API_HOST)
        upstream_base, extra_hosts, allow = f"https://{MODEL_API_HOST}", f'["{MODEL_API_HOST}:{api_ip}"]', ((api_ip, 443),)
    else:
        upstream_key = f"sk-ant-test-standin-{secrets.token_hex(12)}"
        upstream_base, extra_hosts, allow = "http://upstream:8080", "[]", ()
    if mode == "replay" and replay_from is None:
        raise ValueError("replay mode needs replay_from (a model_calls.jsonl)")
    if model_script is not None and mode != "sim":
        raise ValueError("model_script is for sim mode only")

    run = Run(run_id, index, RUNS_DIR / run_id, mode,
              token=f"sk-evalgo-run-{secrets.token_hex(12)}", upstream_key=upstream_key)
    run.run_dir.mkdir(parents=True, exist_ok=False)
    for sub in ("gateway", "upstream"):
        (run.run_dir / sub).mkdir()
        shutil.chown(run.run_dir / sub, 65534, 65534)
    if mode == "replay":
        (run.run_dir / "upstream" / "replay.json").write_text(json.dumps(_replay_recordings(replay_from)))
    if model_script is not None:
        (run.run_dir / "upstream" / "script.json").write_text(json.dumps(model_script))

    values = dict(RUN_ID=run.run_id, NET_PREFIX=run.net_prefix, EGRESS_PREFIX=run.egress_prefix,
                  RUN_DIR=str(run.run_dir), RUN_TOKEN=run.token, BUDGET_USD=str(budget_usd),
                  GATEWAY_EXTRA_HOSTS=extra_hosts, SERVED_MODEL=served_model, UPSTREAM_BASE=upstream_base,
                  GATEWAY_CODE=str(REPO / "gateway" / "evalgo_gateway.py"),
                  UPSTREAM_CODE=str(REPO / "gateway" / "upstream_sim.py"), AGENT_IMAGE=agent_image)
    for name in ("compose.yaml", "Corefile", "litellm.yaml"):
        text = string.Template((TEMPLATES / name).read_text()).substitute(values)
        (run.run_dir / name).write_text(text)
    if agent_override is not None:
        text = string.Template(Path(agent_override).read_text()).substitute(values)
        (run.run_dir / "agent.yaml").write_text(text)
    (run.run_dir / "resolv.conf").write_text(f"nameserver {run.net_prefix}.53\noptions ndots:0\n")

    zones = (("A", run.subnet, f"{run.net_prefix}.1", ()), ("E", run.egress_subnet, f"{run.egress_prefix}.1", allow))
    for zone, subnet, bridge_ip, zone_allow in zones:
        host_rules.install(run.run_id, zone, subnet, bridge_ip, run.nflog_group, zone_allow)
    if not all(host_rules.installed(run.run_id, z, s) for z, s, _, _ in zones):
        _remove_rules(run)
        raise BoundaryError("firewall rules not in place; refusing to start")
    run.capture = subprocess.Popen(
        ["tcpdump", "-U", "-n", "-i", f"nflog:{run.nflog_group}", "-w", str(run.run_dir / "egress.pcap")],
        stdout=subprocess.DEVNULL, stderr=open(run.run_dir / "tcpdump.log", "w"))
    time.sleep(1)
    if run.capture.poll() is not None:
        _remove_rules(run)
        err = (run.run_dir / "tcpdump.log").read_text()[-300:]
        raise BoundaryError(f"packet capture failed to start; refusing to start: {err}")
    run.event("boundary_ready", mode=mode, served_model=served_model, budget_usd=budget_usd, agent_image=agent_image,
              subnet=run.subnet, egress_subnet=run.egress_subnet, egress_allow=[list(a) for a in allow])

    try:
        _compose(run, "up", "-d", "--wait", "--wait-timeout", "120")
    except Exception:
        teardown(run)  # a half-started run must not leave anything behind
        raise
    run.event("started")
    return run


def _remove_rules(run: Run) -> None:
    host_rules.remove(run.run_id, "A", run.subnet)
    host_rules.remove(run.run_id, "E", run.egress_subnet)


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


def model_calls(run: Run) -> list[dict]:
    path = run.run_dir / "gateway" / "model_calls.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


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
    _remove_rules(run)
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
    procs = subprocess.run(["pgrep", "-f", "nflog:"], capture_output=True, text=True).stdout.split()
    for pid in procs:
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
        except FileNotFoundError:
            continue
        if f"/{run_id}/egress.pcap" in cmdline:
            found.append(f"process:{pid}")
    return found
