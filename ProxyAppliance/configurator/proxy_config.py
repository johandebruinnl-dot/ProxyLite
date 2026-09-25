"""Validate friendly profiles and translate them to the appliance's native XML."""

from __future__ import annotations

import copy
import ipaddress
import re
import xml.etree.ElementTree as ET
from typing import Any


FLOPPY_SIZE = 1_474_560
PROFILE_VERSION = 1
DHCP_OPTIONS = "-O subnet -O router -O lease -O search -O dns"

DEFAULT_PROFILE: dict[str, Any] = {
    "profileVersion": PROFILE_VERSION,
    "operatingMode": "proxy",
    "hostname": "proxy-appliance",
    "domain": "",
    "dnsServers": [],
    "external": {
        "mode": "dhcp",
        "ip": "",
        "prefix": 24,
        "gateway": "",
    },
    "routeInternal": False,
    "staticRoutes": [],
    "firewall": {
        "forwardPolicy": "open",
        "rules": [],
        "egressMasquerade": {
            "enabled": False,
            "sourceCidrs": [],
            "preserveDestinationCidrs": [],
        },
    },
    "isolatedNetworks": [
        {
            "id": "lab-net-1",
            "name": "Isolated network 1",
            "gatewayIp": "172.20.10.1",
            "prefix": 24,
            "masqueradeCidr": "172.31.10.0/24",
            "dhcp": {
                "enabled": False,
                "start": "172.20.10.100",
                "end": "172.20.10.199",
                "dnsServers": [],
            },
        }
    ],
    "pinholes": [],
}


class ConfigError(ValueError):
    """Raised when a profile or image cannot be used safely."""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


def _required_text(value: Any, label: str, errors: list[str]) -> str:
    text = str(value or "").strip()
    if not text:
        errors.append(f"{label} is required.")
    return text


def _ipv4(value: Any, label: str, errors: list[str]) -> ipaddress.IPv4Address | None:
    try:
        address = ipaddress.ip_address(str(value).strip())
        if address.version != 4:
            raise ValueError
        return address
    except ValueError:
        errors.append(f"{label} must be a valid IPv4 address.")
        return None


def _prefix(value: Any, label: str, errors: list[str]) -> int | None:
    try:
        prefix = int(value)
        if not 1 <= prefix <= 30:
            raise ValueError
        return prefix
    except (TypeError, ValueError):
        errors.append(f"{label} must be between 1 and 30.")
        return None


def _network(value: Any, label: str, errors: list[str]) -> ipaddress.IPv4Network | None:
    try:
        network = ipaddress.ip_network(str(value).strip(), strict=True)
        if network.version != 4 or network.prefixlen not in range(1, 31):
            raise ValueError
        return network
    except ValueError:
        errors.append(f"{label} must be an IPv4 network in canonical CIDR form, for example 172.31.10.0/24.")
        return None


def _cidr(value: Any, label: str, errors: list[str]) -> ipaddress.IPv4Network | None:
    try:
        network = ipaddress.ip_network(str(value).strip(), strict=True)
        if network.version != 4:
            raise ValueError
        return network
    except ValueError:
        errors.append(f"{label} must be an IPv4 network in canonical CIDR form, for example 192.168.2.3/32.")
        return None


def _ports(value: Any, label: str, errors: list[str]) -> list[int]:
    if not isinstance(value, list):
        errors.append(f"{label} must be a list of TCP or UDP destination ports.")
        return []
    ports: list[int] = []
    for raw in value:
        try:
            port = int(raw)
            if not 1 <= port <= 65535:
                raise ValueError
        except (TypeError, ValueError):
            errors.append(f"{label} contains an invalid port; use values from 1 through 65535.")
            continue
        if port not in ports:
            ports.append(port)
    if len(ports) > 32:
        errors.append(f"{label} supports at most 32 ports per rule.")
    return ports


def _hostname(value: Any, errors: list[str]) -> str:
    hostname = _required_text(value, "Hostname", errors)
    if hostname and (len(hostname) > 60 or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,58}[A-Za-z0-9])?", hostname)):
        errors.append("Hostname must contain 1-60 letters, numbers, or hyphens and cannot begin or end with a hyphen.")
    return hostname


def _domain(value: Any, errors: list[str]) -> str:
    domain = str(value or "").strip().rstrip(".")
    if domain and (len(domain) > 253 or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", domain)):
        errors.append("Domain must be a valid DNS suffix.")
    return domain


def normalize_profile(profile: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(profile, dict):
        raise ConfigError(["The profile must be a JSON object."])
    merged = copy.deepcopy(DEFAULT_PROFILE)
    for key in ("profileVersion", "operatingMode", "hostname", "domain", "dnsServers", "routeInternal", "staticRoutes", "isolatedNetworks", "pinholes"):
        if key in profile:
            merged[key] = copy.deepcopy(profile[key])
    if isinstance(profile.get("external"), dict):
        merged["external"].update(copy.deepcopy(profile["external"]))
    if isinstance(profile.get("firewall"), dict):
        firewall = copy.deepcopy(profile["firewall"])
        egress = firewall.pop("egressMasquerade", None)
        merged["firewall"].update(firewall)
        if isinstance(egress, dict):
            merged["firewall"]["egressMasquerade"].update(egress)
    return merged


def validate_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Return a normalized profile plus warnings, or raise ConfigError."""
    profile = normalize_profile(profile)
    errors: list[str] = []
    warnings: list[str] = []

    if profile.get("profileVersion") != PROFILE_VERSION:
        errors.append(f"profileVersion must be {PROFILE_VERSION}.")

    operating_mode = str(profile.get("operatingMode") or "").strip().lower()
    if operating_mode not in {"proxy", "router"}:
        errors.append("Operating mode must be proxy or router.")
    profile["operatingMode"] = operating_mode

    profile["hostname"] = _hostname(profile.get("hostname"), errors)
    profile["domain"] = _domain(profile.get("domain"), errors)

    dns_servers: list[str] = []
    if not isinstance(profile.get("dnsServers"), list):
        errors.append("DNS servers must be a list.")
    else:
        for index, value in enumerate(profile["dnsServers"], 1):
            address = _ipv4(value, f"DNS server {index}", errors)
            if address:
                dns_servers.append(str(address))
    profile["dnsServers"] = dns_servers

    external = profile.get("external")
    if not isinstance(external, dict):
        errors.append("External network settings are required.")
        external = {}
        profile["external"] = external
    mode = str(external.get("mode", "")).strip().lower()
    if mode not in {"dhcp", "static"}:
        errors.append("External addressing mode must be dhcp or static.")
    external["mode"] = mode
    external_network: ipaddress.IPv4Network | None = None
    if mode == "static":
        ip = _ipv4(external.get("ip"), "External IP", errors)
        prefix = _prefix(external.get("prefix"), "External prefix", errors)
        gateway_text = str(external.get("gateway") or "").strip()
        gateway = _ipv4(gateway_text, "External gateway", errors) if gateway_text else None
        if ip and prefix:
            external_network = ipaddress.ip_network(f"{ip}/{prefix}", strict=False)
            if ip in {external_network.network_address, external_network.broadcast_address}:
                errors.append("External IP must be a usable host address.")
        if gateway and external_network and gateway not in external_network:
            warnings.append("External gateway is outside the external subnet; confirm that the hypervisor network can reach it.")
        external["ip"] = str(ip) if ip else str(external.get("ip") or "")
        external["prefix"] = prefix if prefix else external.get("prefix")
        external["gateway"] = str(gateway) if gateway else gateway_text
    else:
        external.update({"ip": "", "gateway": ""})

    networks = profile.get("isolatedNetworks")
    if not isinstance(networks, list) or not networks:
        errors.append("Add at least one isolated network.")
        networks = []
    if len(networks) > 9:
        errors.append("The appliance supports at most 9 isolated networks.")

    ids: set[str] = set()
    attached: list[tuple[str, ipaddress.IPv4Network]] = []
    inside_by_id: dict[str, ipaddress.IPv4Network] = {}
    masquerades: list[tuple[str, ipaddress.IPv4Network]] = []
    normalized_networks: list[dict[str, Any]] = []
    for index, raw in enumerate(networks, 1):
        label = f"Isolated network {index}"
        if not isinstance(raw, dict):
            errors.append(f"{label} must be an object.")
            continue
        item = copy.deepcopy(raw)
        network_id = _required_text(item.get("id"), f"{label} ID", errors)
        if network_id in ids:
            errors.append(f"{label} ID '{network_id}' is duplicated.")
        ids.add(network_id)
        item["id"] = network_id
        item["name"] = _required_text(item.get("name"), f"{label} name", errors)
        gateway = _ipv4(item.get("gatewayIp"), f"{label} gateway IP", errors)
        prefix = _prefix(item.get("prefix"), f"{label} prefix", errors)
        inside: ipaddress.IPv4Network | None = None
        if gateway and prefix:
            inside = ipaddress.ip_network(f"{gateway}/{prefix}", strict=False)
            if gateway in {inside.network_address, inside.broadcast_address}:
                errors.append(f"{label} gateway must be a usable host address.")
            attached.append((label, inside))
            inside_by_id[network_id] = inside
        masquerade = None
        if operating_mode == "proxy":
            masquerade = _network(item.get("masqueradeCidr"), f"{label} masquerade network", errors)
            if masquerade:
                masquerades.append((label, masquerade))
                if inside and masquerade.prefixlen != inside.prefixlen:
                    errors.append(f"{label} masquerade prefix must match its isolated prefix for one-to-one NETMAP translation.")
        item["gatewayIp"] = str(gateway) if gateway else str(item.get("gatewayIp") or "")
        item["prefix"] = prefix if prefix else item.get("prefix")
        item["masqueradeCidr"] = str(masquerade) if masquerade else str(item.get("masqueradeCidr") or "")

        dhcp = item.get("dhcp", {})
        if not isinstance(dhcp, dict):
            errors.append(f"{label} DHCP settings must be an object.")
            dhcp = {}
        dhcp["enabled"] = bool(dhcp.get("enabled"))
        dhcp_dns: list[str] = []
        for dns_index, value in enumerate(dhcp.get("dnsServers", []) if isinstance(dhcp.get("dnsServers", []), list) else [], 1):
            address = _ipv4(value, f"{label} DHCP DNS server {dns_index}", errors)
            if address:
                dhcp_dns.append(str(address))
        dhcp["dnsServers"] = dhcp_dns
        if dhcp["enabled"]:
            start = _ipv4(dhcp.get("start"), f"{label} DHCP start", errors)
            end = _ipv4(dhcp.get("end"), f"{label} DHCP end", errors)
            if start and inside and start not in inside:
                errors.append(f"{label} DHCP start is outside the isolated subnet.")
            if end and inside and end not in inside:
                errors.append(f"{label} DHCP end is outside the isolated subnet.")
            if start and inside and start in {inside.network_address, inside.broadcast_address}:
                errors.append(f"{label} DHCP start must be a usable host address.")
            if end and inside and end in {inside.network_address, inside.broadcast_address}:
                errors.append(f"{label} DHCP end must be a usable host address.")
            if start and end and int(start) > int(end):
                errors.append(f"{label} DHCP start must not be greater than DHCP end.")
            if gateway and start and end and int(start) <= int(gateway) <= int(end):
                errors.append(f"{label} DHCP range includes the appliance gateway IP.")
            dhcp["start"] = str(start) if start else str(dhcp.get("start") or "")
            dhcp["end"] = str(end) if end else str(dhcp.get("end") or "")
        item["dhcp"] = dhcp
        normalized_networks.append(item)
    profile["isolatedNetworks"] = normalized_networks

    for index, (left_label, left) in enumerate(attached):
        for right_label, right in attached[index + 1 :]:
            if left.overlaps(right):
                errors.append(f"{left_label} overlaps {right_label}; each isolated vNIC needs a different subnet.")
    for index, (left_label, left) in enumerate(masquerades):
        for right_label, right in masquerades[index + 1 :]:
            if left.overlaps(right):
                errors.append(f"{left_label} masquerade network overlaps {right_label} masquerade network.")
        for attached_label, inside in attached:
            if left.overlaps(inside):
                errors.append(f"{left_label} masquerade network overlaps {attached_label}'s isolated subnet.")
        if external_network and left.overlaps(external_network):
            errors.append(f"{left_label} masquerade network overlaps the external subnet.")

    pinholes = profile.get("pinholes")
    if not isinstance(pinholes, list):
        errors.append("Pinholes must be a list.")
        pinholes = []
    if operating_mode == "router" and pinholes:
        errors.append("Access IP pinholes are only available in proxy mode; router mode forwards the real downstream addresses.")
    network_by_id = {item["id"]: (item, inside_by_id.get(item["id"])) for item in normalized_networks}
    access_ips: set[str] = set()
    normalized_pinholes: list[dict[str, Any]] = []
    for index, raw in enumerate(pinholes, 1):
        label = f"Pinhole {index}"
        if not isinstance(raw, dict):
            errors.append(f"{label} must be an object.")
            continue
        item = copy.deepcopy(raw)
        item["name"] = str(item.get("name") or f"Pinhole {index}").strip()
        network_id = _required_text(item.get("networkId"), f"{label} network", errors)
        item["networkId"] = network_id
        isolated = _ipv4(item.get("isolatedIp"), f"{label} isolated IP", errors)
        access = _ipv4(item.get("accessIp"), f"{label} access IP", errors)
        item["isolatedIp"] = str(isolated) if isolated else str(item.get("isolatedIp") or "")
        item["accessIp"] = str(access) if access else str(item.get("accessIp") or "")
        if network_id not in network_by_id:
            errors.append(f"{label} refers to an unknown isolated network.")
        else:
            _, inside = network_by_id[network_id]
            if isolated and inside and isolated not in inside:
                errors.append(f"{label} isolated IP is outside its selected isolated subnet.")
            network_item, _ = network_by_id[network_id]
            if isolated and inside and isolated == ipaddress.ip_address(network_item["gatewayIp"]):
                errors.append(f"{label} isolated IP cannot be the appliance gateway IP.")
        if access:
            if str(access) in access_ips:
                errors.append(f"{label} access IP is duplicated.")
            access_ips.add(str(access))
            if external_network and access not in external_network:
                warnings.append(f"{label} access IP is outside the external subnet and needs an upstream route to the appliance.")
            if external.get("ip") and str(access) == external.get("ip"):
                errors.append(f"{label} access IP cannot be the appliance external IP.")
            if external.get("gateway") and str(access) == external.get("gateway"):
                errors.append(f"{label} access IP cannot be the external gateway.")
        normalized_pinholes.append(item)
    profile["pinholes"] = normalized_pinholes

    static_routes = profile.get("staticRoutes")
    if not isinstance(static_routes, list):
        errors.append("Static routes must be a list.")
        static_routes = []
    normalized_routes: list[dict[str, Any]] = []
    route_keys: set[tuple[str, str, str]] = set()
    destination_metrics: set[tuple[str, int]] = set()
    routed_networks: list[ipaddress.IPv4Network] = []
    for index, raw in enumerate(static_routes, 1):
        label = f"Static route {index}"
        if not isinstance(raw, dict):
            errors.append(f"{label} must be an object.")
            continue
        item = copy.deepcopy(raw)
        item["name"] = str(item.get("name") or label).strip()
        network_id = _required_text(item.get("networkId"), f"{label} interface", errors)
        destination = _cidr(item.get("destinationCidr"), f"{label} destination", errors)
        gateway = _ipv4(item.get("gatewayIp"), f"{label} gateway", errors)
        try:
            metric = int(item.get("metric", 100))
            if not 1 <= metric <= 32767:
                raise ValueError
        except (TypeError, ValueError):
            errors.append(f"{label} metric must be between 1 and 32767.")
            metric = 100
        selected = inside_by_id.get(network_id)
        if network_id not in network_by_id:
            errors.append(f"{label} refers to an unknown downstream interface.")
        elif selected and gateway:
            appliance_ip = ipaddress.ip_address(network_by_id[network_id][0]["gatewayIp"])
            if gateway not in selected:
                errors.append(f"{label} gateway must be on the selected downstream interface subnet.")
            elif gateway == appliance_ip:
                errors.append(f"{label} gateway cannot be the appliance interface address.")
        if destination:
            if any(destination.overlaps(network) for _, network in attached):
                errors.append(f"{label} destination overlaps a directly attached downstream subnet.")
            if external_network and destination.overlaps(external_network):
                errors.append(f"{label} destination overlaps the external subnet.")
            routed_networks.append(destination)
        if destination and gateway:
            key = (str(destination), str(gateway), network_id)
            if key in route_keys:
                errors.append(f"{label} duplicates another static route.")
            route_keys.add(key)
            metric_key = (str(destination), metric)
            if metric_key in destination_metrics:
                errors.append(f"{label} uses the same destination and metric as another route; use distinct metrics for deterministic primary/backup routing.")
            destination_metrics.add(metric_key)
        item.update({
            "networkId": network_id,
            "destinationCidr": str(destination) if destination else str(item.get("destinationCidr") or ""),
            "gatewayIp": str(gateway) if gateway else str(item.get("gatewayIp") or ""),
            "metric": metric,
        })
        normalized_routes.append(item)
    profile["staticRoutes"] = normalized_routes

    firewall = profile.get("firewall")
    if not isinstance(firewall, dict):
        errors.append("Firewall settings must be an object.")
        firewall = copy.deepcopy(DEFAULT_PROFILE["firewall"])
    forward_policy = str(firewall.get("forwardPolicy") or "open").strip().lower()
    if forward_policy not in {"open", "restricted"}:
        errors.append("Firewall forward policy must be open or restricted.")
    rules = firewall.get("rules", [])
    if not isinstance(rules, list):
        errors.append("Firewall rules must be a list.")
        rules = []
    normalized_rules: list[dict[str, Any]] = []
    for index, raw in enumerate(rules, 1):
        label = f"Firewall rule {index}"
        if not isinstance(raw, dict):
            errors.append(f"{label} must be an object.")
            continue
        item = copy.deepcopy(raw)
        item["name"] = str(item.get("name") or label).strip()
        action = str(item.get("action") or "allow").strip().lower()
        if action not in {"allow", "drop"}:
            errors.append(f"{label} action must be allow or drop.")
        direction = str(item.get("direction") or "").strip().lower()
        if direction not in {"external-to-downstream", "downstream-to-external"}:
            errors.append(f"{label} direction must be external-to-downstream or downstream-to-external.")
        protocol = str(item.get("protocol") or "").strip().lower()
        if protocol not in {"tcp", "udp", "icmp", "any"}:
            errors.append(f"{label} protocol must be tcp, udp, icmp, or any.")
        source = _cidr(item.get("sourceCidr"), f"{label} source", errors)
        destination = _cidr(item.get("destinationCidr"), f"{label} destination", errors)
        ports = _ports(item.get("destinationPorts", []), f"{label} destination ports", errors)
        if protocol not in {"tcp", "udp"} and ports:
            errors.append(f"{label} destination ports are only valid for TCP or UDP.")
        item.update({
            "action": action,
            "direction": direction,
            "protocol": protocol,
            "sourceCidr": str(source) if source else str(item.get("sourceCidr") or ""),
            "destinationCidr": str(destination) if destination else str(item.get("destinationCidr") or ""),
            "destinationPorts": ports,
        })
        normalized_rules.append(item)

    egress = firewall.get("egressMasquerade")
    if not isinstance(egress, dict):
        errors.append("Egress masquerade settings must be an object.")
        egress = {}
    egress_enabled = bool(egress.get("enabled"))
    normalized_sources: list[str] = []
    source_values = egress.get("sourceCidrs", [])
    if not isinstance(source_values, list):
        errors.append("Egress masquerade source CIDRs must be a list.")
        source_values = []
    available_downstream = [network for _, network in attached] + routed_networks
    for index, value in enumerate(source_values, 1):
        source = _cidr(value, f"Egress masquerade source {index}", errors)
        if source:
            if available_downstream and not any(source.subnet_of(network) for network in available_downstream):
                errors.append(f"Egress masquerade source {index} is not contained in an attached or statically routed downstream network.")
            normalized_sources.append(str(source))
    normalized_preserve: list[str] = []
    preserve_values = egress.get("preserveDestinationCidrs", [])
    if not isinstance(preserve_values, list):
        errors.append("Egress masquerade preserved destination CIDRs must be a list.")
        preserve_values = []
    for index, value in enumerate(preserve_values, 1):
        destination = _cidr(value, f"Preserved destination {index}", errors)
        if destination:
            normalized_preserve.append(str(destination))
    if egress_enabled and not normalized_sources:
        errors.append("Enable at least one downstream source CIDR when egress masquerade is enabled.")
    if operating_mode != "router" and (forward_policy != "open" or normalized_rules or egress_enabled):
        errors.append("Scoped firewall rules and egress masquerade are available only in Router mode.")
    if forward_policy == "open" and normalized_rules:
        errors.append("Select the restricted forward policy before adding scoped firewall rules.")
    if forward_policy == "restricted" and not normalized_rules:
        warnings.append("Restricted forwarding has no allow rules; all new forwarded traffic will be blocked.")
    firewall = {
        "forwardPolicy": forward_policy,
        "rules": normalized_rules,
        "egressMasquerade": {
            "enabled": egress_enabled,
            "sourceCidrs": normalized_sources,
            "preserveDestinationCidrs": normalized_preserve,
        },
    }
    profile["firewall"] = firewall
    profile["routeInternal"] = bool(profile.get("routeInternal"))

    if operating_mode == "router":
        if firewall["egressMasquerade"]["enabled"]:
            warnings.append(
                "Router mode preserves real downstream addresses for routed destinations, but Internet-bound traffic from the selected source CIDRs will be masqueraded after preserved destinations are excluded."
            )
        else:
            warnings.append(
                "Router mode performs no address translation. Add routes for the real downstream subnets to the upstream router and enforce access with your production firewall."
            )
        if external["mode"] == "dhcp":
            warnings.append(
                "Router mode works best with a static or reserved eth0 address so upstream routes keep a stable next hop."
            )

    if errors:
        raise ConfigError(errors)
    return {"profile": profile, "warnings": warnings}


def _sub(parent: ET.Element, tag: str, text: Any | None = None) -> ET.Element:
    child = ET.SubElement(parent, tag)
    if text is not None:
        child.text = str(text)
    return child


def _netmask(prefix: int) -> str:
    return str(ipaddress.ip_network(f"0.0.0.0/{prefix}").netmask)


def build_config_xml(profile: dict[str, Any]) -> bytes:
    """Build validated settings-v2 XML for ProxyLite and legacy compatibility."""
    result = validate_profile(profile)
    profile = result["profile"]

    root = ET.Element("settings", {"version": "2"})
    preboot = _sub(root, "preboot_commands")
    _sub(preboot, "command", "touch /var/run/no_ipv6").set("required", "true")

    network = _sub(root, "network")
    loopback = _sub(network, "iface")
    _sub(loopback, "dev", "lo")
    ipconf = _sub(loopback, "ipconf")
    _sub(ipconf, "ip", "127.0.0.1")
    _sub(ipconf, "netmask", "255.255.0.0")

    outside = _sub(network, "iface")
    _sub(outside, "dev", "eth0")
    ipconf = _sub(outside, "ipconf")
    external = profile["external"]
    if external["mode"] == "dhcp":
        _sub(ipconf, "dhcp").set("options", DHCP_OPTIONS)
    else:
        _sub(ipconf, "ip", external["ip"])
        _sub(ipconf, "netmask", _netmask(int(external["prefix"])))

    device_by_id: dict[str, str] = {}
    for index, item in enumerate(profile["isolatedNetworks"], 1):
        device = f"eth{index}"
        device_by_id[item["id"]] = device
        iface = _sub(network, "iface")
        # These metadata fields are ignored by the appliance runtime, but let
        # the configurator round-trip stable interface references and labels.
        _sub(iface, "id", item["id"])
        _sub(iface, "name", item["name"])
        _sub(iface, "dev", device)
        ipconf = _sub(iface, "ipconf")
        _sub(ipconf, "ip", item["gatewayIp"])
        _sub(ipconf, "netmask", _netmask(int(item["prefix"])))

    routes = _sub(network, "routes")
    if external["mode"] == "static" and external.get("gateway"):
        _sub(routes, "route", external["gateway"])
    static_routes = _sub(network, "static_routes")
    for item in profile["staticRoutes"]:
        route = _sub(static_routes, "route")
        _sub(route, "name", item["name"])
        _sub(route, "destination", item["destinationCidr"])
        _sub(route, "gateway", item["gatewayIp"])
        _sub(route, "dev", device_by_id[item["networkId"]])
        _sub(route, "metric", item["metric"])
    _sub(network, "routesv6")
    resolv = _sub(network, "resolv")
    _sub(resolv, "hostname", profile["hostname"])
    _sub(resolv, "domain", profile["domain"])
    nameservers = _sub(resolv, "nameservers")
    for dns in profile["dnsServers"]:
        _sub(nameservers, "nameserver", dns)
    hosts = _sub(resolv, "hosts")
    host = _sub(hosts, "host")
    _sub(host, "ip", "127.0.0.1")
    _sub(host, "name", "localhost")

    nat = _sub(root, "nat")
    _sub(nat, "mode", profile["operatingMode"])
    _sub(nat, "enable_internal_routing", str(profile["routeInternal"]).lower())
    if profile["operatingMode"] == "proxy":
        for item in profile["pinholes"]:
            mapping = _sub(nat, "map")
            _sub(mapping, "src", item["isolatedIp"])
            _sub(mapping, "src_dev", device_by_id[item["networkId"]])
            _sub(mapping, "dst", item["accessIp"])
            _sub(mapping, "dst_dev", "eth0")
        for item in profile["isolatedNetworks"]:
            inside = ipaddress.ip_network(f"{item['gatewayIp']}/{item['prefix']}", strict=False)
            masquerade = ipaddress.ip_network(item["masqueradeCidr"], strict=True)
            mapping = _sub(nat, "netmap2")
            source = _sub(mapping, "src_net2")
            _sub(source, "src", inside.network_address)
            _sub(source, "netmask", inside.netmask)
            _sub(source, "dev", device_by_id[item["id"]])
            destination = _sub(mapping, "dst_net2")
            _sub(destination, "dst", masquerade.network_address)
            _sub(destination, "netmask", masquerade.netmask)
            _sub(destination, "dev", "eth0")

    firewall = _sub(root, "firewall")
    _sub(firewall, "forward_policy", profile["firewall"]["forwardPolicy"])
    rules = _sub(firewall, "rules")
    for item in profile["firewall"]["rules"]:
        rule = _sub(rules, "rule")
        _sub(rule, "name", item["name"])
        _sub(rule, "action", item["action"])
        _sub(rule, "direction", item["direction"])
        _sub(rule, "protocol", item["protocol"])
        _sub(rule, "source", item["sourceCidr"])
        _sub(rule, "destination", item["destinationCidr"])
        ports = _sub(rule, "destination_ports")
        for port in item["destinationPorts"]:
            _sub(ports, "port", port)
    egress_profile = profile["firewall"]["egressMasquerade"]
    egress = _sub(firewall, "egress_masquerade")
    _sub(egress, "enabled", str(egress_profile["enabled"]).lower())
    sources = _sub(egress, "sources")
    for source in egress_profile["sourceCidrs"]:
        _sub(sources, "source", source)
    preserved = _sub(egress, "preserved_destinations")
    for destination in egress_profile["preserveDestinationCidrs"]:
        _sub(preserved, "destination", destination)

    natv6 = _sub(root, "natv6")
    _sub(natv6, "enable_internal_routing", "false")
    netcat = _sub(root, "netcat")
    _sub(netcat, "httpport", "443")

    dhcp_daemons = _sub(root, "dhcp_daemons")
    for item in profile["isolatedNetworks"]:
        dhcp = item["dhcp"]
        if not dhcp["enabled"]:
            continue
        daemon = _sub(dhcp_daemons, "dhcpd")
        _sub(daemon, "dhcpd_if", device_by_id[item["id"]])
        _sub(daemon, "start", dhcp["start"])
        _sub(daemon, "end", dhcp["end"])
        _sub(daemon, "subnet", _netmask(int(item["prefix"])))
        dns = _sub(daemon, "nameservers")
        for server in dhcp["dnsServers"]:
            _sub(dns, "nameserver", server)
    _sub(root, "dhcpv6_daemons")

    passwd = _sub(root, "passwd")
    root_user = _sub(passwd, "user")
    for tag, value in (
        ("login", "root"), ("password", "x"), ("uid", "0"), ("gid", "0"),
        ("username", "root"), ("homedir", "/"), ("shell", "/bin/sh"), ("shadow", "!"),
    ):
        _sub(root_user, tag, value)
    web_user = _sub(passwd, "user")
    for tag, value in (
        ("login", "www-data"), ("password", "x"), ("uid", "1000"), ("gid", "1000"),
        ("username", "www-data"), ("homedir", "/var/www/"), ("shell", "/bin/false"), ("shadow", "!"),
    ):
        _sub(web_user, tag, value)
    root_group = _sub(passwd, "group")
    for tag, value in (("groupname", "root"), ("password", "x"), ("gid", "0"), ("userlist", "www-data")):
        _sub(root_group, tag, value)
    web_group = _sub(passwd, "group")
    for tag, value in (("groupname", "www-data"), ("password", "x"), ("gid", "1000"), ("userlist", "")):
        _sub(web_group, tag, value)
    _sub(root, "postboot_commands")

    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="utf-8", short_empty_elements=True)
    return b'<!DOCTYPE settings SYSTEM "settings.dtd">\n' + body + b"\n"


def build_config_image(profile: dict[str, Any]) -> bytes:
    xml = build_config_xml(profile)
    if len(xml) > FLOPPY_SIZE:
        raise ConfigError(["Generated configuration is too large for the appliance's 1.44 MB configuration device."])
    return xml + (b"\0" * (FLOPPY_SIZE - len(xml)))


def route_plan(profile: dict[str, Any]) -> list[dict[str, str]]:
    normalized = validate_profile(profile)["profile"]
    next_hop = normalized["external"].get("ip") or "<APPLIANCE_EXTERNAL_IP>"
    routes: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in normalized["isolatedNetworks"]:
        if normalized["operatingMode"] == "router":
            destination = ipaddress.ip_network(f"{item['gatewayIp']}/{item['prefix']}", strict=False)
        else:
            destination = ipaddress.ip_network(item["masqueradeCidr"])
        seen.add(str(destination))
        routes.append({
            "network": item["name"],
            "destination": str(destination),
            "nextHop": next_hop,
            "windows": f"route -p add {destination.network_address} mask {destination.netmask} {next_hop}",
            "linux": f"ip route add {destination} via {next_hop}",
        })
    if normalized["operatingMode"] == "router":
        for item in normalized["staticRoutes"]:
            destination = ipaddress.ip_network(item["destinationCidr"])
            if str(destination) in seen:
                continue
            seen.add(str(destination))
            routes.append({
                "network": item["name"],
                "destination": str(destination),
                "nextHop": next_hop,
                "windows": f"route -p add {destination.network_address} mask {destination.netmask} {next_hop}",
                "linux": f"ip route add {destination} via {next_hop}",
            })
    return routes


def _text(parent: ET.Element, path: str, default: str = "") -> str:
    node = parent.find(path)
    return (node.text or "").strip() if node is not None else default


def _prefix_from_mask(mask: str) -> int:
    return ipaddress.ip_network(f"0.0.0.0/{mask}").prefixlen


def import_config_image(data: bytes) -> dict[str, Any]:
    """Import the supported IPv4 subset from a raw VFD/XML appliance config."""
    if not data:
        raise ConfigError(["The selected configuration is empty."])
    payload = data.split(b"\0", 1)[0].strip()
    if b"<!ENTITY" in payload.upper():
        raise ConfigError(["XML entities are not allowed in imported configurations."])
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise ConfigError([f"The selected file is not a valid appliance configuration: {exc}."]) from exc
    if root.tag != "settings":
        raise ConfigError(["The selected XML does not contain an appliance settings root."])

    profile = copy.deepcopy(DEFAULT_PROFILE)
    declared_mode = _text(root, "nat/mode")
    if declared_mode:
        profile["operatingMode"] = declared_mode.lower()
    else:
        profile["operatingMode"] = "proxy"
    profile["hostname"] = _text(root, "network/resolv/hostname", "proxy-appliance")
    profile["domain"] = _text(root, "network/resolv/domain")
    profile["dnsServers"] = [str(node.text or "").strip() for node in root.findall("network/resolv/nameservers/nameserver")]
    outside = next((node for node in root.findall("network/iface") if _text(node, "dev") == "eth0"), None)
    if outside is not None and outside.find("ipconf/dhcp") is None:
        profile["external"] = {
            "mode": "static",
            "ip": _text(outside, "ipconf/ip"),
            "prefix": _prefix_from_mask(_text(outside, "ipconf/netmask")),
            "gateway": _text(root, "network/routes/route"),
        }
    else:
        profile["external"] = {"mode": "dhcp", "ip": "", "prefix": 24, "gateway": ""}
    profile["routeInternal"] = _text(root, "nat/enable_internal_routing", "false").lower() == "true"

    mappings: dict[str, ipaddress.IPv4Network] = {}
    for node in root.findall("nat/netmap2"):
        device = _text(node, "src_net2/dev")
        destination = ipaddress.ip_network(
            f"{_text(node, 'dst_net2/dst')}/{_text(node, 'dst_net2/netmask')}", strict=False
        )
        mappings[device] = destination

    dhcp_by_device = {_text(node, "dhcpd_if"): node for node in root.findall("dhcp_daemons/dhcpd")}
    isolated: list[dict[str, Any]] = []
    device_to_id: dict[str, str] = {}
    interfaces = sorted(
        (node for node in root.findall("network/iface") if re.fullmatch(r"eth[1-9]", _text(node, "dev"))),
        key=lambda node: int(_text(node, "dev")[3:]),
    )
    for index, node in enumerate(interfaces, 1):
        device = _text(node, "dev")
        network_id = _text(node, "id", f"lab-net-{index}")
        device_to_id[device] = network_id
        gateway = _text(node, "ipconf/ip")
        prefix = _prefix_from_mask(_text(node, "ipconf/netmask"))
        masquerade = mappings.get(device)
        if masquerade is None and profile["operatingMode"] == "proxy":
            inside = ipaddress.ip_network(f"{gateway}/{prefix}", strict=False)
            second = 31 if inside.network_address.packed[1] != 31 else 30
            masquerade = ipaddress.ip_network(f"172.{second}.{inside.network_address.packed[2]}.{inside.network_address.packed[3]}/{prefix}", strict=False)
        dhcp_node = dhcp_by_device.get(device)
        isolated.append({
            "id": network_id,
            "name": _text(node, "name", f"Isolated network {index}"),
            "gatewayIp": gateway,
            "prefix": prefix,
            "masqueradeCidr": str(masquerade) if masquerade is not None else "",
            "dhcp": {
                "enabled": dhcp_node is not None,
                "start": _text(dhcp_node, "start") if dhcp_node is not None else "",
                "end": _text(dhcp_node, "end") if dhcp_node is not None else "",
                "dnsServers": [str(item.text or "").strip() for item in dhcp_node.findall("nameservers/nameserver")] if dhcp_node is not None else [],
            },
        })
    profile["isolatedNetworks"] = isolated

    static_routes: list[dict[str, Any]] = []
    for index, node in enumerate(root.findall("network/static_routes/route"), 1):
        device = _text(node, "dev")
        if device not in device_to_id:
            continue
        static_routes.append({
            "name": _text(node, "name", f"Imported route {index}"),
            "networkId": device_to_id[device],
            "destinationCidr": _text(node, "destination"),
            "gatewayIp": _text(node, "gateway"),
            "metric": _text(node, "metric", "100"),
        })
    profile["staticRoutes"] = static_routes

    firewall_rules: list[dict[str, Any]] = []
    for index, node in enumerate(root.findall("firewall/rules/rule"), 1):
        firewall_rules.append({
            "name": _text(node, "name", f"Imported firewall rule {index}"),
            "action": _text(node, "action", "allow"),
            "direction": _text(node, "direction"),
            "protocol": _text(node, "protocol"),
            "sourceCidr": _text(node, "source"),
            "destinationCidr": _text(node, "destination"),
            "destinationPorts": [str(port.text or "").strip() for port in node.findall("destination_ports/port") if str(port.text or "").strip()],
        })
    profile["firewall"] = {
        "forwardPolicy": _text(root, "firewall/forward_policy", "open"),
        "rules": firewall_rules,
        "egressMasquerade": {
            "enabled": _text(root, "firewall/egress_masquerade/enabled", "false").lower() == "true",
            "sourceCidrs": [str(item.text or "").strip() for item in root.findall("firewall/egress_masquerade/sources/source") if str(item.text or "").strip()],
            "preserveDestinationCidrs": [str(item.text or "").strip() for item in root.findall("firewall/egress_masquerade/preserved_destinations/destination") if str(item.text or "").strip()],
        },
    }

    pinholes: list[dict[str, Any]] = []
    for index, node in enumerate(root.findall("nat/map"), 1):
        device = _text(node, "src_dev")
        if device not in device_to_id:
            continue
        pinholes.append({
            "name": f"Imported pinhole {index}",
            "networkId": device_to_id[device],
            "isolatedIp": _text(node, "src"),
            "accessIp": _text(node, "dst"),
        })
    profile["pinholes"] = pinholes
    return validate_profile(profile)["profile"]
