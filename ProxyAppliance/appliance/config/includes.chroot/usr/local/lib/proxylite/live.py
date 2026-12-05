#!/usr/bin/python3
"""Live (floppy-free) configuration for the Proxy.meNOW! appliance.

The console on tty1 edits a :class:`LiveSettings` object.  This module turns
those settings into the same systemd-networkd and iptables state that the
floppy path produces, and applies it while the appliance keeps running.

Model:
  * eth0 is always the uplink: the network that has Internet access.
  * every other adapter is either unused or a closed network.  A closed
    network gets a gateway address on the appliance, an optional DHCP pool and
    an outbound policy (Internet only, Internet and the uplink LAN, or none).
  * nothing on the uplink side can open a connection into a closed network,
    and closed networks cannot reach each other unless that is switched on.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import appliance  # noqa: E402  (sibling module on the live system)


UPLINK = "eth0"
ADAPTER_RE = re.compile(r"eth([0-9]{1,2})$")
SETTINGS_PATH = Path("/run/proxylite/live-settings.json")
FLOPPY_MARKER = Path("/run/proxylite/floppy-config.txt")
NETWORKD_DIR = Path("/run/systemd/network")
DNSMASQ_CONF = Path("/run/proxylite-dnsmasq.conf")
DNSMASQ_PID = Path("/run/proxylite-dnsmasq.pid")
UPSTREAM_RESOLV = "/run/systemd/resolve/resolv.conf"

OUTBOUND_CHOICES = ("internet", "internet+lan", "none")
OUTBOUND_LABELS = {
    "internet": "Internet only",
    "internet+lan": "Internet and uplink LAN",
    "none": "None (fully closed)",
}
# Destinations a closed network may not reach when its outbound policy is
# "Internet only": every private, shared and link-local IPv4 range.
PRIVATE_RANGES = tuple(
    ipaddress.IPv4Network(item)
    for item in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16")
)
HOSTNAME_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,58}[A-Za-z0-9])?")


class LiveConfigError(ValueError):
    """Raised when live settings cannot be applied safely."""


# --------------------------------------------------------------------------
# Settings model
# --------------------------------------------------------------------------


@dataclass
class UplinkSettings:
    mode: str = "dhcp"  # dhcp | static
    address: str = ""  # a.b.c.d/prefix when static
    gateway: str = ""
    dns: str = ""  # comma or space separated, static mode only


@dataclass
class ClosedNetwork:
    adapter: str
    label: str = ""
    gateway: str = ""  # appliance address in this network, a.b.c.d
    prefix: int = 24
    dhcp: bool = True
    dhcp_start: str = ""
    dhcp_end: str = ""
    outbound: str = "internet"

    def interface(self) -> ipaddress.IPv4Interface:
        return ipaddress.IPv4Interface(f"{self.gateway}/{self.prefix}")

    def network(self) -> ipaddress.IPv4Network:
        return self.interface().network


@dataclass
class LiveSettings:
    hostname: str = "proxy-menow"
    uplink: UplinkSettings = field(default_factory=UplinkSettings)
    closed: list[ClosedNetwork] = field(default_factory=list)
    closed_can_talk: bool = False
    lldp_on_uplink: bool = True

    def closed_for(self, adapter: str) -> ClosedNetwork | None:
        return next((item for item in self.closed if item.adapter == adapter), None)

    def set_closed(self, network: ClosedNetwork) -> None:
        self.closed = [item for item in self.closed if item.adapter != network.adapter] + [network]
        self.closed.sort(key=lambda item: adapter_index(item.adapter))

    def remove_closed(self, adapter: str) -> None:
        self.closed = [item for item in self.closed if item.adapter != adapter]

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    @classmethod
    def from_json(cls, text: str) -> "LiveSettings":
        data = json.loads(text)
        uplink = UplinkSettings(**data.get("uplink", {}))
        closed = [ClosedNetwork(**item) for item in data.get("closed", [])]
        return cls(
            hostname=data.get("hostname", "proxy-menow"),
            uplink=uplink,
            closed=closed,
            closed_can_talk=bool(data.get("closed_can_talk", False)),
            lldp_on_uplink=bool(data.get("lldp_on_uplink", True)),
        )


def adapter_index(name: str) -> int:
    match = ADAPTER_RE.fullmatch(name)
    return int(match.group(1)) if match else 999


def suggest_closed(adapter: str) -> ClosedNetwork:
    """Default for a newly detected adapter: 172.20.<n>0.1/24 with DHCP."""
    index = max(1, adapter_index(adapter))
    third = min(index * 10, 250)
    network = ClosedNetwork(adapter=adapter, label=f"Closed {index}", gateway=f"172.20.{third}.1", prefix=24)
    start, end = suggest_pool(network.gateway, network.prefix)
    network.dhcp_start, network.dhcp_end = start, end
    return network


def suggest_pool(gateway: str, prefix: int) -> tuple[str, str]:
    """A DHCP pool inside the subnet that does not contain the gateway."""
    try:
        iface = ipaddress.IPv4Interface(f"{gateway}/{prefix}")
    except ValueError:
        return "", ""
    hosts = list(iface.network.hosts()) if iface.network.num_addresses <= 65536 else []
    hosts = [item for item in hosts if item != iface.ip]
    if len(hosts) < 2:
        return "", ""
    if iface.network.prefixlen <= 24 and len(hosts) >= 200:
        base = int(iface.network.network_address)
        start, end = ipaddress.IPv4Address(base + 100), ipaddress.IPv4Address(base + 199)
        if not int(start) <= int(iface.ip) <= int(end):
            return str(start), str(end)
    half = len(hosts) // 2
    candidates = hosts[half:]
    if iface.ip in candidates or not candidates:
        candidates = hosts[:half] or hosts
    return str(candidates[0]), str(candidates[-1])


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------


def _ip(value: str, label: str) -> ipaddress.IPv4Address:
    try:
        return ipaddress.IPv4Address(value.strip())
    except ValueError as exc:
        raise LiveConfigError(f"{label}: {value!r} is not an IPv4 address") from exc


def parse_dns(value: str) -> tuple[ipaddress.IPv4Address, ...]:
    parts = [item for item in re.split(r"[\s,;]+", value.strip()) if item]
    if len(parts) > 3:
        raise LiveConfigError("Enter at most three DNS servers")
    return tuple(_ip(item, "DNS server") for item in parts)


def validate_uplink(uplink: UplinkSettings) -> ipaddress.IPv4Interface | None:
    if uplink.mode == "dhcp":
        return None
    if uplink.mode != "static":
        raise LiveConfigError("eth0 mode must be DHCP or static")
    try:
        iface = ipaddress.IPv4Interface(uplink.address.strip())
    except ValueError as exc:
        raise LiveConfigError(f"eth0 address must look like 192.168.1.20/24, not {uplink.address!r}") from exc
    if "/" not in uplink.address or not 8 <= iface.network.prefixlen <= 30:
        raise LiveConfigError("eth0 address needs a prefix between /8 and /30, for example 192.168.1.20/24")
    if iface.ip in (iface.network.network_address, iface.network.broadcast_address):
        raise LiveConfigError("eth0 address is the subnet or broadcast address")
    if uplink.gateway.strip():
        gateway = _ip(uplink.gateway, "eth0 gateway")
        if gateway not in iface.network or gateway == iface.ip:
            raise LiveConfigError("eth0 gateway must be another address in the eth0 subnet")
    parse_dns(uplink.dns)
    return iface


def validate_closed(network: ClosedNetwork) -> None:
    name = network.adapter
    if network.outbound not in OUTBOUND_CHOICES:
        raise LiveConfigError(f"{name}: unknown outbound policy {network.outbound!r}")
    try:
        prefix = int(network.prefix)
    except (TypeError, ValueError) as exc:
        raise LiveConfigError(f"{name}: prefix must be a number") from exc
    if not 8 <= prefix <= 30:
        raise LiveConfigError(f"{name}: prefix must be between /8 and /30")
    gateway = _ip(network.gateway, f"{name} gateway")
    iface = ipaddress.IPv4Interface(f"{gateway}/{prefix}")
    if gateway in (iface.network.network_address, iface.network.broadcast_address):
        raise LiveConfigError(f"{name}: gateway {gateway} is the subnet or broadcast address")
    if gateway.is_loopback or gateway.is_multicast or gateway.is_unspecified:
        raise LiveConfigError(f"{name}: gateway {gateway} is not a usable address")
    if network.dhcp:
        start = _ip(network.dhcp_start, f"{name} DHCP start")
        end = _ip(network.dhcp_end, f"{name} DHCP end")
        if start not in iface.network or end not in iface.network or int(start) > int(end):
            raise LiveConfigError(f"{name}: DHCP pool must be inside {iface.network} with start <= end")
        if int(start) <= int(gateway) <= int(end):
            raise LiveConfigError(f"{name}: DHCP pool contains the gateway {gateway}")
        if start == iface.network.network_address or end == iface.network.broadcast_address:
            raise LiveConfigError(f"{name}: DHCP pool includes the subnet or broadcast address")


def validate(settings: LiveSettings, present: Iterable[str] = (), uplink_network: ipaddress.IPv4Network | None = None) -> list[str]:
    """Raise LiveConfigError for blocking problems; return warnings."""
    warnings: list[str] = []
    if not HOSTNAME_RE.fullmatch(settings.hostname or ""):
        raise LiveConfigError("Hostname may use letters, digits and hyphens only")
    static = validate_uplink(settings.uplink)
    if static is not None:
        uplink_network = static.network
    seen: list[tuple[str, ipaddress.IPv4Network]] = []
    present_set = set(present)
    for network in settings.closed:
        if network.adapter == UPLINK or not ADAPTER_RE.fullmatch(network.adapter):
            raise LiveConfigError(f"{network.adapter} cannot be a closed network")
        validate_closed(network)
        subnet = network.network()
        for other_name, other in seen:
            if subnet.overlaps(other):
                raise LiveConfigError(f"{network.adapter} ({subnet}) overlaps {other_name} ({other})")
        if uplink_network is not None and subnet.overlaps(uplink_network):
            raise LiveConfigError(
                f"{network.adapter} ({subnet}) overlaps the eth0 network ({uplink_network}); pick another subnet"
            )
        seen.append((network.adapter, subnet))
        if present_set and network.adapter not in present_set:
            warnings.append(f"{network.adapter} is set up but not attached right now; it is skipped")
    return warnings


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


def active_closed(settings: LiveSettings, present: Iterable[str] | None) -> list[ClosedNetwork]:
    if present is None:
        return list(settings.closed)
    present_set = set(present)
    return [item for item in settings.closed if item.adapter in present_set]


def build_appliance_config(settings: LiveSettings, present: Iterable[str] | None = None) -> appliance.ApplianceConfig:
    """Express live settings in the engine's model (router mode, restricted)."""
    closed = active_closed(settings, present)
    uplink_iface = validate_uplink(settings.uplink)
    interfaces = [
        appliance.Interface(name=UPLINK, dhcp=True)
        if uplink_iface is None
        else appliance.Interface(name=UPLINK, address=uplink_iface)
    ]
    interfaces.extend(appliance.Interface(name=item.adapter, address=item.interface()) for item in closed)

    rules: list[appliance.FirewallRule] = []
    masquerade_sources: list[ipaddress.IPv4Network] = []
    anywhere = ipaddress.IPv4Network("0.0.0.0/0")
    for item in closed:
        if item.outbound == "none":
            continue
        subnet = item.network()
        masquerade_sources.append(subnet)
        if item.outbound == "internet":
            for blocked in PRIVATE_RANGES:
                rules.append(
                    appliance.FirewallRule(
                        f"{item.adapter} no private ranges", "drop", "downstream-to-external", "any", subnet, blocked
                    )
                )
        rules.append(
            appliance.FirewallRule(f"{item.adapter} outbound", "allow", "downstream-to-external", "any", subnet, anywhere)
        )

    gateway = None
    dns: tuple[ipaddress.IPv4Address, ...] = ()
    if uplink_iface is not None:
        if settings.uplink.gateway.strip():
            gateway = ipaddress.IPv4Address(settings.uplink.gateway.strip())
        dns = parse_dns(settings.uplink.dns)
    return appliance.ApplianceConfig(
        hostname=settings.hostname,
        domain="",
        dns_servers=dns,
        interfaces=tuple(interfaces),
        external_gateway=gateway,
        operating_mode="router",
        route_internal=settings.closed_can_talk,
        forward_policy="restricted",
        firewall_rules=tuple(rules),
        egress_masquerade=appliance.EgressMasquerade(bool(masquerade_sources), tuple(masquerade_sources), ()),
    )


def input_commands(settings: LiveSettings, present: Iterable[str] | None = None) -> list[list[str]]:
    """Protect the appliance itself: nothing from eth0 except replies, ping, DHCP."""
    closed = active_closed(settings, present)
    commands = [
        ["iptables", "-N", "PROXYLITE-IN"],
        ["iptables", "-F", "PROXYLITE-IN"],
        ["iptables", "-I", "INPUT", "1", "-j", "PROXYLITE-IN"],
        ["iptables", "-A", "PROXYLITE-IN", "-i", "lo", "-j", "ACCEPT"],
        ["iptables", "-A", "PROXYLITE-IN", "-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"],
        ["iptables", "-A", "PROXYLITE-IN", "-p", "icmp", "-j", "ACCEPT"],
        ["iptables", "-A", "PROXYLITE-IN", "-i", UPLINK, "-p", "udp", "--sport", "67", "--dport", "68", "-j", "ACCEPT"],
        ["iptables", "-A", "PROXYLITE-IN", "-i", UPLINK, "-j", "DROP"],
    ]
    for item in closed:
        if item.dhcp:
            commands.append(["iptables", "-A", "PROXYLITE-IN", "-i", item.adapter, "-p", "udp", "--dport", "67", "-j", "ACCEPT"])
        if item.outbound != "none":
            for proto in ("udp", "tcp"):
                commands.append(["iptables", "-A", "PROXYLITE-IN", "-i", item.adapter, "-p", proto, "--dport", "53", "-j", "ACCEPT"])
        commands.append(["iptables", "-A", "PROXYLITE-IN", "-i", item.adapter, "-j", "DROP"])
    return commands


def dnsmasq_config(settings: LiveSettings, present: Iterable[str] | None = None) -> str | None:
    """DHCP for closed networks plus a DNS forwarder for those with outbound access."""
    closed = active_closed(settings, present)
    if not closed:
        return None
    lines = [
        "bind-dynamic",
        "no-hosts",
        f"resolv-file={UPSTREAM_RESOLV}",
        "cache-size=1000",
        "dhcp-authoritative",
    ]
    for item in closed:
        lines.append(f"interface={item.adapter}")
    for item in closed:
        tag = f"pool-{item.adapter}"
        if item.dhcp:
            netmask = item.network().netmask
            lines.append(f"dhcp-range=set:{tag},{item.dhcp_start},{item.dhcp_end},{netmask},12h")
            lines.append(f"dhcp-option=tag:{tag},option:router,{item.gateway}")
            if item.outbound != "none":
                lines.append(f"dhcp-option=tag:{tag},option:dns-server,{item.gateway}")
            else:
                lines.append(f"dhcp-option=tag:{tag},option:dns-server")
    return "\n".join(lines) + "\n"


def uplink_networkd(settings: LiveSettings) -> str:
    lines = ["[Match]", f"Name={UPLINK}", "", "[Network]", "IPv6AcceptRA=no", "LinkLocalAddressing=no"]
    if settings.uplink.mode == "dhcp":
        lines.extend(["DHCP=ipv4", "", "[DHCPv4]", "UseDNS=true", "UseHostname=false"])
    else:
        lines.append(f"Address={settings.uplink.address.strip()}")
        if settings.uplink.gateway.strip():
            lines.append(f"Gateway={settings.uplink.gateway.strip()}")
        lines.extend(f"DNS={item}" for item in parse_dns(settings.uplink.dns))
    return "\n".join(lines) + "\n"


def networkd_files(settings: LiveSettings, present: Iterable[str] | None = None) -> dict[str, str]:
    config = build_appliance_config(settings, present)
    files = appliance.networkd_files(config)
    files["10-eth0.network"] = uplink_networkd(settings)
    return files


# --------------------------------------------------------------------------
# Applying
# --------------------------------------------------------------------------


class Runner:
    """Runs commands; tests replace it with a recorder."""

    def run(self, command: list[str], allow_failure: bool = False) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(command, text=True, capture_output=True, check=False, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            if allow_failure:
                return subprocess.CompletedProcess(command, 127, "", str(exc))
            raise LiveConfigError(f"{command[0]} could not run: {exc}") from exc
        if result.returncode and not allow_failure:
            raise LiveConfigError(f"{' '.join(command)} failed: {(result.stderr or result.stdout).strip()}")
        return result


def _apply_iptables(commands: list[list[str]], runner: Runner) -> None:
    for command in commands:
        if "-N" in command:
            runner.run(command, allow_failure=True)
        elif "-I" in command:
            check = command.copy()
            index = check.index("-I")
            check[index] = "-C"
            if len(check) > index + 2 and check[index + 2].isdigit():
                del check[index + 2]
            if runner.run(check, allow_failure=True).returncode:
                runner.run(command)
        else:
            runner.run(command)


def _dnsmasq_pid() -> int | None:
    try:
        pid = int(DNSMASQ_PID.read_text(encoding="ascii").strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return None
    return pid


def _stop_dnsmasq(timeout: float = 5.0) -> None:
    """Stop dnsmasq and wait until it is gone, so the new one can bind port 53/67."""
    pid = _dnsmasq_pid()
    if pid is not None:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except OSError:
                break
            time.sleep(0.1)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
                time.sleep(0.3)
            except OSError:
                pass
    DNSMASQ_PID.unlink(missing_ok=True)


def apply(
    settings: LiveSettings,
    present: list[str],
    runner: Runner | None = None,
    root: Path = Path("/"),
    uplink_network: ipaddress.IPv4Network | None = None,
) -> list[str]:
    """Apply settings to the running system.  Returns warnings."""
    runner = runner or Runner()
    warnings = validate(settings, present, uplink_network)
    config = build_appliance_config(settings, present)
    closed = active_closed(settings, present)

    # Rewrite only what changed: networkd reconfigures a link whose file
    # changes, and restarting eth0's DHCP for an eth1 edit would cut the uplink
    # (and can leave a second lease behind).
    netdir = root / NETWORKD_DIR.relative_to("/")
    netdir.mkdir(parents=True, exist_ok=True)
    wanted = networkd_files(settings, present)
    changed: set[str] = set()
    for old in netdir.glob("*-eth*.network"):
        if old.name not in wanted:
            old.unlink()
            changed.add(old.name.split("-", 1)[1].removesuffix(".network"))
    for name, content in wanted.items():
        path = netdir / name
        try:
            same = path.read_text(encoding="utf-8") == content
        except OSError:
            same = False
        if not same:
            path.write_text(content, encoding="utf-8")
            changed.add(name.split("-", 1)[1].removesuffix(".network"))

    configured = {UPLINK} | {item.adapter for item in closed}
    for adapter in present:
        runner.run(["ip", "link", "set", "dev", adapter, "up"], allow_failure=True)
        if adapter not in configured and adapter in changed:
            runner.run(["ip", "-4", "address", "flush", "dev", adapter], allow_failure=True)
    if settings.hostname and root == Path("/"):
        try:
            socket.sethostname(settings.hostname)
            Path("/etc/hostname").write_text(settings.hostname + "\n", encoding="ascii")
        except OSError:
            pass
    if changed:
        runner.run(["networkctl", "reload"], allow_failure=True)
        for adapter in sorted(configured & set(present) & changed, key=adapter_index):
            if adapter != UPLINK:
                # Drop an old address before networkd sets the new one.
                runner.run(["ip", "-4", "address", "flush", "dev", adapter], allow_failure=True)
            runner.run(["networkctl", "reconfigure", adapter], allow_failure=True)

    if root == Path("/"):
        Path("/proc/sys/net/ipv4/ip_forward").write_text("1\n", encoding="ascii")
    # Keep forwarding closed while the chains are flushed and rebuilt.
    runner.run(["iptables", "-P", "FORWARD", "DROP"], allow_failure=True)
    _apply_iptables(appliance.iptables_commands(config), runner)
    _apply_iptables(input_commands(settings, present), runner)

    conf = dnsmasq_config(settings, present)
    path = root / DNSMASQ_CONF.relative_to("/")
    try:
        previous = path.read_text(encoding="utf-8")
    except OSError:
        previous = None
    live_system = root == Path("/")
    running = _dnsmasq_pid() is not None if live_system else previous is not None
    if conf != previous or (conf and not running):
        # Restart DHCP/DNS only when its configuration changed (or it died).
        if live_system:
            _stop_dnsmasq()
        if conf:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(conf, encoding="utf-8")
            (root / "run" / "proxylite").mkdir(parents=True, exist_ok=True)
            runner.run(["dnsmasq", f"--conf-file={DNSMASQ_CONF}", f"--pid-file={DNSMASQ_PID}"])
        else:
            path.unlink(missing_ok=True)

    mode = "rx-only" if not settings.lldp_on_uplink else "rx-and-tx"
    runner.run(["lldpcli", "configure", "ports", UPLINK, "lldp", "status", mode], allow_failure=True)
    runner.run(["lldpcli", "configure", "system", "hostname", settings.hostname], allow_failure=True)

    save(settings, root / SETTINGS_PATH.relative_to("/"))
    return warnings


def save(settings: LiveSettings, path: Path = SETTINGS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(settings.to_json(), encoding="utf-8")


def load(path: Path = SETTINGS_PATH) -> LiveSettings | None:
    try:
        return LiveSettings.from_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None


# --------------------------------------------------------------------------
# Observing the running system
# --------------------------------------------------------------------------


@dataclass
class AdapterState:
    name: str
    mac: str = ""
    carrier: bool = False
    operstate: str = "unknown"
    addresses: tuple[str, ...] = ()
    driver: str = ""
    speed: str = ""
    admin_up: bool = True  # IFF_UP set


def _admin_up(flags: str) -> bool:
    try:
        return bool(int(flags, 16) & 0x1)
    except ValueError:
        return True


def discover(sys_class_net: Path = Path("/sys/class/net")) -> list[str]:
    """Ethernet adapters present right now (eth0, eth1, ...)."""
    try:
        names = [item.name for item in sys_class_net.iterdir()]
    except OSError:
        return []
    return sorted((name for name in names if ADAPTER_RE.fullmatch(name)), key=adapter_index)


def _read(path: Path, default: str = "") -> str:
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return default


def adapter_states(sys_class_net: Path = Path("/sys/class/net"), addresses: dict[str, list[str]] | None = None) -> list[AdapterState]:
    addresses = addresses if addresses is not None else ip_addresses()
    states = []
    for name in discover(sys_class_net):
        base = sys_class_net / name
        driver = ""
        try:
            driver = os.path.basename(os.readlink(base / "device" / "driver"))
        except OSError:
            pass
        speed = _read(base / "speed")
        states.append(
            AdapterState(
                name=name,
                mac=_read(base / "address"),
                carrier=_read(base / "carrier", "0") == "1",
                operstate=_read(base / "operstate", "unknown"),
                addresses=tuple(addresses.get(name, [])),
                driver=driver,
                speed="" if speed in ("", "-1") else f"{speed}M",
                admin_up=_admin_up(_read(base / "flags", "0x1")),
            )
        )
    return states


def parse_ip_addresses(text: str) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return result
    for link in data:
        name = link.get("ifname", "")
        for info in link.get("addr_info", []):
            if info.get("family") == "inet" and info.get("local"):
                result.setdefault(name, []).append(f"{info['local']}/{info.get('prefixlen', 32)}")
    return result


def ip_addresses() -> dict[str, list[str]]:
    try:
        output = subprocess.run(["ip", "-j", "-4", "address", "show"], text=True, capture_output=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return parse_ip_addresses(output)


def default_gateway() -> str:
    try:
        output = subprocess.run(["ip", "-j", "-4", "route", "show", "default"], text=True, capture_output=True, timeout=3).stdout
        data = json.loads(output or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    for route in data:
        if route.get("gateway"):
            return f"{route['gateway']} via {route.get('dev', '?')}"
    return ""


def uplink_network(addresses: dict[str, list[str]]) -> ipaddress.IPv4Network | None:
    for value in addresses.get(UPLINK, []):
        try:
            return ipaddress.IPv4Interface(value).network
        except ValueError:
            continue
    return None


def route_table() -> list[str]:
    try:
        output = subprocess.run(["ip", "-4", "route", "show"], text=True, capture_output=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [line for line in output.splitlines() if line.strip()]


def upstream_dns() -> list[str]:
    try:
        text = Path(UPSTREAM_RESOLV).read_text(encoding="ascii")
    except OSError:
        return []
    servers = [line.split()[1] for line in text.splitlines() if line.startswith("nameserver") and len(line.split()) > 1]
    return list(dict.fromkeys(servers))


def parse_lldp_neighbors(text: str) -> dict[str, str]:
    """Map adapter -> 'system / port' from `lldpcli -f json show neighbors`."""
    result: dict[str, str] = {}
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return result
    interfaces = data.get("lldp", {}).get("interface", [])
    if isinstance(interfaces, dict):
        # lldpd emits {"eth1": {...}} or a list of single-key dicts.
        interfaces = [interfaces]
    for entry in interfaces:
        if not isinstance(entry, dict):
            continue
        for name, details in entry.items():
            if not isinstance(details, dict):
                continue
            chassis = details.get("chassis", {})
            system = ""
            if isinstance(chassis, dict):
                if "name" in chassis and isinstance(chassis["name"], dict):
                    system = chassis["name"].get("value", "")
                else:
                    for key, value in chassis.items():
                        if isinstance(value, dict):
                            system = key if key not in ("id", "descr", "mgmt-ip", "capability") else system
                            break
            port = details.get("port", {})
            port_name = ""
            if isinstance(port, dict):
                descr = port.get("descr")
                port_id = port.get("id")
                if isinstance(descr, str) and descr:
                    port_name = descr
                elif isinstance(port_id, dict):
                    port_name = str(port_id.get("value", ""))
            label = " / ".join(item for item in (system, port_name) if item)
            if label:
                previous = result.get(name)
                result[name] = label if not previous else f"{previous}; {label}"
    return result


def lldp_neighbors() -> dict[str, str]:
    try:
        output = subprocess.run(["lldpcli", "-f", "json", "show", "neighbors"], text=True, capture_output=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return parse_lldp_neighbors(output)


def tcp_check(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def dns_check(name: str = "deb.debian.org") -> bool:
    try:
        return bool(socket.getaddrinfo(name, 443, socket.AF_INET, socket.SOCK_STREAM))
    except OSError:
        return False


def floppy_summary() -> str:
    try:
        return FLOPPY_MARKER.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def dhcp_leases(path: Path = Path("/var/lib/misc/dnsmasq.leases")) -> list[tuple[str, str, str]]:
    """(ip, mac, hostname) handed out by the appliance."""
    leases = []
    try:
        for line in path.read_text(encoding="ascii", errors="replace").splitlines():
            parts = line.split()
            if len(parts) >= 4:
                leases.append((parts[2], parts[1], parts[3] if parts[3] != "*" else ""))
    except OSError:
        pass
    return leases
