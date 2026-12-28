#!/usr/bin/python3
"""Boot-time network configuration for the ProxyLite open appliance."""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


MAX_CONFIG_BYTES = 1_474_560
INTERFACE_RE = re.compile(r"eth([0-9]{1,2})$")
FLOPPY_MARKER = Path("/run/proxylite/floppy-config.txt")
# Settings saved by the live console (store.py); the console restores those.
SAVED_SETTINGS_MAGIC = b"PROXYMENOW-SETTINGS-"


class ApplianceConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Interface:
    name: str
    address: ipaddress.IPv4Interface | None = None
    dhcp: bool = False


@dataclass(frozen=True)
class DhcpPool:
    interface: str
    start: ipaddress.IPv4Address
    end: ipaddress.IPv4Address
    netmask: ipaddress.IPv4Address
    dns_servers: tuple[ipaddress.IPv4Address, ...] = ()


@dataclass(frozen=True)
class Netmap:
    interface: str
    isolated: ipaddress.IPv4Network
    masquerade: ipaddress.IPv4Network


@dataclass(frozen=True)
class Pinhole:
    interface: str
    isolated_ip: ipaddress.IPv4Address
    access_ip: ipaddress.IPv4Address


@dataclass(frozen=True)
class StaticRoute:
    name: str
    interface: str
    destination: ipaddress.IPv4Network
    gateway: ipaddress.IPv4Address
    metric: int


@dataclass(frozen=True)
class FirewallRule:
    name: str
    action: str
    direction: str
    protocol: str
    source: ipaddress.IPv4Network
    destination: ipaddress.IPv4Network
    destination_ports: tuple[int, ...] = ()


@dataclass(frozen=True)
class EgressMasquerade:
    enabled: bool = False
    sources: tuple[ipaddress.IPv4Network, ...] = ()
    preserved_destinations: tuple[ipaddress.IPv4Network, ...] = ()


@dataclass(frozen=True)
class ApplianceConfig:
    hostname: str
    domain: str
    dns_servers: tuple[ipaddress.IPv4Address, ...]
    interfaces: tuple[Interface, ...]
    external_gateway: ipaddress.IPv4Address | None
    operating_mode: str
    route_internal: bool
    forward_policy: str = "open"
    dhcp_pools: tuple[DhcpPool, ...] = ()
    netmaps: tuple[Netmap, ...] = ()
    pinholes: tuple[Pinhole, ...] = ()
    static_routes: tuple[StaticRoute, ...] = ()
    firewall_rules: tuple[FirewallRule, ...] = ()
    egress_masquerade: EgressMasquerade = field(default_factory=EgressMasquerade)

    @property
    def external(self) -> Interface:
        return next(item for item in self.interfaces if item.name == "eth0")

    @property
    def isolated(self) -> tuple[Interface, ...]:
        return tuple(item for item in self.interfaces if item.name != "eth0")


def _text(node: ET.Element | None, path: str, default: str = "") -> str:
    if node is None:
        return default
    value = node.findtext(path)
    return value.strip() if value else default


def _ipv4(value: str, label: str) -> ipaddress.IPv4Address:
    try:
        return ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError as exc:
        raise ApplianceConfigError(f"{label} is not a valid IPv4 address: {value!r}") from exc


def _network(address: str, netmask: str, label: str) -> ipaddress.IPv4Network:
    try:
        return ipaddress.IPv4Network(f"{address}/{netmask}", strict=False)
    except (ipaddress.AddressValueError, ipaddress.NetmaskValueError) as exc:
        raise ApplianceConfigError(f"{label} has an invalid address or netmask") from exc


def _cidr(value: str, label: str) -> ipaddress.IPv4Network:
    try:
        return ipaddress.IPv4Network(value, strict=True)
    except (ipaddress.AddressValueError, ipaddress.NetmaskValueError, ValueError) as exc:
        raise ApplianceConfigError(f"{label} is not a canonical IPv4 CIDR: {value!r}") from exc


def _read_config_bytes(path: Path) -> bytes:
    with path.open("rb", buffering=0) as stream:
        # Stop at the first NUL: an emulated floppy needs half a minute for all 1.44 MB.
        data = b""
        while len(data) <= MAX_CONFIG_BYTES and b"\0" not in data:
            part = stream.read(16 * 1024)
            if not part:
                break
            data += part
    if len(data) > MAX_CONFIG_BYTES:
        raise ApplianceConfigError("configuration device is larger than 1.44 MB")
    data = data.split(b"\0", 1)[0].strip()
    if not data:
        raise ApplianceConfigError("configuration device is empty")
    if b"<!ENTITY" in data.upper():
        raise ApplianceConfigError("XML entity declarations are not allowed")
    return data


def parse_config_bytes(data: bytes) -> ApplianceConfig:
    data = data.split(b"\0", 1)[0].strip()
    if len(data) > MAX_CONFIG_BYTES:
        raise ApplianceConfigError("configuration exceeds 1.44 MB")
    if b"<!ENTITY" in data.upper():
        raise ApplianceConfigError("XML entity declarations are not allowed")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ApplianceConfigError(f"configuration XML is invalid: {exc}") from exc
    if root.tag != "settings" or root.get("version") != "2":
        raise ApplianceConfigError("expected settings-v2 configuration")

    interfaces: list[Interface] = []
    seen: set[str] = set()
    for iface_node in root.findall("network/iface"):
        name = _text(iface_node, "dev")
        if name == "lo":
            continue
        match = INTERFACE_RE.fullmatch(name)
        if not match or name in seen:
            raise ApplianceConfigError(f"unsupported or duplicate interface: {name!r}")
        seen.add(name)
        ipconf = iface_node.find("ipconf")
        if ipconf is None:
            raise ApplianceConfigError(f"{name} has no ipconf")
        if ipconf.find("dhcp") is not None:
            interfaces.append(Interface(name=name, dhcp=True))
            continue
        address = _ipv4(_text(ipconf, "ip"), f"{name} address")
        network = _network(str(address), _text(ipconf, "netmask"), f"{name} network")
        interfaces.append(Interface(name=name, address=ipaddress.IPv4Interface(f"{address}/{network.prefixlen}")))

    interfaces.sort(key=lambda item: int(INTERFACE_RE.fullmatch(item.name).group(1)))
    if not interfaces or interfaces[0].name != "eth0":
        raise ApplianceConfigError("configuration must define eth0")
    isolated = [item for item in interfaces if item.name != "eth0"]
    if not 1 <= len(isolated) <= 9:
        raise ApplianceConfigError("configuration must define one to nine isolated interfaces")
    expected = [f"eth{index}" for index in range(1, len(isolated) + 1)]
    if [item.name for item in isolated] != expected:
        raise ApplianceConfigError("isolated interfaces must be contiguous from eth1")
    for item in isolated:
        if item.dhcp or item.address is None:
            raise ApplianceConfigError(f"{item.name} must have a static gateway address")
    real_networks = [item.address.network for item in isolated]
    for index, network in enumerate(real_networks):
        if any(network.overlaps(other) for other in real_networks[index + 1:]):
            raise ApplianceConfigError("isolated interface networks overlap")

    route = _text(root, "network/routes/route")
    external_gateway = _ipv4(route, "external gateway") if route else None
    external = interfaces[0]
    if external_gateway and external.address and external_gateway not in external.address.network:
        raise ApplianceConfigError("external gateway is outside the eth0 subnet")
    resolv = root.find("network/resolv")
    hostname = _text(resolv, "hostname", "proxylite")
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,58}[A-Za-z0-9])?", hostname):
        raise ApplianceConfigError("hostname contains unsupported characters")
    domain = _text(resolv, "domain")
    if domain and (len(domain) > 253 or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", domain)):
        raise ApplianceConfigError("domain contains unsupported characters")
    dns_servers = tuple(_ipv4(node.text.strip(), "DNS server") for node in root.findall("network/resolv/nameservers/nameserver") if node.text and node.text.strip())

    interface_by_name = {item.name: item for item in interfaces}
    dhcp_pools: list[DhcpPool] = []
    dhcp_interfaces: set[str] = set()
    for node in root.findall("dhcp_daemons/dhcpd"):
        name = _text(node, "dhcpd_if")
        iface = interface_by_name.get(name)
        if not iface or not iface.address or name == "eth0":
            raise ApplianceConfigError(f"DHCP refers to an invalid isolated interface: {name!r}")
        if name in dhcp_interfaces:
            raise ApplianceConfigError(f"multiple DHCP pools are configured for {name}")
        dhcp_interfaces.add(name)
        start = _ipv4(_text(node, "start"), f"{name} DHCP start")
        end = _ipv4(_text(node, "end"), f"{name} DHCP end")
        mask = _ipv4(_text(node, "subnet"), f"{name} DHCP netmask")
        if _network(str(iface.address.ip), str(mask), f"{name} DHCP subnet") != iface.address.network:
            raise ApplianceConfigError(f"{name} DHCP netmask does not match its interface")
        if start not in iface.address.network or end not in iface.address.network or int(start) > int(end):
            raise ApplianceConfigError(f"{name} DHCP pool is outside its interface network")
        if int(start) <= int(iface.address.ip) <= int(end):
            raise ApplianceConfigError(f"{name} DHCP pool includes the proxy gateway")
        pool_dns = tuple(_ipv4(item.text.strip(), f"{name} DHCP DNS") for item in node.findall("nameservers/nameserver") if item.text and item.text.strip())
        dhcp_pools.append(DhcpPool(name, start, end, mask, pool_dns))

    operating_mode = _text(root, "nat/mode", "proxy").lower()
    if operating_mode not in {"proxy", "router"}:
        raise ApplianceConfigError(f"unsupported operating mode: {operating_mode!r}")

    netmaps: list[Netmap] = []
    netmap_interfaces: set[str] = set()
    for node in root.findall("nat/netmap2"):
        source = node.find("src_net2")
        destination = node.find("dst_net2")
        name = _text(source, "dev")
        iface = interface_by_name.get(name)
        if not iface or name == "eth0" or iface.address is None:
            raise ApplianceConfigError(f"NETMAP refers to an invalid isolated interface: {name!r}")
        if name in netmap_interfaces:
            raise ApplianceConfigError(f"multiple NETMAP entries are configured for {name}")
        netmap_interfaces.add(name)
        inside = _network(_text(source, "src"), _text(source, "netmask"), f"{name} isolated NETMAP")
        outside = _network(_text(destination, "dst"), _text(destination, "netmask"), f"{name} masquerade NETMAP")
        if inside.prefixlen != outside.prefixlen or inside != iface.address.network:
            raise ApplianceConfigError(f"{name} NETMAP networks do not match its interface prefix")
        netmaps.append(Netmap(name, inside, outside))
    if operating_mode == "proxy" and netmap_interfaces != {item.name for item in isolated}:
        raise ApplianceConfigError("every isolated interface must have exactly one NETMAP in proxy mode")
    if operating_mode == "router" and netmaps:
        raise ApplianceConfigError("router mode must not contain NETMAP entries")
    mapped_networks = [item.masquerade for item in netmaps]
    for index, network in enumerate(mapped_networks):
        if any(network.overlaps(other) for other in mapped_networks[index + 1:]):
            raise ApplianceConfigError("masquerade networks overlap")
        if any(network.overlaps(real) for real in real_networks):
            raise ApplianceConfigError("a masquerade network overlaps an isolated network")

    pinholes: list[Pinhole] = []
    access_ips: set[ipaddress.IPv4Address] = set()
    for node in root.findall("nat/map"):
        name = _text(node, "src_dev")
        iface = interface_by_name.get(name)
        isolated_ip = _ipv4(_text(node, "src"), f"{name} pinhole source")
        access_ip = _ipv4(_text(node, "dst"), f"{name} pinhole destination")
        if not iface or not iface.address or name == "eth0" or isolated_ip not in iface.address.network:
            raise ApplianceConfigError(f"pinhole refers to an invalid address on {name!r}")
        if isolated_ip == iface.address.ip:
            raise ApplianceConfigError("pinhole cannot target an isolated gateway")
        if access_ip in access_ips:
            raise ApplianceConfigError(f"duplicate pinhole access address: {access_ip}")
        access_ips.add(access_ip)
        pinholes.append(Pinhole(name, isolated_ip, access_ip))
    if operating_mode == "router" and pinholes:
        raise ApplianceConfigError("router mode must not contain access-IP pinholes")

    static_routes: list[StaticRoute] = []
    route_keys: set[tuple[str, str, str]] = set()
    destination_metrics: set[tuple[str, int]] = set()
    for index, node in enumerate(root.findall("network/static_routes/route"), 1):
        name = _text(node, "name", f"Static route {index}")
        interface_name = _text(node, "dev")
        iface = interface_by_name.get(interface_name)
        if not iface or interface_name == "eth0" or not iface.address:
            raise ApplianceConfigError(f"static route {name!r} refers to an invalid downstream interface")
        destination = _cidr(_text(node, "destination"), f"static route {name!r} destination")
        gateway = _ipv4(_text(node, "gateway"), f"static route {name!r} gateway")
        try:
            metric = int(_text(node, "metric", "100"))
        except ValueError as exc:
            raise ApplianceConfigError(f"static route {name!r} metric is invalid") from exc
        if not 1 <= metric <= 32767:
            raise ApplianceConfigError(f"static route {name!r} metric must be between 1 and 32767")
        if gateway not in iface.address.network or gateway == iface.address.ip:
            raise ApplianceConfigError(f"static route {name!r} gateway is not a peer on {interface_name}")
        if any(destination.overlaps(network) for network in real_networks):
            raise ApplianceConfigError(f"static route {name!r} overlaps a directly attached downstream network")
        if external.address and destination.overlaps(external.address.network):
            raise ApplianceConfigError(f"static route {name!r} overlaps the external network")
        key = (str(destination), str(gateway), interface_name)
        if key in route_keys:
            raise ApplianceConfigError(f"static route {name!r} is duplicated")
        route_keys.add(key)
        metric_key = (str(destination), metric)
        if metric_key in destination_metrics:
            raise ApplianceConfigError(f"static routes to {destination} must use distinct metrics")
        destination_metrics.add(metric_key)
        static_routes.append(StaticRoute(name, interface_name, destination, gateway, metric))

    forward_policy = _text(root, "firewall/forward_policy", "open").lower()
    if forward_policy not in {"open", "restricted"}:
        raise ApplianceConfigError(f"unsupported firewall forward policy: {forward_policy!r}")
    firewall_rules: list[FirewallRule] = []
    for index, node in enumerate(root.findall("firewall/rules/rule"), 1):
        name = _text(node, "name", f"Firewall rule {index}")
        action = _text(node, "action", "allow").lower()
        if action not in {"allow", "drop"}:
            raise ApplianceConfigError(f"firewall rule {name!r} has an invalid action")
        direction = _text(node, "direction").lower()
        if direction not in {"external-to-downstream", "downstream-to-external"}:
            raise ApplianceConfigError(f"firewall rule {name!r} has an invalid direction")
        protocol = _text(node, "protocol").lower()
        if protocol not in {"tcp", "udp", "icmp", "any"}:
            raise ApplianceConfigError(f"firewall rule {name!r} has an invalid protocol")
        source = _cidr(_text(node, "source"), f"firewall rule {name!r} source")
        destination = _cidr(_text(node, "destination"), f"firewall rule {name!r} destination")
        ports: list[int] = []
        for port_node in node.findall("destination_ports/port"):
            try:
                port = int(str(port_node.text or "").strip())
            except ValueError as exc:
                raise ApplianceConfigError(f"firewall rule {name!r} contains an invalid destination port") from exc
            if not 1 <= port <= 65535:
                raise ApplianceConfigError(f"firewall rule {name!r} destination port is outside 1-65535")
            if port not in ports:
                ports.append(port)
        if len(ports) > 32:
            raise ApplianceConfigError(f"firewall rule {name!r} has more than 32 destination ports")
        if protocol not in {"tcp", "udp"} and ports:
            raise ApplianceConfigError(f"firewall rule {name!r} uses ports with a non-TCP/UDP protocol")
        firewall_rules.append(FirewallRule(name, action, direction, protocol, source, destination, tuple(ports)))

    egress_enabled = _text(root, "firewall/egress_masquerade/enabled", "false").lower() == "true"
    egress_sources = tuple(
        _cidr(str(node.text or "").strip(), "egress masquerade source")
        for node in root.findall("firewall/egress_masquerade/sources/source")
        if str(node.text or "").strip()
    )
    preserved_destinations = tuple(
        _cidr(str(node.text or "").strip(), "preserved masquerade destination")
        for node in root.findall("firewall/egress_masquerade/preserved_destinations/destination")
        if str(node.text or "").strip()
    )
    downstream_networks = real_networks + [item.destination for item in static_routes]
    if egress_enabled and not egress_sources:
        raise ApplianceConfigError("egress masquerade is enabled without a source CIDR")
    for source in egress_sources:
        if downstream_networks and not any(source.subnet_of(network) for network in downstream_networks):
            raise ApplianceConfigError(f"egress masquerade source {source} is not a downstream network")
    if operating_mode != "router" and (forward_policy != "open" or firewall_rules or egress_enabled):
        raise ApplianceConfigError("scoped firewall rules and egress masquerade require router mode")
    if forward_policy == "open" and firewall_rules:
        raise ApplianceConfigError("scoped firewall rules require restricted forwarding")

    internal = _text(root, "nat/enable_internal_routing", "false").lower() == "true"
    return ApplianceConfig(
        hostname=hostname,
        domain=domain,
        dns_servers=dns_servers,
        interfaces=tuple(interfaces),
        external_gateway=external_gateway,
        operating_mode=operating_mode,
        route_internal=internal,
        forward_policy=forward_policy,
        dhcp_pools=tuple(dhcp_pools),
        netmaps=tuple(netmaps),
        pinholes=tuple(pinholes),
        static_routes=tuple(static_routes),
        firewall_rules=tuple(firewall_rules),
        egress_masquerade=EgressMasquerade(egress_enabled, egress_sources, preserved_destinations),
    )


def load_config(path: str | os.PathLike[str]) -> ApplianceConfig:
    return parse_config_bytes(_read_config_bytes(Path(path)))


def networkd_files(config: ApplianceConfig) -> dict[str, str]:
    files: dict[str, str] = {}
    routes_by_interface: dict[str, list[StaticRoute]] = {}
    for route in config.static_routes:
        routes_by_interface.setdefault(route.interface, []).append(route)
    for iface in config.interfaces:
        lines = ["[Match]", f"Name={iface.name}", "", "[Network]", "IPv6AcceptRA=no", "LinkLocalAddressing=no"]
        if iface.dhcp:
            lines.append("DHCP=ipv4")
        else:
            lines.append(f"Address={iface.address}")
            if iface.name == "eth0" and config.external_gateway:
                lines.append(f"Gateway={config.external_gateway}")
        if iface.name == "eth0":
            lines.extend(f"DNS={server}" for server in config.dns_servers)
            if config.domain:
                lines.append(f"Domains={config.domain}")
        for route in routes_by_interface.get(iface.name, []):
            lines.extend([
                "",
                "[Route]",
                f"Destination={route.destination}",
                f"Gateway={route.gateway}",
                f"Metric={route.metric}",
            ])
        files[f"{10 + int(INTERFACE_RE.fullmatch(iface.name).group(1)):02d}-{iface.name}.network"] = "\n".join(lines) + "\n"
    return files


def iptables_commands(config: ApplianceConfig) -> list[list[str]]:
    commands: list[list[str]] = []
    for table, parent, chain in (
        ("filter", "FORWARD", "PROXYLITE-FWD"),
        ("nat", "PREROUTING", "PROXYLITE-DNAT"),
        ("nat", "POSTROUTING", "PROXYLITE-SNAT"),
    ):
        prefix = ["iptables"] if table == "filter" else ["iptables", "-t", table]
        commands.extend([prefix + ["-N", chain], prefix + ["-F", chain], prefix + ["-I", parent, "1", "-j", chain]])
    commands.append(["iptables", "-A", "PROXYLITE-FWD", "-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"])
    if config.forward_policy == "open":
        for iface in config.isolated:
            commands.append(["iptables", "-A", "PROXYLITE-FWD", "-i", "eth0", "-o", iface.name, "-j", "ACCEPT"])
            commands.append(["iptables", "-A", "PROXYLITE-FWD", "-i", iface.name, "-o", "eth0", "-j", "ACCEPT"])
    else:
        for rule in config.firewall_rules:
            command = ["iptables", "-A", "PROXYLITE-FWD"]
            if rule.direction == "external-to-downstream":
                command.extend(["-i", "eth0"])
            else:
                command.extend(["-o", "eth0"])
            command.extend(["-s", str(rule.source), "-d", str(rule.destination)])
            if rule.protocol != "any":
                command.extend(["-p", rule.protocol])
            if len(rule.destination_ports) == 1:
                command.extend(["--dport", str(rule.destination_ports[0])])
            elif rule.destination_ports:
                command.extend(["-m", "multiport", "--dports", ",".join(str(port) for port in rule.destination_ports)])
            command.extend(["-j", "ACCEPT" if rule.action == "allow" else "DROP"])
            commands.append(command)
    if config.route_internal:
        for source in config.isolated:
            for destination in config.isolated:
                if source.name != destination.name:
                    commands.append(["iptables", "-A", "PROXYLITE-FWD", "-i", source.name, "-o", destination.name, "-j", "ACCEPT"])
    commands.append(["iptables", "-A", "PROXYLITE-FWD", "-j", "DROP"])
    for mapping in config.netmaps:
        commands.append(["iptables", "-t", "nat", "-A", "PROXYLITE-DNAT", "-i", "eth0", "-d", str(mapping.masquerade), "-j", "NETMAP", "--to", str(mapping.isolated)])
        commands.append(["iptables", "-t", "nat", "-A", "PROXYLITE-SNAT", "-o", "eth0", "-s", str(mapping.isolated), "-j", "NETMAP", "--to", str(mapping.masquerade)])
    for mapping in config.pinholes:
        commands.append(["ip", "address", "replace", f"{mapping.access_ip}/32", "dev", "eth0"])
        commands.append(["iptables", "-t", "nat", "-A", "PROXYLITE-DNAT", "-i", "eth0", "-d", str(mapping.access_ip), "-j", "DNAT", "--to-destination", str(mapping.isolated_ip)])
        commands.append(["iptables", "-t", "nat", "-A", "PROXYLITE-SNAT", "-o", "eth0", "-s", str(mapping.isolated_ip), "-j", "SNAT", "--to-source", str(mapping.access_ip)])
    if config.egress_masquerade.enabled:
        for source in config.egress_masquerade.sources:
            for destination in config.egress_masquerade.preserved_destinations:
                commands.append(["iptables", "-t", "nat", "-A", "PROXYLITE-SNAT", "-o", "eth0", "-s", str(source), "-d", str(destination), "-j", "RETURN"])
            commands.append(["iptables", "-t", "nat", "-A", "PROXYLITE-SNAT", "-o", "eth0", "-s", str(source), "-j", "MASQUERADE"])
    return commands


def dnsmasq_config(config: ApplianceConfig) -> str:
    # No "log-facility=-": logging to stderr keeps the daemon attached to the
    # caller's pipe, and the boot step then waits forever for it to close.
    # dnsmasq logs to the journal instead.
    lines = ["port=0", "bind-dynamic", "dhcp-authoritative", "log-dhcp"]
    interface_by_name = {item.name: item for item in config.interfaces}
    for pool in config.dhcp_pools:
        iface = interface_by_name[pool.interface]
        tag = f"pool-{pool.interface}"
        lines.extend([
            f"interface={pool.interface}",
            f"dhcp-range=set:{tag},{pool.start},{pool.end},{pool.netmask},12h",
            f"dhcp-option=tag:{tag},option:router,{iface.address.ip}",
        ])
        dns = pool.dns_servers or config.dns_servers
        if dns:
            lines.append(f"dhcp-option=tag:{tag},option:dns-server,{','.join(str(item) for item in dns)}")
        if config.domain:
            lines.append(f"domain={config.domain},{iface.address.network}")
    return "\n".join(lines) + "\n"


def _run(command: list[str], *, allow_failure: bool = False) -> None:
    print("+", " ".join(command), flush=True)
    result = subprocess.run(command, text=True, capture_output=True, check=False)
    if result.stdout.strip():
        print(result.stdout.strip(), flush=True)
    if result.returncode and not allow_failure:
        raise ApplianceConfigError(f"command failed ({result.returncode}): {' '.join(command)}\n{result.stderr.strip()}")


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _wait_for_interface(iface: Interface, timeout: int = 30) -> None:
    deadline = time.monotonic() + timeout
    expected = str(iface.address.ip) if iface.address else None
    while time.monotonic() < deadline:
        result = subprocess.run(
            ["ip", "-4", "-o", "address", "show", "dev", iface.name, "scope", "global"],
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip() and (expected is None or expected in result.stdout):
            return
        time.sleep(0.5)
    mode = "a DHCP lease" if iface.dhcp else str(iface.address)
    raise ApplianceConfigError(f"{iface.name} did not acquire {mode} within {timeout} seconds")


def apply_config(config: ApplianceConfig) -> None:
    print(f"ProxyLite: applying configuration for {config.hostname}", flush=True)
    Path("/etc/hostname").write_text(config.hostname + "\n", encoding="ascii")
    _run(["hostnamectl", "set-hostname", config.hostname])
    Path("/run/systemd/network").mkdir(parents=True, exist_ok=True)
    for old in Path("/run/systemd/network").glob("*-eth*.network"):
        old.unlink()
    for name, content in networkd_files(config).items():
        _write(Path("/run/systemd/network") / name, content)
    _run(["networkctl", "reload"])
    for iface in config.interfaces:
        _run(["ip", "link", "set", iface.name, "up"])
        _run(["networkctl", "reconfigure", iface.name])
    for iface in config.interfaces:
        _wait_for_interface(iface)

    Path("/proc/sys/net/ipv4/ip_forward").write_text("1\n", encoding="ascii")
    for command in iptables_commands(config):
        if "-N" in command:
            _run(command, allow_failure=True)
        elif "-I" in command:
            check = command.copy()
            insert_index = check.index("-I")
            check[insert_index] = "-C"
            if len(check) > insert_index + 2 and check[insert_index + 2].isdigit():
                del check[insert_index + 2]
            if subprocess.run(check, capture_output=True, check=False).returncode:
                _run(command)
        else:
            _run(command)

    pid_file = Path("/run/proxylite-dnsmasq.pid")
    if pid_file.exists():
        try:
            os.kill(int(pid_file.read_text(encoding="ascii").strip()), 15)
        except (OSError, ValueError):
            pass
        pid_file.unlink(missing_ok=True)
    if config.dhcp_pools:
        dnsmasq_path = Path("/run/proxylite-dnsmasq.conf")
        _write(dnsmasq_path, dnsmasq_config(config))
        _run(["dnsmasq", f"--conf-file={dnsmasq_path}", f"--pid-file={pid_file}"])

    print(f"ProxyLite: network appliance is ready in {config.operating_mode} mode", flush=True)
    print(f"ProxyLite: external={config.external.name} downstream={','.join(item.name for item in config.isolated)}", flush=True)
    for iface in config.interfaces:
        operstate_path = Path(f"/sys/class/net/{iface.name}/operstate")
        carrier_path = Path(f"/sys/class/net/{iface.name}/carrier")
        operstate = operstate_path.read_text(encoding="ascii").strip() if operstate_path.exists() else "unknown"
        carrier = carrier_path.read_text(encoding="ascii").strip() == "1" if carrier_path.exists() else False
        address = "dhcp" if iface.dhcp else str(iface.address)
        print(f"ProxyLite: link {iface.name} address={address} state={operstate} carrier={'yes' if carrier else 'no'}", flush=True)
    _print_connectivity_checks(config)


def _tcp_probe(host: str, port: int, timeout: float = 3.0) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, "connected"
    except OSError as exc:
        return False, str(exc)


def _print_connectivity_checks(config: ApplianceConfig) -> None:
    if config.external_gateway:
        gateway_ok, gateway_detail = _tcp_probe(str(config.external_gateway), 53, 2.0)
        print(f"ProxyLite: check gateway-dns {config.external_gateway}:53 {'PASS' if gateway_ok else 'WARN'} ({gateway_detail})", flush=True)
    internet_ok, internet_detail = _tcp_probe("1.1.1.1", 443)
    print(f"ProxyLite: check internet-tcp 1.1.1.1:443 {'PASS' if internet_ok else 'FAIL'} ({internet_detail})", flush=True)
    try:
        resolved = sorted({item[4][0] for item in socket.getaddrinfo("deb.debian.org", 443, socket.AF_INET, socket.SOCK_STREAM)})
        print(f"ProxyLite: check dns deb.debian.org PASS ({','.join(resolved[:3])})", flush=True)
    except OSError as exc:
        print(f"ProxyLite: check dns deb.debian.org FAIL ({exc})", flush=True)


def config_summary(config: ApplianceConfig) -> str:
    lines = [f"hostname={config.hostname}", f"mode={config.operating_mode}", f"firewall={config.forward_policy}", f"external={config.external.name}:{'dhcp' if config.external.dhcp else config.external.address}"]
    lines.extend(f"isolated={item.name}:{item.address}" for item in config.isolated)
    lines.extend(f"route={item.destination} via {item.gateway} dev {item.interface} metric {item.metric}" for item in config.static_routes)
    lines.extend(f"{item.action}={item.direction}:{item.protocol}:{item.source}->{item.destination}" for item in config.firewall_rules)
    lines.extend(f"netmap={item.masquerade}->{item.isolated}" for item in config.netmaps)
    lines.extend(f"pinhole={item.access_ip}->{item.isolated_ip}" for item in config.pinholes)
    if config.egress_masquerade.enabled:
        lines.append(f"egress-masquerade={','.join(str(item) for item in config.egress_masquerade.sources)}")
    return "\n".join(lines)


def _wait_for_config(path: Path, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.5)
    if not path.exists():
        raise ApplianceConfigError(f"configuration device did not appear within {timeout} seconds: {path}")


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply a ProxyLite settings-v2 virtual floppy")
    parser.add_argument("config", nargs="?", default="/dev/fd0")
    parser.add_argument("--check", action="store_true", help="validate and print a summary without changing the host")
    parser.add_argument("--wait-seconds", type=int, default=30, help="wait for the configuration device (default: 30)")
    parser.add_argument(
        "--optional",
        action="store_true",
        help="no floppy, an empty floppy or an unreadable drive is not an error (live console mode)",
    )
    args = parser.parse_args(argv)
    try:
        try:
            _wait_for_config(Path(args.config), max(0, args.wait_seconds))
            data = _read_config_bytes(Path(args.config))
        except (ApplianceConfigError, OSError) as exc:
            if not args.optional:
                raise
            print(f"ProxyLite: no floppy configuration ({exc}); use the live console on screen", flush=True)
            return 0
        if data.startswith(SAVED_SETTINGS_MAGIC):
            print("ProxyLite: the floppy holds settings saved by the live console, which restores them", flush=True)
            return 0
        config = parse_config_bytes(data)
        if args.check:
            print(config_summary(config))
        else:
            apply_config(config)
            try:
                FLOPPY_MARKER.parent.mkdir(parents=True, exist_ok=True)
                FLOPPY_MARKER.write_text(config_summary(config) + "\n", encoding="utf-8")
            except OSError:
                pass
        return 0
    except (ApplianceConfigError, OSError) as exc:
        print(f"ProxyLite configuration failed: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
