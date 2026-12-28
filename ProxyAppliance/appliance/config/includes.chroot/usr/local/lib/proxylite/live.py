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
    "none": "No Internet (blocked)",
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
    # DHCP relay: address(es) of a DHCP server inside another closed network.
    # When set, this network relays instead of handing out its own pool.
    relay: str = ""
    # Other closed networks this one may open connections to: "eth2 eth3" or "all".
    reach: str = ""

    def interface(self) -> ipaddress.IPv4Interface:
        return ipaddress.IPv4Interface(f"{self.gateway}/{self.prefix}")

    def network(self) -> ipaddress.IPv4Network:
        return self.interface().network

    def dhcp_mode(self) -> str:
        """server (this appliance), relay (to another server) or off."""
        if self.relay.strip():
            return "relay"
        return "server" if self.dhcp else "off"

    def relay_servers(self) -> tuple[ipaddress.IPv4Address, ...]:
        return tuple(_ip(item, f"{self.adapter} DHCP relay server") for item in _split(self.relay))

    def reach_targets(self) -> tuple[str, ...]:
        return tuple(item.lower() for item in _split(self.reach))


def _split(value: str) -> list[str]:
    return [item for item in re.split(r"[\s,;]+", (value or "").strip()) if item]


FORWARD_PROTOCOLS = ("tcp", "udp", "tcp+udp")
FORWARD_PROTOCOL_LABELS = {"tcp": "TCP", "udp": "UDP", "tcp+udp": "TCP and UDP"}
MAX_FORWARDS = 32


@dataclass
class PortForward:
    """A pinhole from the eth0 side to one machine in a closed network."""

    name: str = ""
    protocol: str = "tcp"
    port: int = 3389  # port on the appliance's eth0 address
    target: str = ""  # machine in a closed network
    target_port: int = 3389
    allowed_from: str = ""  # optional CIDRs on the eth0 side; empty = anyone
    enabled: bool = True

    def protocols(self) -> tuple[str, ...]:
        return ("tcp", "udp") if self.protocol == "tcp+udp" else (self.protocol,)

    def sources(self) -> tuple[ipaddress.IPv4Network, ...]:
        result = []
        for item in _split(self.allowed_from):
            try:
                result.append(ipaddress.IPv4Network(item, strict=False))
            except ValueError as exc:
                raise LiveConfigError(f"Forward {self.label()}: {item!r} is not an address or network") from exc
        return tuple(result)

    def label(self) -> str:
        return self.name or f"{self.port}->{self.target}:{self.target_port}"


MAX_ROUTES = 64


@dataclass
class RouteSetting:
    """A subnet outside the appliance, reached through a next-hop router.

    The next hop sits on the eth0 side (another production router) or inside a
    closed network (a lab router or layer-3 switch with subnets behind it).
    """

    name: str = ""
    destination: str = ""  # a.b.c.d/nn
    next_hop: str = ""
    metric: int = 100
    enabled: bool = True

    def network(self) -> ipaddress.IPv4Network:
        try:
            return ipaddress.IPv4Network(self.destination.strip(), strict=False)
        except ValueError as exc:
            raise LiveConfigError(f"Route {self.label()}: {self.destination!r} is not a subnet like 10.50.0.0/16") from exc

    def hop(self) -> ipaddress.IPv4Address:
        return _ip(self.next_hop, f"Route {self.label()} next hop")

    def label(self) -> str:
        return self.name or f"{self.destination} via {self.next_hop}"


@dataclass
class LiveSettings:
    hostname: str = "proxy-menow"
    uplink: UplinkSettings = field(default_factory=UplinkSettings)
    closed: list[ClosedNetwork] = field(default_factory=list)
    closed_can_talk: bool = False
    lldp_on_uplink: bool = True
    forwards: list[PortForward] = field(default_factory=list)
    routes: list[RouteSetting] = field(default_factory=list)
    # Optional: replaces eth0's gateway (from DHCP or the static setting).
    default_gateway: str = ""
    # Adapter name -> MAC address.  The eth order can change between starts, so
    # settings follow the MAC address, never just the name.
    macs: dict[str, str] = field(default_factory=dict)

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
            forwards=[PortForward(**item) for item in data.get("forwards", [])],
            routes=[RouteSetting(**item) for item in data.get("routes", [])],
            default_gateway=str(data.get("default_gateway", "")),
            macs={str(name): str(mac).lower() for name, mac in data.get("macs", {}).items()},
        )


def adapter_index(name: str) -> int:
    match = ADAPTER_RE.fullmatch(name)
    return int(match.group(1)) if match else 999


def record_macs(settings: LiveSettings, present: dict[str, str]) -> None:
    """Remember which adapter (MAC) each configured name stands for."""
    configured = {UPLINK} | {item.adapter for item in settings.closed}
    macs = {name: mac for name, mac in settings.macs.items() if name in configured}
    for name in configured:
        if present.get(name) and (name not in macs or name == UPLINK):
            macs[name] = present[name].lower()
    settings.macs = dict(sorted(macs.items(), key=lambda item: adapter_index(item[0])))


def plan_renames(saved: dict[str, str], present: dict[str, str], starting: bool = False) -> dict[str, str]:
    """{current name: wanted name} so that every known MAC gets its saved name.

    An unknown adapter never inherits a saved name (it could sit on the
    production switch while the settings would start a DHCP server there); it
    gets a free name and waits to be set up.  Only a missing uplink is taken
    over, because eth0 offers no services: at start by the first unknown
    adapter, later only by a new adapter that the kernel itself named eth0.
    """
    by_mac = {mac.lower(): name for name, mac in saved.items()}
    wanted: dict[str, str] = {}
    unknown = []
    for name in sorted(present, key=adapter_index):
        known = by_mac.get(present[name].lower())
        if known is not None and known not in wanted.values():
            wanted[name] = known
        else:
            unknown.append(name)
    if UPLINK in saved and UPLINK not in wanted.values() and unknown and (starting or UPLINK in unknown):
        heir = UPLINK if UPLINK in unknown else unknown[0]
        unknown.remove(heir)
        wanted[heir] = UPLINK
    for name in unknown:
        if name not in saved and name not in wanted.values():
            wanted[name] = name
    for name in unknown:
        if name not in wanted:
            taken = set(saved) | set(wanted.values()) | {UPLINK}
            wanted[name] = next(f"eth{index}" for index in range(1, 100) if f"eth{index}" not in taken)
    return {name: target for name, target in wanted.items() if name != target}


def rename_adapters(renames: dict[str, str], runner: "Runner | None" = None) -> None:
    """Rename in two steps, so that swapping two names works."""
    runner = runner or Runner()
    steps = list(enumerate(sorted(renames.items(), key=lambda item: adapter_index(item[0]))))
    for index, (name, _) in steps:
        runner.run(["ip", "-4", "address", "flush", "dev", name], allow_failure=True)
        runner.run(["ip", "link", "set", "dev", name, "down"])
        runner.run(["ip", "link", "set", "dev", name, "name", f"pmnow{index}"])
    for index, (_, target) in steps:
        runner.run(["ip", "link", "set", "dev", f"pmnow{index}", "name", target])
        runner.run(["ip", "link", "set", "dev", target, "up"], allow_failure=True)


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
    for target in network.reach_targets():
        if target != "all" and (not ADAPTER_RE.fullmatch(target) or target == UPLINK):
            raise LiveConfigError(f"{name}: 'May reach' takes closed adapters such as eth2, or all (not {target!r})")
        if target == name:
            raise LiveConfigError(f"{name}: 'May reach' cannot name the network itself")
    if network.dhcp_mode() == "relay":
        servers = network.relay_servers()
        if len(servers) > 2:
            raise LiveConfigError(f"{name}: relay to at most two DHCP servers")
        for server in servers:
            if server in iface.network:
                raise LiveConfigError(
                    f"{name}: {server} is on this network itself; set DHCP to Off and let it answer directly"
                )
    elif network.dhcp:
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
    closed_names = {item.adapter for item in settings.closed}
    for network in settings.closed:
        for target in network.reach_targets():
            if target != "all" and target not in closed_names:
                warnings.append(f"{network.adapter} may reach {target}, but {target} is not a closed network yet")
        if network.dhcp_mode() == "relay":
            for server in network.relay_servers():
                home = relay_home(settings, server)
                if home is None:
                    raise LiveConfigError(
                        f"{network.adapter}: DHCP server {server} must be inside another closed network"
                    )
    if len(settings.forwards) > MAX_FORWARDS:
        raise LiveConfigError(f"At most {MAX_FORWARDS} port forwards")
    listening: dict[tuple[str, int], str] = {}
    for forward in settings.forwards:
        validate_forward(forward, settings)
        if not forward.enabled:
            continue
        for proto in forward.protocols():
            key = (proto, int(forward.port))
            if key in listening:
                raise LiveConfigError(
                    f"eth0 {proto.upper()} port {forward.port} is used by both {listening[key]} and {forward.label()}"
                )
            listening[key] = forward.label()
        home = relay_home(settings, ipaddress.IPv4Address(forward.target.strip()))
        if present_set and home is not None and home.adapter not in present_set:
            warnings.append(f"Forward {forward.label()} waits for {home.adapter} to be attached")
    if len(settings.routes) > MAX_ROUTES:
        raise LiveConfigError(f"At most {MAX_ROUTES} routes")
    seen_routes: dict[tuple[str, int], str] = {}
    for route in settings.routes:
        route_warnings = validate_route(route, settings, uplink_network)
        if not route.enabled:
            continue
        warnings.extend(route_warnings)
        key = (str(route.network()), int(route.metric))
        if key in seen_routes:
            raise LiveConfigError(
                f"Routes {seen_routes[key]} and {route.label()} both go to {key[0]} with metric {key[1]}; give one another metric"
            )
        seen_routes[key] = route.label()
        home = route_home(settings, route)
        if present_set and home is not None and home.adapter not in present_set:
            warnings.append(f"Route {route.label()} waits for {home.adapter} to be attached")
    if settings.default_gateway.strip():
        gateway = _ip(settings.default_gateway, "Default gateway")
        if any(gateway in item.network() for item in settings.closed):
            raise LiveConfigError("Default gateway must be on eth0's network, not in a closed network")
        if uplink_network is not None and gateway not in uplink_network:
            raise LiveConfigError(f"Default gateway {gateway} is not in eth0's network ({uplink_network})")
        if static is not None and gateway == static.ip:
            raise LiveConfigError("Default gateway cannot be eth0's own address")
        if uplink_network is None:
            warnings.append(f"Default gateway {gateway} is used once eth0 has an address in its network")
    return warnings


def validate_forward(forward: PortForward, settings: "LiveSettings | None" = None) -> None:
    label = forward.label()
    if forward.protocol not in FORWARD_PROTOCOLS:
        raise LiveConfigError(f"Forward {label}: protocol must be TCP, UDP or both")
    for value, what in ((forward.port, "eth0 port"), (forward.target_port, "target port")):
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise LiveConfigError(f"Forward {label}: {what} must be a number") from exc
        if not 1 <= number <= 65535:
            raise LiveConfigError(f"Forward {label}: {what} must be between 1 and 65535")
    target = _ip(forward.target, f"Forward {label} target")
    forward.sources()
    if settings is not None:
        home = relay_home(settings, target)
        if home is None:
            raise LiveConfigError(f"Forward {label}: {target} must be a machine inside a closed network")
        if target == home.interface().ip:
            raise LiveConfigError(f"Forward {label}: {target} is the appliance itself; use a lab machine's address")
        if target in (home.network().network_address, home.network().broadcast_address):
            raise LiveConfigError(f"Forward {label}: {target} is not a host address")


def active_forwards(settings: "LiveSettings", present: Iterable[str] | None = None) -> list[tuple[PortForward, "ClosedNetwork"]]:
    """Enabled forwards whose target's closed network is attached now."""
    active = {item.adapter for item in active_closed(settings, present)}
    result = []
    for forward in settings.forwards:
        if not forward.enabled:
            continue
        try:
            home = relay_home(settings, ipaddress.IPv4Address(forward.target.strip()))
        except ValueError:
            continue
        if home is not None and home.adapter in active:
            result.append((forward, home))
    return result


def relay_home(settings: "LiveSettings", server: ipaddress.IPv4Address) -> "ClosedNetwork | None":
    """The closed network that holds an address: directly, or behind a lab
    router reached through a route whose next hop is in that network."""
    direct = next((item for item in settings.closed if server in item.network()), None)
    if direct is not None:
        return direct
    best: tuple[int, ClosedNetwork] | None = None
    for route in settings.routes:
        if not route.enabled:
            continue
        try:
            network = route.network()
        except LiveConfigError:
            continue
        home = route_home(settings, route)
        if home is not None and server in network and (best is None or network.prefixlen > best[0]):
            best = (network.prefixlen, home)
    return best[1] if best else None


def route_home(settings: "LiveSettings", route: RouteSetting) -> "ClosedNetwork | None":
    """The closed network whose subnet holds the route's next hop (None = eth0 side)."""
    try:
        hop = route.hop()
    except LiveConfigError:
        return None
    return next((item for item in settings.closed if hop in item.network()), None)


def route_adapter(settings: "LiveSettings", route: RouteSetting) -> str:
    home = route_home(settings, route)
    return home.adapter if home is not None else UPLINK


def routed_subnets(settings: "LiveSettings", adapter: str) -> list[ipaddress.IPv4Network]:
    """Subnets behind a lab router in the given closed network."""
    result = []
    for route in settings.routes:
        if route.enabled and route_adapter(settings, route) == adapter:
            try:
                result.append(route.network())
            except LiveConfigError:
                continue
    return result


def validate_route(route: RouteSetting, settings: "LiveSettings",
                   uplink_net: ipaddress.IPv4Network | None = None) -> list[str]:
    """Raise for a broken route; return warnings."""
    warnings: list[str] = []
    label = route.label()
    network = route.network()
    if network.prefixlen == 0:
        raise LiveConfigError(f"Route {label}: use 'Default gateway' for 0.0.0.0/0")
    hop = route.hop()
    try:
        metric = int(route.metric)
    except (TypeError, ValueError) as exc:
        raise LiveConfigError(f"Route {label}: metric must be a number") from exc
    if not 1 <= metric <= 32767:
        raise LiveConfigError(f"Route {label}: metric must be between 1 and 32767")
    if hop in network:
        raise LiveConfigError(f"Route {label}: the next hop {hop} cannot be inside {network} itself")
    for item in settings.closed:
        if network.overlaps(item.network()):
            raise LiveConfigError(f"Route {label}: {network} overlaps closed network {item.adapter} ({item.network()})")
    if uplink_net is not None and network.overlaps(uplink_net):
        raise LiveConfigError(f"Route {label}: {network} overlaps the eth0 network ({uplink_net})")
    home = route_home(settings, route)
    if home is not None:
        if hop == home.interface().ip:
            raise LiveConfigError(f"Route {label}: {hop} is the appliance itself; use the lab router's address")
    elif uplink_net is not None:
        if hop not in uplink_net:
            raise LiveConfigError(
                f"Route {label}: next hop {hop} must be in eth0's network ({uplink_net}) or in a closed network"
            )
    else:
        warnings.append(f"Route {label}: next hop {hop} is used once eth0 has an address in its network")
    return warnings


def reach_pairs(settings: "LiveSettings", present: Iterable[str] | None = None) -> list[tuple[str, str]]:
    """(from, to) adapter pairs allowed by the per-network 'May reach' lists."""
    closed = active_closed(settings, present)
    names = [item.adapter for item in closed]
    pairs: list[tuple[str, str]] = []
    for item in closed:
        targets = item.reach_targets()
        wanted = [name for name in names if name != item.adapter] if "all" in targets else list(targets)
        for target in wanted:
            if target in names and target != item.adapter and (item.adapter, target) not in pairs:
                pairs.append((item.adapter, target))
    return pairs


def relay_routes(settings: "LiveSettings", present: Iterable[str] | None = None) -> list[tuple[ClosedNetwork, ClosedNetwork, ipaddress.IPv4Address]]:
    """(relaying network, network holding the server, server) for active relays."""
    closed = active_closed(settings, present)
    active = {item.adapter for item in closed}
    routes = []
    for item in closed:
        if item.dhcp_mode() != "relay":
            continue
        for server in item.relay_servers():
            home = relay_home(settings, server)
            if home is not None and home.adapter in active:
                routes.append((item, home, server))
    return routes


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
        # Subnets behind a lab router in this network get the same outbound policy.
        for subnet in [item.network(), *routed_subnets(settings, item.adapter)]:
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

    active_names = {item.adapter for item in closed}
    static_routes = []
    for route in settings.routes:
        adapter = route_adapter(settings, route)
        if route.enabled and adapter in active_names:
            static_routes.append(
                appliance.StaticRoute(route.label(), adapter, route.network(), route.hop(), int(route.metric))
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
        static_routes=tuple(static_routes),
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
    for _, home, server in relay_routes(settings, present):
        # Replies from the DHCP server to the relay agent (our gateway address).
        commands.append(
            ["iptables", "-A", "PROXYLITE-IN", "-i", home.adapter, "-s", f"{server}/32", "-p", "udp", "--dport", "67", "-j", "ACCEPT"]
        )
    for item in closed:
        if item.dhcp_mode() != "off":
            commands.append(["iptables", "-A", "PROXYLITE-IN", "-i", item.adapter, "-p", "udp", "--dport", "67", "-j", "ACCEPT"])
        if item.outbound != "none":
            for proto in ("udp", "tcp"):
                commands.append(["iptables", "-A", "PROXYLITE-IN", "-i", item.adapter, "-p", proto, "--dport", "53", "-j", "ACCEPT"])
        commands.append(["iptables", "-A", "PROXYLITE-IN", "-i", item.adapter, "-j", "DROP"])
    return commands


def forward_commands(settings: LiveSettings, present: Iterable[str] | None = None) -> list[list[str]]:
    """The engine's forwarding rules plus per-network reach and relay renewals,
    inserted before the chain's final DROP."""
    commands = appliance.iptables_commands(build_appliance_config(settings, present))
    extra: list[list[str]] = []
    if not settings.closed_can_talk:
        for source, target in reach_pairs(settings, present):
            extra.append(["iptables", "-A", "PROXYLITE-FWD", "-i", source, "-o", target, "-j", "ACCEPT"])
    for item, home, server in relay_routes(settings, present):
        # Clients renew their lease directly with the server (unicast).
        extra.append(
            ["iptables", "-A", "PROXYLITE-FWD", "-i", item.adapter, "-o", home.adapter, "-d", f"{server}/32",
             "-p", "udp", "--dport", "67", "-j", "ACCEPT"]
        )
    nat: list[list[str]] = []
    for forward, home in active_forwards(settings, present):
        target = forward.target.strip()
        sources = forward.sources() or (None,)
        for proto in forward.protocols():
            for source in sources:
                match = ["-s", str(source)] if source is not None else []
                # Pinhole: eth0:port -> lab machine:target_port, and let that flow through.
                nat.append(
                    ["iptables", "-t", "nat", "-A", "PROXYLITE-DNAT", "-i", UPLINK, *match, "-p", proto,
                     "--dport", str(forward.port), "-j", "DNAT", "--to-destination", f"{target}:{forward.target_port}"]
                )
                extra.append(
                    ["iptables", "-A", "PROXYLITE-FWD", "-i", UPLINK, "-o", home.adapter, *match, "-d", f"{target}/32",
                     "-p", proto, "--dport", str(forward.target_port), "-m", "conntrack", "--ctstate", "DNAT", "-j", "ACCEPT"]
                )
    final = ["iptables", "-A", "PROXYLITE-FWD", "-j", "DROP"]
    index = commands.index(final)
    return commands[:index] + extra + commands[index:] + nat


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
        if item.dhcp_mode() == "relay":
            for server in item.relay_servers():
                # dnsmasq relays requests arriving on this gateway address to the server.
                lines.append(f"dhcp-relay={item.gateway},{server}")
        elif item.dhcp:
            netmask = item.network().netmask
            lines.append(f"dhcp-range=set:{tag},{item.dhcp_start},{item.dhcp_end},{netmask},12h")
            lines.append(f"dhcp-option=tag:{tag},option:router,{item.gateway}")
            if item.outbound != "none":
                lines.append(f"dhcp-option=tag:{tag},option:dns-server,{item.gateway}")
            else:
                lines.append(f"dhcp-option=tag:{tag},option:dns-server")
    return "\n".join(lines) + "\n"


def uplink_networkd(settings: LiveSettings) -> str:
    override = settings.default_gateway.strip()
    lines = ["[Match]", f"Name={UPLINK}", "", "[Network]", "IPv6AcceptRA=no", "LinkLocalAddressing=no"]
    if settings.uplink.mode == "dhcp":
        # ClientIdentifier=mac: one stable identity, so the upstream DHCP server
        # does not see two clients (and keep a stale lease) during boot.
        lines.extend(["DHCP=ipv4", "", "[DHCPv4]", "ClientIdentifier=mac", "UseDNS=true", "UseHostname=false"])
        if override:
            lines.append("UseGateway=false")
    else:
        lines.append(f"Address={settings.uplink.address.strip()}")
        if settings.uplink.gateway.strip() and not override:
            lines.append(f"Gateway={settings.uplink.gateway.strip()}")
        lines.extend(f"DNS={item}" for item in parse_dns(settings.uplink.dns))
    if override:
        lines.extend(["", "[Route]", f"Gateway={override}"])
    for route in settings.routes:
        if route.enabled and route_adapter(settings, route) == UPLINK:
            lines.extend(["", "[Route]", f"Destination={route.network()}", f"Gateway={route.hop()}", f"Metric={int(route.metric)}"])
    return "\n".join(lines) + "\n"


def networkd_files(settings: LiveSettings, present: Iterable[str] | None = None) -> dict[str, str]:
    config = build_appliance_config(settings, present)
    files = appliance.networkd_files(config)
    files["10-eth0.network"] = uplink_networkd(settings)
    for item in active_closed(settings, present):
        mac = settings.macs.get(item.adapter)
        if mac:
            # Another adapter that happens to get this name must not get this address.
            for name in files:
                if name.endswith(f"-{item.adapter}.network"):
                    files[name] = files[name].replace(f"Name={item.adapter}\n", f"Name={item.adapter}\nMACAddress={mac}\n", 1)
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

    ensure_resolver(root)
    if root == Path("/"):
        Path("/proc/sys/net/ipv4/ip_forward").write_text("1\n", encoding="ascii")
    # Keep forwarding closed while the chains are flushed and rebuilt.
    runner.run(["iptables", "-P", "FORWARD", "DROP"], allow_failure=True)
    _apply_iptables(forward_commands(settings, present), runner)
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


STUB_RESOLV = "/run/systemd/resolve/stub-resolv.conf"


def ensure_resolver(root: Path = Path("/")) -> None:
    """Point /etc/resolv.conf at systemd-resolved.

    live-boot leaves an empty /etc/resolv.conf at start, so the appliance's
    own name lookups failed once no other DHCP client filled it in.
    """
    path = root / "etc" / "resolv.conf"
    try:
        if path.is_symlink() and os.readlink(path) == STUB_RESOLV:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink() or path.exists():
            path.unlink()
        path.symlink_to(STUB_RESOLV)
    except OSError:
        pass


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
