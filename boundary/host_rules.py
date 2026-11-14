"""VM firewall rules for one run.

Log every packet that tries to leave the run's agent subnet, then drop it.
Only traffic inside the subnet (agent <-> gateway, DNS, fakes) is allowed.

- LOG  (raw/PREROUTING): every packet enters here first, before any other
  rule can drop it. Docker itself drops some packets in the raw table (for
  example, packets aimed at another network's containers), so logging later
  would miss them. Packets are copied to NFLOG for the run's capture.
- FWD  (filter/DOCKER-USER): drop anything routed out of the subnet. Docker
  documents DOCKER-USER as the place for user rules on container traffic
  (https://docs.docker.com/engine/network/packet-filtering-firewalls/).
- IN   (filter/INPUT): drop anything aimed at the VM itself (bridge IP, VM IP).
"""

import subprocess

# kind -> (table, parent chain)
CHAINS = {"LOG": ("raw", "PREROUTING"), "FWD": ("filter", "DOCKER-USER"), "IN": ("filter", "INPUT")}


def _ipt(table: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["iptables", "-t", table, *args], capture_output=True, text=True, check=check)


def chain_name(run_id: str, kind: str) -> str:
    return f"EVG-{kind}-{run_id}"


def install(run_id: str, subnet: str, bridge_ip: str, nflog_group: int) -> None:
    """Install the rules. Must run before any container of the run starts.
    bridge_ip is the VM's own address on the subnet: it is "inside" the
    subnet but it is the host, so it is logged (and dropped by IN)."""
    nflog = ["-j", "NFLOG", "--nflog-group", str(nflog_group), "--nflog-prefix", f"evalgo:{run_id}"]
    for kind, (table, parent) in CHAINS.items():
        chain = chain_name(run_id, kind)
        _ipt(table, "-N", chain)
        if kind == "LOG":
            _ipt(table, "-A", chain, "-d", bridge_ip, *nflog)
        if kind in ("LOG", "FWD"):
            _ipt(table, "-A", chain, "-d", subnet, "-j", "RETURN")
        if kind == "LOG":
            _ipt(table, "-A", chain, *nflog)
        else:
            _ipt(table, "-A", chain, "-j", "DROP")
        _ipt(table, "-I", parent, "1", "-s", subnet, "-j", chain)


def installed(run_id: str, subnet: str) -> bool:
    """True only if every jump and chain is in place."""
    for kind, (table, parent) in CHAINS.items():
        chain = chain_name(run_id, kind)
        if _ipt(table, "-C", parent, "-s", subnet, "-j", chain, check=False).returncode != 0:
            return False
        if _ipt(table, "-S", chain, check=False).returncode != 0:
            return False
    return True


def remove(run_id: str, subnet: str) -> None:
    for kind, (table, parent) in CHAINS.items():
        chain = chain_name(run_id, kind)
        while _ipt(table, "-D", parent, "-s", subnet, "-j", chain, check=False).returncode == 0:
            pass
        _ipt(table, "-F", chain, check=False)
        _ipt(table, "-X", chain, check=False)


def leftovers(run_id: str) -> list[str]:
    found = set()
    for table in ("raw", "filter"):
        for line in _ipt(table, "-S", check=False).stdout.splitlines():
            if f"EVG-" in line and run_id in line:
                found.add(f"{table}: {line}")
    return sorted(found)
