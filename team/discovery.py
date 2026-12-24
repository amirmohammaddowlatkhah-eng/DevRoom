"""
LAN host discovery & network adapter inspection for DevRoom Team.
- Lists local IPv4 adapters without altering Windows network settings
- Provides optional UDP broadcast beacon/scanner for zero-config LAN discovery
- Always supports direct IP:Port connection as deterministic fallback
"""
from __future__ import annotations

import json
import logging
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

logger = logging.getLogger(__name__)

DISCOVERY_UDP_PORT = 45820
DISCOVERY_MAGIC = "DEVROOM_TEAM_DISCOVERY_V1"


@dataclass(frozen=True)
class NetworkAdapterInfo:
    name: str
    ip: str
    is_loopback: bool = False


@dataclass
class DiscoveredHost:
    session_id: str
    session_name: str
    host_name: str
    ip: str
    port: int
    requires_password: bool
    member_count: int
    last_seen: float


def list_local_adapters() -> list[NetworkAdapterInfo]:
    """
    Inspect local IPv4 addresses across system network interfaces.
    Read-only: never modifies OS network adapter configuration.
    """
    adapters: list[NetworkAdapterInfo] = []
    seen_ips: set[str] = set()

    # 1. Primary outbound LAN IP probe (no packets sent)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            primary_ip = s.getsockname()[0]
            if primary_ip and not primary_ip.startswith("127."):
                adapters.append(NetworkAdapterInfo(name="Primary LAN", ip=primary_ip))
                seen_ips.add(primary_ip)
    except OSError:
        pass

    # 2. Hostname-resolved local interfaces
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = str(info[4][0])
            if ip and ip not in seen_ips and not ip.startswith("127."):
                adapters.append(NetworkAdapterInfo(name=f"Interface ({ip})", ip=ip))
                seen_ips.add(ip)
    except OSError:
        pass

    # 3. Windows ipconfig parsing for friendly adapter names
    try:
        out = subprocess.check_output(
            ["ipconfig"],
            stderr=subprocess.DEVNULL,
            timeout=3,
            text=True,
            errors="replace",
        )
        current_adapter = "Network Adapter"
        for raw_line in out.splitlines():
            line = raw_line.strip()
            if raw_line and not raw_line[0].isspace() and line.endswith(":"):
                current_adapter = line[:-1]
            elif "IPv4" in line and ":" in line:
                ip = line.split(":", 1)[1].strip()
                if ip and not ip.startswith("127."):
                    # Replace generic label with actual Windows adapter name
                    adapters = [a for a in adapters if a.ip != ip]
                    adapters.append(NetworkAdapterInfo(name=current_adapter, ip=ip))
                    seen_ips.add(ip)
    except Exception:  # noqa: BLE001
        pass

    adapters.append(NetworkAdapterInfo(name="Loopback (Local Only)", ip="127.0.0.1", is_loopback=True))
    return adapters


class LanDiscoveryBeacon:
    """Broadcasts host availability over UDP on the LAN while hosting."""

    def __init__(
        self,
        get_announcement: Callable[[], dict],
        udp_port: int = DISCOVERY_UDP_PORT,
        interval_sec: float = 2.0,
    ) -> None:
        self._get_announcement = get_announcement
        self._udp_port = udp_port
        self._interval = interval_sec
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="DevRoom-LAN-Beacon", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=1.5)
            self._thread = None

    def _run(self) -> None:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.settimeout(1.0)
        except OSError as exc:
            logger.warning("LAN discovery beacon unavailable: %s", exc)
            return

        with sock:
            while not self._stop_event.is_set():
                try:
                    data = dict(self._get_announcement())
                    data["magic"] = DISCOVERY_MAGIC
                    payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
                    sock.sendto(payload, ("255.255.255.255", self._udp_port))
                except OSError:
                    pass
                self._stop_event.wait(self._interval)


class LanDiscoveryScanner:
    """Listens briefly on LAN UDP port for active DevRoom Team hosts."""

    def __init__(self, udp_port: int = DISCOVERY_UDP_PORT) -> None:
        self._udp_port = udp_port

    def scan(self, timeout_sec: float = 1.5) -> list[DiscoveredHost]:
        found: dict[str, DiscoveredHost] = {}
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", self._udp_port))
            sock.settimeout(0.25)
        except OSError as exc:
            logger.debug("UDP discovery listener skipped: %s", exc)
            return []

        deadline = time.time() + max(0.3, timeout_sec)
        with sock:
            while time.time() < deadline:
                try:
                    raw, addr = sock.recvfrom(4096)
                    obj = json.loads(raw.decode("utf-8"))
                    if obj.get("magic") != DISCOVERY_MAGIC:
                        continue
                    sid = str(obj.get("session_id") or "")
                    port = int(obj.get("port") or 0)
                    if not sid or port <= 0:
                        continue
                    ip = str(obj.get("ip") or addr[0])
                    found[sid] = DiscoveredHost(
                        session_id=sid,
                        session_name=str(obj.get("session_name") or "DevRoom Team"),
                        host_name=str(obj.get("host_name") or "Host"),
                        ip=ip,
                        port=port,
                        requires_password=bool(obj.get("requires_password", False)),
                        member_count=int(obj.get("member_count", 1)),
                        last_seen=time.time(),
                    )
                except socket.timeout:
                    continue
                except Exception:  # noqa: BLE001
                    continue

        return list(found.values())
