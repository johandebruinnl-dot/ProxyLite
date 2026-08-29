"""Validation and systemd-networkd rendering for tinyPinger."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass


class NetworkConfigError(ValueError):
    """Raised when a requested network configuration is unsafe or invalid."""


@dataclass(frozen=True)
class StaticConfig:
    address: ipaddress.IPv4Address
    prefix: int
    gateway: ipaddress.IPv4Address
    dns_servers: tuple[ipaddress.IPv4Address, ...]

    @property
    def interface(self) -> ipaddress.IPv4Interface:
        return ipaddress.ip_interface(f"{self.address}/{self.prefix}")


def _ipv4(value: str, label: str) -> ipaddress.IPv4Address:
    try:
        result = ipaddress.ip_address(value.strip())
    except ValueError as exc:
        raise NetworkConfigError(f"{label} must be a valid IPv4 address.") from exc
    if not isinstance(result, ipaddress.IPv4Address):
        raise NetworkConfigError(f"{label} must be an IPv4 address.")
    return result


def parse_dns(value: str) -> tuple[ipaddress.IPv4Address, ...]:
    parts = [part for part in re.split(r"[\s,;]+", value.strip()) if part]
    if len(parts) > 3:
        raise NetworkConfigError("Enter at most three DNS server addresses.")
    return tuple(_ipv4(part, "DNS server") for part in parts)


def validate_static(address: str, prefix: str | int, gateway: str, dns: str = "") -> StaticConfig:
    ip = _ipv4(address, "IP address")
    router = _ipv4(gateway, "Gateway")
    try:
        prefix_value = int(prefix)
    except (TypeError, ValueError) as exc:
        raise NetworkConfigError("Prefix must be a number between 1 and 30.") from exc
    if not 1 <= prefix_value <= 30:
        raise NetworkConfigError("Prefix must be between 1 and 30.")

    interface = ipaddress.ip_interface(f"{ip}/{prefix_value}")
    if ip in {interface.network.network_address, interface.network.broadcast_address}:
        raise NetworkConfigError("IP address cannot be the subnet or broadcast address.")
    if router not in interface.network:
        raise NetworkConfigError("Gateway must be inside the configured subnet.")
    if router in {interface.network.network_address, interface.network.broadcast_address, ip}:
        raise NetworkConfigError("Gateway must be a different usable address in the subnet.")
    return StaticConfig(ip, prefix_value, router, parse_dns(dns))


def validate_target(value: str, label: str = "Target") -> str:
    return str(_ipv4(value, label))


def render_dhcp() -> str:
    return """[Match]
Name=eth0

[Network]
DHCP=ipv4
IPv6AcceptRA=no
LinkLocalAddressing=no

[DHCPv4]
UseDNS=true
UseHostname=false
RouteMetric=100
"""


def render_static(config: StaticConfig) -> str:
    dns = "".join(f"DNS={server}\n" for server in config.dns_servers)
    return f"""[Match]
Name=eth0

[Network]
Address={config.address}/{config.prefix}
Gateway={config.gateway}
{dns}IPv6AcceptRA=no
LinkLocalAddressing=no
"""
