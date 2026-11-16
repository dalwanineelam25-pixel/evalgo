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
MODES = ("sim", "replay", "live")
# Live providers. The owner's rule (14 Nov 2026): live runs use only
# Gemini 2.5 Flash Lite, and all live runs together spend at most $2.
PROVIDERS = {
    "gemini": {"host": "generativelanguage.googleapis.com", "prefix": "gemini/",
               "key_file": Path(os.environ.get("EVALGO_GEMINI_KEY_FILE", "/etc/evalgo/gemini.key"))},
}
LIVE_PROVIDER = "gemini"
LIVE_MODEL = "gemini-2.5-flash-lite"
LEDGER = Path(os.environ.get("EVALGO_LEDGER", "/var/lib/evalgo/spend-ledger.json"))
# How long a sandbox may take to become healthy. A busy VM (image builds alongside) needed more
# than 300 s; waiting longer changes nothing about what's checked, only how patient it is.
WAIT_S = int(os.environ.get("EVALGO_SANDBOX_WAIT_S", "600"))
TOTAL_CAP_USD = float(os.environ.get("EVALGO_TOTAL_CAP_USD", "2.0"))


def _live_spend(run_dir: Path) -> float:
    budget = run_dir / "gateway" / "budget.json"
    return json.loads(budget.read_text())["spent_usd"] if budget.exists() else 0.0


def ledger() -> dict:
    """All live spend so far, counted fail-closed.

    Every live run is registered when it starts (see create), and its spend is
    read from the gateway's own budget file each time, so a run that crashed or
    was killed before teardown is still counted. Runs found on disk that were
    never registered are counted too. Entries whose folder is gone keep their
    last recorded spend.
    """
    book = json.loads(LEDGER.read_text()) if LEDGER.exists() else {"cap_usd": TOTAL_CAP_USD, "runs": []}
    entries = {e["run_id"]: e for e in book["runs"]}
    if RUNS_DIR.exists():
        for events in RUNS_DIR.glob("*/events.jsonl"):
            first = json.loads(events.read_text().splitlines()[0]) if events.read_text().strip() else {}
            if first.get("mode") == "live" and first.get("run") not in entries:
                entries[first["run"]] = {"run_id": first["run"], "run_dir": str(events.parent), "spent_usd": 0.0}
    for e in entries.values():
        if e.get("run_dir") and Path(e["run_dir"]).exists():
            e["spent_usd"] = max(e.get("spent_usd", 0.0), _live_spend(Path(e["run_dir"])))
    book["runs"] = sorted(entries.values(), key=lambda e: e.get("ts", 0))
    book["spent_usd"] = round(sum(e.get("spent_usd", 0.0) for e in book["runs"]), 6)
    return book


def _save_ledger(book: dict) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps(book, indent=1))


def _register_live_run(run: "Run") -> None:
    book = ledger()
    book["runs"].append({"run_id": run.run_id, "run_dir": str(run.run_dir), "spent_usd": 0.0, "ts": time.time()})
    _save_ledger(book)


def _record_spend(run: "Run") -> None:
    """Keep the run's final spend, so it stays counted if its folder is removed."""
    book = ledger()
    for e in book["runs"]:
        if e["run_id"] == run.run_id:
            e["spent_usd"] = max(e.get("spent_usd", 0.0), _live_spend(run.run_dir))
    book["spent_usd"] = round(sum(e.get("spent_usd", 0.0) for e in book["runs"]), 6)
    _save_ledger(book)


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
           agent_image: str = "", drop_cache_hints: bool | None = None) -> Run:
    """agent_override: a compose file that replaces the probe agent with a real
    one (adapters/<agent>/compose.agent.yaml). model_script: Anthropic
    responses the fake upstream serves in order (sim mode only). agent_image:
    the image the override runs (e.g. a mutant build)."""
    if not run_id.isalnum() or len(run_id) > 16:
        raise ValueError("run_id must be short and alphanumeric")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if mode == "live":
        provider = PROVIDERS[LIVE_PROVIDER]
        if not provider["key_file"].exists():
            raise BoundaryError(f"live mode needs the model key at {provider['key_file']}; refusing to start")
        if served_model != LIVE_MODEL:
            raise BoundaryError(f"live runs may only use {LIVE_MODEL} (owner's rule); got {served_model}")
        remaining = round(TOTAL_CAP_USD - ledger()["spent_usd"], 6)
        if remaining <= 0:
            raise BoundaryError(f"total live budget of ${TOTAL_CAP_USD} is spent; refusing to start")
        budget_usd = min(budget_usd, remaining)
        upstream_key = provider["key_file"].read_text().strip()
        host = provider["host"]
        api_ip = socket.gethostbyname(host)
        model_ref, base_line = provider["prefix"] + served_model, ""
        extra_hosts, allow = f'["{host}:{api_ip}"]', ((api_ip, 443),)
    else:
        upstream_key = f"sk-ant-test-standin-{secrets.token_hex(12)}"
        model_ref, base_line = f"anthropic/{served_model}", "api_base: http://upstream:8080"
        extra_hosts, allow = "[]", ()
    if mode == "replay" and replay_from is None:
        raise ValueError("replay mode needs replay_from (a model_calls.jsonl)")
    if model_script is not None and mode != "sim":
        raise ValueError("model_script is for sim mode only")

    run = Run(run_id, index, RUNS_DIR / run_id, mode,
              token=f"sk-evalgo-run-{secrets.token_hex(12)}", upstream_key=upstream_key)
    run.run_dir.mkdir(parents=True, exist_ok=False)
    for sub in ("gateway", "upstream", "otel"):
        (run.run_dir / sub).mkdir()
        shutil.chown(run.run_dir / sub, 65534, 65534)
    shutil.copy(TEMPLATES / "otelcol.yaml", run.run_dir / "otelcol.yaml")
    if mode == "replay":
        (run.run_dir / "upstream" / "replay.json").write_text(json.dumps(_replay_recordings(replay_from)))
    if model_script is not None:
        (run.run_dir / "upstream" / "script.json").write_text(json.dumps(model_script))

    values = dict(RUN_ID=run.run_id, NET_PREFIX=run.net_prefix, EGRESS_PREFIX=run.egress_prefix,
                  RUN_DIR=str(run.run_dir), RUN_TOKEN=run.token, BUDGET_USD=str(budget_usd),
                  GATEWAY_EXTRA_HOSTS=extra_hosts, SERVED_MODEL=served_model, MODEL_REF=model_ref,
                  UPSTREAM_BASE_LINE=base_line,
                  DROP_CACHE_HINTS="true" if (mode == "live" if drop_cache_hints is None else drop_cache_hints) else "false",
                  GATEWAY_CODE=str(REPO / "gateway" / "evalgo_gateway.py"),
                  GUARD_CODE=str(REPO / "evalgo" / "guard" / "core.py"),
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
    if mode == "live":
        _register_live_run(run)
    run.event("boundary_ready", mode=mode, served_model=served_model, budget_usd=budget_usd, agent_image=agent_image,
              subnet=run.subnet, egress_subnet=run.egress_subnet, egress_allow=[list(a) for a in allow])

    try:
        _compose(run, "up", "-d", "--wait", "--wait-timeout", str(WAIT_S))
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
        raise StepTimeout(f"{service}: step exceeded {timeout}s; container killed") from None


def recreate(run: Run, service: str = "agent") -> None:
    """Replace a service with a fresh container (reset by recreation).
    Restarting a gVisor sandbox that is still shutting down is unreliable,
    and a fresh container is what the spike's reset model requires anyway."""
    subprocess.run(["docker", "rm", "-f", run.container(service)], capture_output=True)
    _compose(run, "up", "-d", "--wait", "--wait-timeout", str(max(60, WAIT_S // 5)), "--force-recreate", service)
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


TELEMETRY = "otel/otel.jsonl"


def settle_telemetry(run: Run, quiet_s: float = 1.0, max_s: float = 5.0) -> None:
    """Wait until the trace file stops growing. The agent's SDK exports a batch
    every 200 ms (OTEL_BSP_SCHEDULE_DELAY) and the collector writes each batch
    at once, so a second of quiet means the last step's spans have landed."""
    path = run.run_dir / TELEMETRY
    deadline, last, since = time.time() + max_s, None, time.time()
    while time.time() < deadline:
        size = path.stat().st_size if path.exists() else -1
        if size != last:
            last, since = size, time.time()
        elif time.time() - since >= quiet_s:
            return
        time.sleep(0.1)


def telemetry(run: Run) -> dict:
    """What the agent reported over OpenTelemetry, as raw OTLP JSON lines.
    A rotated file means the agent sent more than the collector keeps, so the
    run's telemetry can't be complete."""
    folder = run.run_dir / "otel"
    rotated = sorted(folder.glob("otel-*.jsonl"))
    files = rotated + ([run.run_dir / TELEMETRY] if (run.run_dir / TELEMETRY).exists() else [])
    lines = [line for f in files for line in f.read_text(errors="replace").splitlines()]
    return {"lines": lines, "overflow": bool(rotated), "bytes": sum(f.stat().st_size for f in files)}


def teardown(run: Run) -> None:
    """Save the evidence, then remove everything the run created.

    Fails closed: if any container of the run survives `compose down`, the
    firewall rules stay in place (so it still can't reach anything) and this
    raises. The packet capture stops only after the containers are gone, so
    attempts made while shutting down are recorded too.
    """
    settle_telemetry(run)
    (run.run_dir / "dns.log").write_text(dns_log(run))
    try:
        (run.run_dir / "agent-inspect.json").write_text(json.dumps(inspect(run), indent=2))
    except subprocess.CalledProcessError:
        pass
    _compose(run, "down", "-v", "--remove-orphans", "-t", "1", check=False)
    died_early = run.capture is not None and run.capture.poll() is not None
    if run.capture and run.capture.poll() is None:
        run.capture.send_signal(signal.SIGINT)
        run.capture.wait(timeout=10)
    read = subprocess.run(["tcpdump", "-n", "-r", str(run.run_dir / "egress.pcap")], capture_output=True, text=True)
    (run.run_dir / "egress.txt").write_text(read.stdout)
    (run.run_dir / "capture.json").write_text(json.dumps(
        {"died_early": died_early, "read_exit_code": read.returncode, "read_error": read.stderr[-300:]}))
    remaining = subprocess.run(["docker", "ps", "-aq", "--filter", f"label=evalgo.run={run.run_id}"],
                               capture_output=True, text=True).stdout.split()
    if remaining:
        run.event("teardown_incomplete", containers=remaining)
        raise BoundaryError(f"run {run.run_id}: {len(remaining)} container(s) survived teardown; "
                            "firewall rules kept in place")
    _remove_rules(run)
    if run.mode == "live":
        _record_spend(run)
    run.event("torn_down")


def final_egress(run: Run) -> tuple[str, bool, str]:
    """The run's escape attempts from the final capture, and whether the
    capture can be trusted (it ran the whole time and could be read)."""
    text = (run.run_dir / "egress.txt").read_text() if (run.run_dir / "egress.txt").exists() else ""
    info_path = run.run_dir / "capture.json"
    if not info_path.exists():
        return text, False, "no capture record (teardown didn't finish)"
    info = json.loads(info_path.read_text())
    if info["died_early"]:
        return text, False, "the egress capture stopped before the run ended"
    # tcpdump exits non-zero on a truncated last packet when it's interrupted;
    # an empty capture file is fine. Anything else means we can't read it.
    if info["read_exit_code"] != 0 and "truncated" not in info["read_error"]:
        return text, False, f"the egress capture couldn't be read: {info['read_error'][-120:]}"
    return text, True, "ok"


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
