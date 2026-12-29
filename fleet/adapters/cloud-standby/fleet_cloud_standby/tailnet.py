"""Node identity from the local Tailscale client (pinned CLI): `status --json` and `whois --json`."""

import ipaddress
import subprocess as sp

from .common import STABLE_ID, Stop, require, strict_json


def _run(binary, args, timeout):
    try:
        done = sp.run([binary] + args, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL,
                      env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, timeout=timeout)
    except (OSError, sp.TimeoutExpired):
        raise Stop("uncertain", "tailscale_unavailable")
    require(done.returncode == 0 and len(done.stdout) <= 8 << 20, "uncertain", "tailscale_unavailable")
    try:
        return strict_json(done.stdout)
    except ValueError:
        raise Stop("uncertain", "tailscale_output")


def _ipv4(addresses):
    out = []
    for a in addresses or []:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"):
            out.append(str(ip))
    return out


def find(binary, hostname, tags, timeout=8):
    """Exactly one online peer with this host name and every required tag. Returns (ip, stable id)."""
    status = _run(binary, ["status", "--json"], timeout)
    require(isinstance(status, dict) and status.get("BackendState") == "Running", "uncertain", "tailnet_down")
    peers = status.get("Peer") or {}
    require(isinstance(peers, dict), "uncertain", "tailscale_output")
    named = [p for p in peers.values() if isinstance(p, dict) and p.get("HostName") == hostname]
    if not named:
        raise Stop("uncertain", "node_absent")
    require(len(named) == 1, "uncertain", "node_ambiguous")
    peer = named[0]
    require(peer.get("Online") is True, "uncertain", "node_offline")
    require(set(tags) <= set(peer.get("Tags") or []), "failed", "node_untagged")
    ips = _ipv4(peer.get("TailscaleIPs"))
    require(len(ips) == 1 and isinstance(peer.get("ID"), str) and STABLE_ID.fullmatch(peer["ID"]),
            "uncertain", "tailscale_output")
    require(whois(binary, ips[0], timeout) == peer["ID"], "failed", "node_mismatch")
    return ips[0], peer["ID"]


def whois(binary, ip, timeout=8):
    """The StableID WireGuard authenticates for this address right now."""
    who = _run(binary, ["whois", "--json", ip], timeout)
    node = who.get("Node") if isinstance(who, dict) else None
    sid = node.get("StableID") if isinstance(node, dict) else None
    require(isinstance(sid, str) and STABLE_ID.fullmatch(sid), "uncertain", "tailscale_output")
    return sid
