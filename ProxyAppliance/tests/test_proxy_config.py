from __future__ import annotations

import copy
import ipaddress
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from configurator.proxy_config import (  # noqa: E402
    ConfigError,
    DEFAULT_PROFILE,
    FLOPPY_SIZE,
    build_config_image,
    build_config_xml,
    import_config_image,
    route_plan,
    validate_profile,
)


class ProxyConfigTests(unittest.TestCase):
    def profile(self):
        return copy.deepcopy(DEFAULT_PROFILE)

    def parse(self, profile):
        return ET.fromstring(build_config_xml(profile))

    def routed_policy_profile(self):
        profile = self.profile()
        profile["operatingMode"] = "router"
        profile["external"] = {"mode": "static", "ip": "192.168.2.10", "prefix": 24, "gateway": "192.168.2.254"}
        profile["isolatedNetworks"] = [
            {"id": "core-01", "name": "CORE-01 transit", "gatewayIp": "10.80.0.2", "prefix": 30, "masqueradeCidr": "", "dhcp": {"enabled": False, "start": "", "end": "", "dnsServers": []}},
            {"id": "core-02", "name": "CORE-02 transit", "gatewayIp": "10.80.0.6", "prefix": 30, "masqueradeCidr": "", "dhcp": {"enabled": False, "start": "", "end": "", "dnsServers": []}},
        ]
        profile["staticRoutes"] = [
            {"name": "Management primary", "networkId": "core-01", "destinationCidr": "10.90.99.0/24", "gatewayIp": "10.80.0.1", "metric": 10},
            {"name": "Management backup", "networkId": "core-02", "destinationCidr": "10.90.99.0/24", "gatewayIp": "10.80.0.5", "metric": 20},
        ]
        profile["firewall"] = {
            "forwardPolicy": "restricted",
            "rules": [
                {"name": "Controller SSH", "direction": "external-to-downstream", "protocol": "tcp", "sourceCidr": "192.168.2.3/32", "destinationCidr": "10.90.99.11/32", "destinationPorts": [22]},
                {"name": "Syslog and NetFlow", "direction": "downstream-to-external", "protocol": "udp", "sourceCidr": "10.90.99.0/24", "destinationCidr": "192.168.2.3/32", "destinationPorts": [514, 2055]},
            ],
            "egressMasquerade": {"enabled": True, "sourceCidrs": ["10.90.99.0/24"], "preserveDestinationCidrs": ["192.168.2.0/24"]},
        }
        return profile

    def test_default_profile_builds_exact_floppy_size(self):
        image = build_config_image(self.profile())
        self.assertEqual(len(image), FLOPPY_SIZE)
        self.assertTrue(image.startswith(b'<!DOCTYPE settings SYSTEM "settings.dtd">'))
        self.assertEqual(image[-1], 0)

    def test_default_profile_has_locked_accounts_and_no_embedded_ssh_key(self):
        root = self.parse(self.profile())
        self.assertEqual(root.findtext("passwd/user[1]/shadow"), "!")
        self.assertEqual(root.findtext("passwd/user[2]/shadow"), "!")
        self.assertIsNone(root.find("ssh_settings"))

    def test_pinhole_and_network_map_target_the_expected_interfaces(self):
        profile = self.profile()
        profile["external"] = {"mode": "static", "ip": "10.0.0.20", "prefix": 24, "gateway": "10.0.0.1"}
        profile["pinholes"] = [{
            "name": "Web server",
            "networkId": "lab-net-1",
            "isolatedIp": "172.20.10.99",
            "accessIp": "10.0.0.99",
        }]
        root = self.parse(profile)
        self.assertEqual(root.findtext("nat/map/src"), "172.20.10.99")
        self.assertEqual(root.findtext("nat/map/src_dev"), "eth1")
        self.assertEqual(root.findtext("nat/map/dst"), "10.0.0.99")
        self.assertEqual(root.findtext("nat/map/dst_dev"), "eth0")
        self.assertEqual(root.findtext("nat/netmap2/src_net2/src"), "172.20.10.0")
        self.assertEqual(root.findtext("nat/netmap2/dst_net2/dst"), "172.31.10.0")

    def test_dhcp_is_emitted_for_the_isolated_interface(self):
        profile = self.profile()
        profile["isolatedNetworks"][0]["dhcp"]["enabled"] = True
        profile["isolatedNetworks"][0]["dhcp"]["dnsServers"] = ["172.20.10.53"]
        root = self.parse(profile)
        self.assertEqual(root.findtext("dhcp_daemons/dhcpd/dhcpd_if"), "eth1")
        self.assertEqual(root.findtext("dhcp_daemons/dhcpd/subnet"), "255.255.255.0")
        self.assertEqual(root.findtext("dhcp_daemons/dhcpd/nameservers/nameserver"), "172.20.10.53")

    def test_overlapping_isolated_networks_are_rejected(self):
        profile = self.profile()
        duplicate = copy.deepcopy(profile["isolatedNetworks"][0])
        duplicate["id"] = "lab-net-2"
        duplicate["name"] = "Second"
        duplicate["gatewayIp"] = "172.20.10.2"
        duplicate["masqueradeCidr"] = "172.31.11.0/24"
        profile["isolatedNetworks"].append(duplicate)
        with self.assertRaises(ConfigError) as caught:
            validate_profile(profile)
        self.assertTrue(any("overlaps" in error for error in caught.exception.errors))

    def test_pinhole_must_be_inside_selected_network(self):
        profile = self.profile()
        profile["pinholes"] = [{
            "name": "Wrong network",
            "networkId": "lab-net-1",
            "isolatedIp": "192.168.50.5",
            "accessIp": "10.0.0.90",
        }]
        with self.assertRaises(ConfigError) as caught:
            validate_profile(profile)
        self.assertTrue(any("outside its selected" in error for error in caught.exception.errors))

    def test_routes_use_platform_correct_syntax(self):
        profile = self.profile()
        profile["external"] = {"mode": "static", "ip": "10.0.0.20", "prefix": 24, "gateway": "10.0.0.1"}
        routes = route_plan(profile)
        self.assertEqual(routes[0]["windows"], "route -p add 172.31.10.0 mask 255.255.255.0 10.0.0.20")
        self.assertEqual(routes[0]["linux"], "ip route add 172.31.10.0/24 via 10.0.0.20")

    def test_router_mode_uses_real_subnet_and_emits_no_nat(self):
        profile = self.profile()
        profile["operatingMode"] = "router"
        profile["external"] = {"mode": "static", "ip": "10.0.0.20", "prefix": 24, "gateway": "10.0.0.1"}
        profile["isolatedNetworks"][0]["masqueradeCidr"] = ""
        result = validate_profile(profile)
        self.assertTrue(any("no address translation" in warning for warning in result["warnings"]))
        root = self.parse(profile)
        self.assertEqual(root.findtext("nat/mode"), "router")
        self.assertIsNone(root.find("nat/netmap2"))
        self.assertIsNone(root.find("nat/map"))
        routes = route_plan(profile)
        self.assertEqual(routes[0]["destination"], "172.20.10.0/24")
        self.assertEqual(routes[0]["windows"], "route -p add 172.20.10.0 mask 255.255.255.0 10.0.0.20")
        self.assertEqual(routes[0]["linux"], "ip route add 172.20.10.0/24 via 10.0.0.20")

    def test_router_mode_rejects_pinholes(self):
        profile = self.profile()
        profile["operatingMode"] = "router"
        profile["pinholes"] = [{
            "name": "Not routed",
            "networkId": "lab-net-1",
            "isolatedIp": "172.20.10.99",
            "accessIp": "10.0.0.99",
        }]
        with self.assertRaises(ConfigError) as caught:
            validate_profile(profile)
        self.assertTrue(any("only available in proxy mode" in error for error in caught.exception.errors))

    def test_router_mode_round_trips_through_vfd_xml(self):
        profile = self.profile()
        profile["operatingMode"] = "router"
        profile["isolatedNetworks"][0]["masqueradeCidr"] = ""
        imported = import_config_image(build_config_image(profile))
        self.assertEqual(imported["operatingMode"], "router")
        self.assertEqual(imported["isolatedNetworks"][0]["gatewayIp"], "172.20.10.1")
        self.assertEqual(imported["pinholes"], [])

    def test_router_mode_emits_static_routes_scoped_rules_and_selective_masquerade(self):
        profile = self.routed_policy_profile()
        root = self.parse(profile)
        routes = root.findall("network/static_routes/route")
        self.assertEqual(len(routes), 2)
        self.assertEqual(routes[0].findtext("destination"), "10.90.99.0/24")
        self.assertEqual(routes[0].findtext("gateway"), "10.80.0.1")
        self.assertEqual(routes[0].findtext("dev"), "eth1")
        self.assertEqual(routes[1].findtext("metric"), "20")
        self.assertEqual(root.findtext("firewall/forward_policy"), "restricted")
        self.assertEqual(root.findtext("firewall/rules/rule/source"), "192.168.2.3/32")
        self.assertEqual(root.findtext("firewall/rules/rule/destination"), "10.90.99.11/32")
        self.assertEqual(root.findtext("firewall/egress_masquerade/sources/source"), "10.90.99.0/24")
        self.assertEqual(root.findtext("firewall/egress_masquerade/preserved_destinations/destination"), "192.168.2.0/24")
        client_routes = route_plan(profile)
        self.assertEqual(sum(item["destination"] == "10.90.99.0/24" for item in client_routes), 1)
        imported = import_config_image(build_config_image(profile))
        self.assertEqual(imported["staticRoutes"], validate_profile(profile)["profile"]["staticRoutes"])
        self.assertEqual(imported["firewall"], validate_profile(profile)["profile"]["firewall"])

    def test_static_route_gateway_must_be_on_selected_transit_network(self):
        profile = self.routed_policy_profile()
        profile["staticRoutes"][0]["gatewayIp"] = "10.80.99.1"
        with self.assertRaises(ConfigError) as caught:
            validate_profile(profile)
        self.assertTrue(any("selected downstream interface subnet" in error for error in caught.exception.errors))

    def test_imports_supplied_appliance_configuration_without_credentials(self):
        source = ROOT / "config.vfd"
        if not source.exists():
            self.skipTest("Source appliance config is not present")
        profile = import_config_image(source.read_bytes())
        self.assertEqual(profile["hostname"], "DR-VL10")
        self.assertEqual(profile["external"]["mode"], "dhcp")
        self.assertEqual(profile["isolatedNetworks"][0]["gatewayIp"], "172.20.10.1")
        self.assertEqual(profile["isolatedNetworks"][0]["masqueradeCidr"], "172.31.10.0/24")
        self.assertEqual(profile["pinholes"][0]["isolatedIp"], "172.20.10.99")
        self.assertEqual(profile["pinholes"][0]["accessIp"], "172.31.10.99")
        regenerated = build_config_xml(profile)
        self.assertNotIn(b"BEGIN RSA PRIVATE KEY", regenerated)

    def test_generated_networks_are_canonical(self):
        profile = validate_profile(self.profile())["profile"]
        network = ipaddress.ip_network(profile["isolatedNetworks"][0]["masqueradeCidr"])
        self.assertEqual(str(network.network_address), "172.31.10.0")


if __name__ == "__main__":
    unittest.main()
