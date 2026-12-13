"""Client-side hub discovery for the lfhai desktop applications.

Mirrors the ordering used by the Android client (``Net.findController``):

    explicit config / env  ->  tailnet peers  ->  hub AP  ->  local gateway
    ->  LAN scan  ->  loopback

The goal is that a freshly installed desktop app, with no configuration at
all, finds the controller on the local network or Tailscale and connects
without the user typing an address.
"""

from __future__ import annotations

import concurrent.futures
import ipaddress
import json
import os
import re
import shutil
import socket
import struct
import subprocess
from dataclasses import dataclass

import httpx

CONTROLLER_PORT = 8001
GATEWAY_PORT = 8000
HUB_AP = "10.42.0.1"  # default lfhai hub Wi-Fi access point
PROBE_TIMEOUT = 0.8


@dataclass
class HubDiscovery:
    """A discovered controller."""

    base_url: str
    via: str
    hub: dict | None = None

    @property
    def host(self) -> str:
        return self.base_url.split("://", 1)[-1].rsplit(":", 1)[0]

    @property
    def gateway_url(self) -> str:
        return f"http://{self.host}:{GATEWAY_PORT}"

    @property
    def openai_base(self) -> str:
        return f"{self.gateway_url}/v1"


def local_ipv4() -> str:
    """Best-effort primary LAN IPv4 address (no traffic is actually sent)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def _is_tailnet_ip(ip: str) -> bool:
    """True for a CGNAT-range Tailscale address (100.64.0.0/10)."""
    try:
        a, b = (int(p) for p in ip.split(".")[:2])
    except Exception:
        return False
    return a == 100 and 64 <= b <= 127


def tailscale_ipv4() -> str | None:
    """This machine's Tailscale IPv4 (100.64.0.0/10), if it is on a tailnet."""
    exe = shutil.which("tailscale") or shutil.which("tailscale.exe")
    if exe:
        try:
            out = subprocess.run(
                [exe, "ip", "-4"],
                capture_output=True,
                text=True,
                timeout=4,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            for line in out.stdout.splitlines():
                ip = line.strip()
                if _is_tailnet_ip(ip):
                    return ip
        except Exception:
            pass
    # Fallback: read interface addresses directly (works inside a frozen app
    # where the external tailscale CLI may not be reachable).
    try:
        import psutil

        for addrs in psutil.net_if_addrs().values():
            for addr in addrs:
                if addr.family == socket.AF_INET and _is_tailnet_ip(addr.address):
                    return addr.address
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if _is_tailnet_ip(ip):
                return ip
    except Exception:
        pass
    return None


def advertise_ipv4(controller_url: str = "") -> str:
    """Pick the address to advertise so ``controller_url``'s host can reach us.

    If we're joining over the tailnet (controller host is a 100.x address), and
    this machine has a Tailscale IP, advertise that; otherwise advertise the LAN
    IPv4. This lets contributors sit behind NAT/hotspots and still be dialed by
    the hub over the mesh.
    """
    host = controller_url.split("://", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0]
    if _is_tailnet_ip(host):
        return tailscale_ipv4() or local_ipv4()
    return local_ipv4()


def _probe(host: str, port: int = CONTROLLER_PORT, timeout: float = PROBE_TIMEOUT) -> str | None:
    """Return the base URL if ``host:port`` answers like an lfhai controller."""
    if not host:
        return None
    url = f"http://{host}:{port}"
    try:
        resp = httpx.get(f"{url}/health", timeout=timeout)
    except Exception:
        return None
    if resp.status_code >= 500:
        return None
    try:
        data = resp.json()
    except Exception:
        return None
    # Controller /health returns {"status": ...}; accept it if it looks ours.
    if isinstance(data, dict) and ("status" in data or "controller" in data):
        return url
    return None


def _tailscale_hosts() -> list[str]:
    exe = shutil.which("tailscale") or shutil.which("tailscale.exe")
    if not exe:
        return []
    hosts: list[str] = []
    try:
        out = subprocess.run(
            [exe, "status", "--json"],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = json.loads(out.stdout or "{}")
    except Exception:
        return hosts
    me = data.get("Self") or {}
    for ip in me.get("TailscaleIPs", []):
        if ":" not in ip:
            hosts.append(ip)
    for peer in (data.get("Peer") or {}).values():
        if peer.get("Online") is False:
            continue
        for ip in peer.get("TailscaleIPs", []):
            if ":" not in ip:
                hosts.append(ip)
    return hosts


def _gateway_hosts() -> list[str]:
    hosts: list[str] = []
    # Linux: /proc/net/route, destination 00000000 is the default route.
    try:
        with open("/proc/net/route", encoding="utf-8") as fh:
            next(fh, None)
            for line in fh:
                parts = line.split()
                if len(parts) > 2 and parts[1] == "00000000":
                    gw = socket.inet_ntoa(struct.pack("<L", int(parts[2], 16)))
                    hosts.append(gw)
    except Exception:
        pass
    # Windows: parse `ipconfig` for the default gateway.
    try:
        out = subprocess.run(
            ["ipconfig"],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        pattern = r"(?:Default Gateway|Default Gateway \. )\S*\s*:\s*([0-9.]+)"
        for match in re.finditer(pattern, out.stdout):
            hosts.append(match.group(1))
    except Exception:
        pass
    return [h for h in hosts if h and h != "0.0.0.0"]


def _lan_hosts() -> list[str]:
    """Candidate addresses on the local /24 (gateway-ish + a light sweep)."""
    ip = local_ipv4()
    if ip == "127.0.0.1":
        return []
    try:
        net = ipaddress.ip_network(f"{ip}/24", strict=False)
    except ValueError:
        return []
    hosts: list[str] = []
    # Prioritise router-ish addresses before the full sweep.
    for tail in (1, 254, 2, 100):
        cand = str(net.network_address + tail)
        if cand != ip:
            hosts.append(cand)
    for addr in net.hosts():
        s = str(addr)
        if s not in hosts and s != ip:
            hosts.append(s)
    return hosts


def candidate_hosts() -> list[tuple[str, str]]:
    """Return ordered (host, via) candidates without doing any I/O beyond host lookup."""
    seen: set[str] = set()
    out: list[tuple[str, str]] = []

    def add(host: str, via: str) -> None:
        host = (host or "").strip()
        if host and host not in seen:
            seen.add(host)
            out.append((host, via))

    env = os.environ.get("LFHAI_CONTROLLER")
    if env:
        host = env.split("://", 1)[-1].split(":", 1)[0]
        add(host, "env")
    add("127.0.0.1", "loopback")
    for host in _tailscale_hosts():
        add(host, "tailnet")
    add(HUB_AP, "hub-ap")
    for host in _gateway_hosts():
        add(host, "gateway")
    lan = _lan_hosts()
    for host in lan[:6]:
        add(host, "lan")
    for host in lan[6:]:
        add(host, "lan-scan")
    return out


def _fetch_hub(base_url: str) -> dict | None:
    try:
        return httpx.get(f"{base_url}/api/v1/hub", timeout=3).json()
    except Exception:
        return None


def discover_hub(scan: bool = True, deadline: float = 6.0) -> HubDiscovery | None:
    """Find a live controller.

    Fast, ranked candidates are probed in parallel; when ``scan`` is set the
    remaining LAN addresses are included in the same pool.  The first host that
    answers is returned.
    """
    candidates = candidate_hosts()
    if not scan:
        candidates = [(h, v) for (h, v) in candidates if v != "lan-scan"]

    found: HubDiscovery | None = None
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
        futures = {pool.submit(_probe, host): (host, via) for host, via in candidates}
        for fut in concurrent.futures.as_completed(futures, timeout=deadline):
            base = fut.result()
            if not base:
                continue
            # Prefer loopback/ranked hits, but return the first live one.
            host, via = futures[fut]
            found = HubDiscovery(base_url=base, via=via, hub=_fetch_hub(base))
            for other in futures:
                other.cancel()
            break
    return found


def probe_base(base_url: str) -> bool:
    """Cheap liveness check for an already-known base URL."""
    if not base_url:
        return False
    try:
        return httpx.get(f"{base_url}/health", timeout=2).status_code < 500
    except Exception:
        return False
