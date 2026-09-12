from __future__ import annotations

import importlib.util
import sys
import unittest
import xml.etree.ElementTree as ET
from copy import deepcopy
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "appliance" / "config" / "includes.chroot" / "usr" / "local" / "lib" / "proxylite" / "appliance.py"
SPEC = importlib.util.spec_from_file_location("proxylite_appliance", MODULE_PATH)
appliance = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = appliance
SPEC.loader.exec_module(appliance)

sys.path.insert(0, str(ROOT))
from configurator.proxy_config import DEFAULT_PROFILE, build_config_xml  # noqa: E402


class OpenApplianceTests(unittest.TestCase):
    def test_bootloaders_autostart_default_entry(self):
        bootloaders = ROOT / "appliance" / "config" / "bootloaders"
        isolinux = (bootloaders / "isolinux" / "isolinux.cfg").read_text(encoding="utf-8")
        grub = (bootloaders / "grub-pc" / "config.cfg").read_text(encoding="utf-8")
        self.assertIn("default vesamenu.c32", isolinux)
        self.assertRegex(isolinux, r"(?m)^timeout 30$")
        self.assertRegex(grub, r"(?m)^set default=0$")
        self.assertRegex(grub, r"(?m)^set timeout=3$")

    def test_default_config_parses_and_builds_networkd(self):
        config = appliance.parse_config_bytes(build_config_xml(DEFAULT_PROFILE))
        self.assertTrue(config.external.dhcp)
        self.assertEqual(str(config.isolated[0].address), "172.20.10.1/24")
        self.assertEqual(str(config.netmaps[0].masquerade), "172.31.10.0/24")
        files = appliance.networkd_files(config)
        self.assertIn("DHCP=ipv4", files["10-eth0.network"])
        self.assertIn("Address=172.20.10.1/24", files["11-eth1.network"])

    def test_dhcp_dnsmasq_and_firewall_plan(self):
        profile = {**DEFAULT_PROFILE, "isolatedNetworks": [{**DEFAULT_PROFILE["isolatedNetworks"][0], "dhcp": {"enabled": True, "start": "172.20.10.100", "end": "172.20.10.199", "dnsServers": ["1.1.1.1"]}}]}
        config = appliance.parse_config_bytes(build_config_xml(profile))
        dnsmasq = appliance.dnsmasq_config(config)
        self.assertIn("dhcp-range=set:pool-eth1,172.20.10.100,172.20.10.199,255.255.255.0,12h", dnsmasq)
        self.assertIn("option:router,172.20.10.1", dnsmasq)
        commands = [" ".join(item) for item in appliance.iptables_commands(config)]
        self.assertTrue(any("NETMAP --to 172.20.10.0/24" in item for item in commands))
        self.assertIn("iptables -A PROXYLITE-FWD -j DROP", commands)

    def test_router_mode_forwards_real_subnet_without_nat(self):
        profile = deepcopy(DEFAULT_PROFILE)
        profile["operatingMode"] = "router"
        profile["isolatedNetworks"][0]["masqueradeCidr"] = ""
        config = appliance.parse_config_bytes(build_config_xml(profile))
        self.assertEqual(config.operating_mode, "router")
        self.assertEqual(config.netmaps, ())
        self.assertEqual(config.pinholes, ())
        commands = [" ".join(item) for item in appliance.iptables_commands(config)]
        self.assertIn("iptables -A PROXYLITE-FWD -i eth0 -o eth1 -j ACCEPT", commands)
        self.assertIn("iptables -A PROXYLITE-FWD -i eth1 -o eth0 -j ACCEPT", commands)
        self.assertFalse(any("-j NETMAP" in item or "-j DNAT" in item or "-j SNAT" in item for item in commands))
        self.assertIn("mode=router", appliance.config_summary(config))

    def test_static_external_and_pinhole(self):
        profile = {
            **DEFAULT_PROFILE,
            "external": {"mode": "static", "ip": "10.20.0.25", "prefix": 24, "gateway": "10.20.0.1"},
            "dnsServers": ["10.20.0.53"],
            "pinholes": [{"id": "pin-1", "name": "Test", "networkId": "lab-net-1", "accessIp": "10.20.0.80", "isolatedIp": "172.20.10.80"}],
        }
        config = appliance.parse_config_bytes(build_config_xml(profile))
        external = appliance.networkd_files(config)["10-eth0.network"]
        self.assertIn("Address=10.20.0.25/24", external)
        self.assertIn("Gateway=10.20.0.1", external)
        commands = [" ".join(item) for item in appliance.iptables_commands(config)]
        self.assertTrue(any("DNAT --to-destination 172.20.10.80" in item for item in commands))
        self.assertTrue(any("SNAT --to-source 10.20.0.80" in item for item in commands))

    def test_entity_declarations_are_rejected(self):
        with self.assertRaises(appliance.ApplianceConfigError):
            appliance.parse_config_bytes(b'<!DOCTYPE settings [<!ENTITY x "bad">]><settings version="2">&x;</settings>')

    def test_duplicate_netmap_is_rejected(self):
        root = ET.fromstring(build_config_xml(DEFAULT_PROFILE))
        nat = root.find("nat")
        nat.append(deepcopy(nat.find("netmap2")))
        with self.assertRaisesRegex(appliance.ApplianceConfigError, "multiple NETMAP"):
            appliance.parse_config_bytes(ET.tostring(root, encoding="utf-8"))

    def test_router_mode_rejects_a_netmap_entry(self):
        root = ET.fromstring(build_config_xml(DEFAULT_PROFILE))
        root.find("nat/mode").text = "router"
        with self.assertRaisesRegex(appliance.ApplianceConfigError, "must not contain NETMAP"):
            appliance.parse_config_bytes(ET.tostring(root, encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
