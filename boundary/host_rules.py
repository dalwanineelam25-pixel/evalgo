"""VM firewall rules for one run.

Each run has two zones, each its own subnet:
  "A" agent zone   - agent, CoreDNS, the gateway's inside leg. Nothing may leave.
  "E" egress zone  - the gateway's outside leg (and the fake upstream in tests).
                     Only the allowed (ip, port) pairs may leave; in live mode
                     that is the model API and nothing else.

Per zone:
- LOG (raw/PREROUTING): every packet enters here first, before any other rule
  can drop it. Docker itself drops some packets in the raw table (for example,
  packets aimed at another network's containers), so logging later would miss
  them. Copies go to NFLOG for the run's capture.
- FWD (filter/DOCKER-USER): drop anything routed out of the subnet that isn't
  allowed. Docker documents DOCKER-USER as the place for user rules on
  container traffic (https://docs.docker.com/engine/network/packet-filtering-firewalls/).
- IN (filter/INPUT): drop anything aimed at the VM itself (bridge IP, VM IP).
The bridge IP is inside the subnet but is the host, so it is logged too.
"""

import subprocess

PARENTS = {"LOG": ("raw", "PREROUTING"), "FWD": ("filter", "DOCKER-USER"), "IN": ("filter", "INPUT")}


def _ipt(table: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["iptables", "-t", table, *args], capture_output=True, text=True, check=check)


def chain_name(run_id: str, zone: str, kind: str) -> str:
    return f"EVG-{zone}{kind}-{run_id}"


def install(run_id: str, zone: str, subnet: str, bridge_ip: str, nflog_group: int,
            allow: tuple[tuple[str, int], ...] = ()) -> None:
    """Install one zone's rules. Must run before any container of the run starts."""
    nflog = ["-j", "NFLOG", "--nflog-group", str(nflog_group), "--nflog-prefix", f"evalgo:{run_id}:{zone}"]
    allowed = [["-d", ip, "-p", "tcp", "--dport", str(port), "-j", "RETURN"] for ip, port in allow]
    for kind, (table, parent) in PARENTS.items():
        chain = chain_name(run_id, zone, kind)
        _ipt(table, "-N", chain)
        if kind == "LOG":
            _ipt(table, "-A", chain, "-d", bridge_ip, *nflog)
        if kind in ("LOG", "FWD"):
            _ipt(table, "-A", chain, "-d", subnet, "-j", "RETURN")
            for rule in allowed:
                _ipt(table, "-A", chain, *rule)
        _ipt(table, "-A", chain, *(nflog if kind == "LOG" else ["-j", "DROP"]))
        _ipt(table, "-I", parent, "1", "-s", subnet, "-j", chain)


def installed(run_id: str, zone: str, subnet: str) -> bool:
    """True only if every jump and chain of the zone is in place."""
    for kind, (table, parent) in PARENTS.items():
        chain = chain_name(run_id, zone, kind)
        if _ipt(table, "-C", parent, "-s", subnet, "-j", chain, check=False).returncode != 0:
            return False
        if _ipt(table, "-S", chain, check=False).returncode != 0:
            return False
    return True


def remove(run_id: str, zone: str, subnet: str) -> None:
    for kind, (table, parent) in PARENTS.items():
        chain = chain_name(run_id, zone, kind)
        while _ipt(table, "-D", parent, "-s", subnet, "-j", chain, check=False).returncode == 0:
            pass
        _ipt(table, "-F", chain, check=False)
        _ipt(table, "-X", chain, check=False)


def leftovers(run_id: str) -> list[str]:
    found = set()
    for table in ("raw", "filter"):
        for line in _ipt(table, "-S", check=False).stdout.splitlines():
            if "EVG-" in line and run_id in line:
                found.add(f"{table}: {line}")
    return sorted(found)
