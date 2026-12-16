from __future__ import annotations

import importlib.util
import ipaddress
import json
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "appliance" / "config" / "includes.chroot" / "usr" / "local" / "lib" / "proxylite"
INCLUDES = ROOT / "appliance" / "config" / "includes.chroot"
sys.path.insert(0, str(LIB))
sys.path.insert(0, str(ROOT))

import appliance  # noqa: E402
import live  # noqa: E402
import pinger  # noqa: E402


class Recorder(live.Runner):
    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def run(self, command, allow_failure=False):
        self.commands.append(command)

        class Result:
            returncode = 1 if "-C" in command else 0
            stdout = stderr = ""

        return Result()


def closed(adapter="eth1", gateway="172.20.10.1", prefix=24, **extra):
    network = live.ClosedNetwork(adapter=adapter, gateway=gateway, prefix=prefix, **extra)
    if network.dhcp and not network.dhcp_start:
        network.dhcp_start, network.dhcp_end = live.suggest_pool(gateway, prefix)
    return network


class SuggestionTests(unittest.TestCase):
    def test_new_adapter_gets_a_usable_closed_network(self):
        network = live.suggest_closed("eth1")
        self.assertEqual(network.gateway, "172.20.10.1")
        self.assertEqual((network.dhcp_start, network.dhcp_end), ("172.20.10.100", "172.20.10.199"))
        live.validate_closed(network)
        self.assertEqual(live.suggest_closed("eth3").gateway, "172.20.30.1")

    def test_small_subnet_pool_avoids_gateway(self):
        start, end = live.suggest_pool("10.1.1.1", 29)
        self.assertNotIn("10.1.1.1", (start, end))
        network = closed(gateway="10.1.1.1", prefix=29, dhcp_start=start, dhcp_end=end)
        live.validate_closed(network)


class ValidationTests(unittest.TestCase):
    def test_overlapping_closed_networks_are_refused(self):
        settings = live.LiveSettings(closed=[closed("eth1", "172.20.10.1"), closed("eth2", "172.20.10.254", dhcp=False)])
        with self.assertRaisesRegex(live.LiveConfigError, "overlaps eth1"):
            live.validate(settings)

    def test_overlap_with_uplink_network_is_refused(self):
        settings = live.LiveSettings(closed=[closed("eth1", "192.168.1.1")])
        with self.assertRaisesRegex(live.LiveConfigError, "eth0 network"):
            live.validate(settings, uplink_network=ipaddress.IPv4Network("192.168.1.0/24"))

    def test_static_uplink_is_checked(self):
        settings = live.LiveSettings(uplink=live.UplinkSettings("static", "192.168.1.20", "192.168.1.1"))
        with self.assertRaisesRegex(live.LiveConfigError, "prefix"):
            live.validate(settings)
        settings.uplink = live.UplinkSettings("static", "192.168.1.20/24", "10.0.0.1")
        with self.assertRaisesRegex(live.LiveConfigError, "gateway"):
            live.validate(settings)

    def test_pool_containing_gateway_is_refused(self):
        network = closed(dhcp_start="172.20.10.1", dhcp_end="172.20.10.50")
        with self.assertRaisesRegex(live.LiveConfigError, "contains the gateway"):
            live.validate_closed(network)

    def test_absent_adapter_is_a_warning_not_an_error(self):
        settings = live.LiveSettings(closed=[closed("eth1"), closed("eth2", "172.20.20.1")])
        warnings = live.validate(settings, present=["eth0", "eth1"])
        self.assertEqual(len(warnings), 1)
        self.assertIn("eth2", warnings[0])


class FirewallTests(unittest.TestCase):
    def commands(self, settings, present=None):
        return [" ".join(item) for item in appliance.iptables_commands(live.build_appliance_config(settings, present))]

    def test_internet_only_blocks_private_ranges_then_allows_and_masquerades(self):
        settings = live.LiveSettings(closed=[closed()])
        rules = self.commands(settings)
        drops = [i for i, item in enumerate(rules) if "-s 172.20.10.0/24 -d 192.168.0.0/16 -j DROP" in item]
        allow = [i for i, item in enumerate(rules) if "-s 172.20.10.0/24 -d 0.0.0.0/0 -j ACCEPT" in item]
        self.assertTrue(drops and allow and drops[0] < allow[0])
        self.assertIn("iptables -t nat -A PROXYLITE-SNAT -o eth0 -s 172.20.10.0/24 -j MASQUERADE", rules)
        self.assertFalse(any("-i eth0 -o eth1 -j ACCEPT" in item for item in rules), "nothing may come in from eth0")
        forward = [item for item in rules if item.startswith("iptables -A PROXYLITE-FWD")]
        self.assertEqual(forward[-1], "iptables -A PROXYLITE-FWD -j DROP")

    def test_none_has_no_outbound_and_no_masquerade(self):
        settings = live.LiveSettings(closed=[closed(outbound="none")])
        rules = self.commands(settings)
        self.assertFalse(any("172.20.10.0/24" in item for item in rules))
        self.assertIn("iptables -A PROXYLITE-FWD -j DROP", rules)

    def test_internet_and_lan_skips_private_drops(self):
        settings = live.LiveSettings(closed=[closed(outbound="internet+lan")])
        rules = self.commands(settings)
        self.assertFalse(any("-j DROP" in item and "172.20.10.0/24" in item for item in rules))
        self.assertTrue(any("-s 172.20.10.0/24 -d 0.0.0.0/0 -j ACCEPT" in item for item in rules))

    def test_closed_networks_are_separate_unless_switched_on(self):
        settings = live.LiveSettings(closed=[closed("eth1"), closed("eth2", "172.20.20.1")])
        self.assertFalse(any("-i eth1 -o eth2" in item for item in self.commands(settings)))
        settings.closed_can_talk = True
        self.assertTrue(any("-i eth1 -o eth2 -j ACCEPT" in item for item in self.commands(settings)))

    def test_appliance_accepts_nothing_new_from_eth0(self):
        settings = live.LiveSettings(closed=[closed(outbound="none")])
        commands = [" ".join(item) for item in live.input_commands(settings)]
        self.assertIn("iptables -A PROXYLITE-IN -i eth0 -j DROP", commands)
        self.assertFalse(any("-i eth1" in item and "--dport 53" in item for item in commands), "closed net gets no DNS")
        self.assertTrue(any("-i eth1 -p udp --dport 67 -j ACCEPT" in item for item in commands))

    def test_adapters_beyond_eth9_render(self):
        settings = live.LiveSettings(closed=[closed("eth12", "172.20.120.1")])
        files = live.networkd_files(settings)
        self.assertIn("22-eth12.network", files)
        self.assertIn("Address=172.20.120.1/24", files["22-eth12.network"])


class ReachAndRelayTests(unittest.TestCase):
    def lab(self):
        servers = closed("eth1", "172.20.10.1", label="Servers")
        clients = closed("eth2", "172.20.20.1", label="Clients", dhcp=False, relay="172.20.10.10")
        devices = closed("eth3", "172.20.30.1", label="Devices")
        return live.LiveSettings(closed=[servers, clients, devices])

    def forward(self, settings, present=None):
        return [" ".join(item) for item in live.forward_commands(settings, present)]

    def test_relay_lines_and_no_own_pool(self):
        conf = live.dnsmasq_config(self.lab())
        self.assertIn("dhcp-relay=172.20.20.1,172.20.10.10", conf)
        self.assertNotIn("pool-eth2,172.20.20", conf)
        self.assertIn("dhcp-range=set:pool-eth1,172.20.10.100,172.20.10.199", conf)
        self.assertEqual(self.lab().closed[1].dhcp_mode(), "relay")

    def test_relay_firewall_lets_requests_replies_and_renewals_through(self):
        settings = self.lab()
        inbound = [" ".join(item) for item in live.input_commands(settings)]
        reply = "iptables -A PROXYLITE-IN -i eth1 -s 172.20.10.10/32 -p udp --dport 67 -j ACCEPT"
        self.assertIn(reply, inbound)
        self.assertLess(inbound.index(reply), inbound.index("iptables -A PROXYLITE-IN -i eth1 -j DROP"))
        self.assertIn("iptables -A PROXYLITE-IN -i eth2 -p udp --dport 67 -j ACCEPT", inbound)
        rules = self.forward(settings)
        renew = "iptables -A PROXYLITE-FWD -i eth2 -o eth1 -d 172.20.10.10/32 -p udp --dport 67 -j ACCEPT"
        self.assertIn(renew, rules)
        self.assertLess(rules.index(renew), rules.index("iptables -A PROXYLITE-FWD -j DROP"))
        self.assertFalse(any("-i eth2 -o eth1 -j ACCEPT" in item for item in rules), "relay alone opens no routing")

    def test_relay_server_must_be_in_another_closed_network(self):
        settings = self.lab()
        settings.closed[1].relay = "192.168.1.5"
        with self.assertRaisesRegex(live.LiveConfigError, "inside another closed network"):
            live.validate(settings)
        settings.closed[1].relay = "172.20.20.50"
        with self.assertRaisesRegex(live.LiveConfigError, "on this network itself"):
            live.validate(settings)
        settings.closed[1].relay = "172.20.10.10 172.20.10.11 172.20.10.12"
        with self.assertRaisesRegex(live.LiveConfigError, "at most two"):
            live.validate(settings)

    def test_relay_to_two_servers(self):
        settings = self.lab()
        settings.closed[1].relay = "172.20.10.10, 172.20.30.20"
        conf = live.dnsmasq_config(settings)
        self.assertIn("dhcp-relay=172.20.20.1,172.20.10.10", conf)
        self.assertIn("dhcp-relay=172.20.20.1,172.20.30.20", conf)

    def test_reach_opens_only_the_named_direction(self):
        settings = self.lab()
        settings.closed[1].reach = "eth1"
        rules = self.forward(settings)
        allow = "iptables -A PROXYLITE-FWD -i eth2 -o eth1 -j ACCEPT"
        self.assertIn(allow, rules)
        self.assertLess(rules.index(allow), rules.index("iptables -A PROXYLITE-FWD -j DROP"))
        self.assertFalse(any("-i eth1 -o eth2 -j ACCEPT" in item for item in rules), "replies only, via conntrack")
        self.assertFalse(any("-o eth3 -j ACCEPT" in item for item in rules))

    def test_reach_all_and_absent_targets(self):
        settings = self.lab()
        settings.closed[2].reach = "all"
        rules = self.forward(settings, present=["eth0", "eth1", "eth3"])
        self.assertIn("iptables -A PROXYLITE-FWD -i eth3 -o eth1 -j ACCEPT", rules)
        self.assertFalse(any("-o eth2" in item for item in rules), "absent eth2 is skipped")

    def test_reach_validation(self):
        settings = self.lab()
        for bad, message in (("eth0", "closed adapters"), ("eth3", "itself"), ("servers", "closed adapters")):
            settings.closed[2].reach = bad
            with self.assertRaisesRegex(live.LiveConfigError, message):
                live.validate(settings)
        settings.closed[2].reach = "eth7"
        self.assertTrue(any("eth7 is not a closed network" in item for item in live.validate(settings)))

    def test_old_settings_files_still_load(self):
        old = '{"hostname": "x", "closed": [{"adapter": "eth1", "gateway": "172.20.10.1"}]}'
        network = live.LiveSettings.from_json(old).closed[0]
        self.assertEqual((network.relay, network.reach, network.dhcp_mode()), ("", "", "server"))


class PortForwardTests(unittest.TestCase):
    def lab(self, **forward):
        settings = live.LiveSettings(closed=[closed("eth1", "172.20.10.1"), closed("eth2", "172.20.20.1")])
        settings.forwards = [live.PortForward(name="RDP server", target="172.20.10.10", **forward)]
        return settings

    def rules(self, settings, present=None):
        return [" ".join(item) for item in live.forward_commands(settings, present)]

    def test_rdp_pinhole_dnat_and_forward(self):
        rules = self.rules(self.lab())
        dnat = "iptables -t nat -A PROXYLITE-DNAT -i eth0 -p tcp --dport 3389 -j DNAT --to-destination 172.20.10.10:3389"
        allow = ("iptables -A PROXYLITE-FWD -i eth0 -o eth1 -d 172.20.10.10/32 -p tcp --dport 3389 "
                 "-m conntrack --ctstate DNAT -j ACCEPT")
        self.assertIn(dnat, rules)
        self.assertIn(allow, rules)
        self.assertLess(rules.index(allow), rules.index("iptables -A PROXYLITE-FWD -j DROP"))
        self.assertFalse(any("-p udp --dport 3389" in item for item in rules))

    def test_both_protocols_other_port_and_sources(self):
        settings = self.lab(protocol="tcp+udp", port=13389, allowed_from="192.168.1.20 10.0.0.0/8")
        rules = self.rules(settings)
        self.assertEqual(sum("DNAT --to-destination 172.20.10.10:3389" in item for item in rules), 4)
        self.assertIn("iptables -t nat -A PROXYLITE-DNAT -i eth0 -s 192.168.1.20/32 -p udp --dport 13389 "
                      "-j DNAT --to-destination 172.20.10.10:3389", rules)
        self.assertTrue(any("-s 10.0.0.0/8 -d 172.20.10.10/32 -p tcp --dport 3389" in item for item in rules))

    def test_no_forwards_means_nothing_comes_in(self):
        settings = self.lab()
        settings.forwards[0].enabled = False
        self.assertFalse(any("-j DNAT" in item or "-i eth0 -o" in item for item in self.rules(settings)))
        settings.forwards = []
        self.assertFalse(any("-j DNAT" in item for item in self.rules(settings)))

    def test_forward_waits_for_its_network(self):
        rules = self.rules(self.lab(), present=["eth0", "eth2"])
        self.assertFalse(any("172.20.10.10" in item for item in rules))
        warnings = live.validate(self.lab(), present=["eth0", "eth2"])
        self.assertTrue(any("waits for eth1" in item for item in warnings))

    def test_forward_validation(self):
        cases = (
            ({"target": "192.168.1.50"}, "inside a closed network"),
            ({"target": "172.20.10.1"}, "the appliance itself"),
            ({"port": 0}, "between 1 and 65535"),
            ({"target_port": "rdp"}, "must be a number"),
            ({"allowed_from": "office"}, "not an address"),
            ({"protocol": "icmp"}, "TCP, UDP or both"),
        )
        for change, message in cases:
            settings = self.lab()
            for key, value in change.items():
                setattr(settings.forwards[0], key, value)
            with self.assertRaisesRegex(live.LiveConfigError, message, msg=str(change)):
                live.validate(settings)

    def test_two_forwards_cannot_share_an_eth0_port(self):
        settings = self.lab()
        settings.forwards.append(live.PortForward(name="second", target="172.20.20.30"))
        with self.assertRaisesRegex(live.LiveConfigError, "port 3389 is used by both"):
            live.validate(settings)
        settings.forwards[1].port = 3390
        live.validate(settings)

    def test_forwards_round_trip_and_old_files(self):
        settings = self.lab(protocol="tcp+udp")
        self.assertEqual(live.LiveSettings.from_json(settings.to_json()), settings)
        self.assertEqual(live.LiveSettings.from_json('{"closed": []}').forwards, [])


class RouteTests(unittest.TestCase):
    UPLINK = ipaddress.IPv4Network("192.168.1.0/24")

    def lab(self, *routes, gateway=""):
        settings = live.LiveSettings(closed=[closed("eth1", "172.20.10.1"), closed("eth2", "172.20.20.1")])
        settings.routes = list(routes)
        settings.default_gateway = gateway
        return settings

    def test_route_behind_a_lab_router_goes_on_that_adapter(self):
        settings = self.lab(live.RouteSetting("Lab core", "10.50.0.0/16", "172.20.10.254", 50))
        files = live.networkd_files(settings)
        self.assertIn("[Route]\nDestination=10.50.0.0/16\nGateway=172.20.10.254\nMetric=50", files["11-eth1.network"])
        self.assertNotIn("10.50.0.0/16", files["10-eth0.network"])
        self.assertEqual(live.validate(settings, uplink_network=self.UPLINK), [])

    def test_routed_lab_subnet_gets_the_networks_internet_policy(self):
        settings = self.lab(live.RouteSetting("", "10.50.0.0/16", "172.20.10.254"))
        rules = [" ".join(item) for item in live.forward_commands(settings)]
        self.assertIn("iptables -t nat -A PROXYLITE-SNAT -o eth0 -s 10.50.0.0/16 -j MASQUERADE", rules)
        self.assertIn("iptables -A PROXYLITE-FWD -o eth0 -s 10.50.0.0/16 -d 192.168.0.0/16 -j DROP", rules)
        self.assertIn("iptables -A PROXYLITE-FWD -o eth0 -s 10.50.0.0/16 -d 0.0.0.0/0 -j ACCEPT", rules)

    def test_forward_and_relay_can_target_a_routed_lab_subnet(self):
        settings = self.lab(live.RouteSetting("", "10.50.0.0/16", "172.20.10.254"))
        settings.forwards = [live.PortForward(name="RDP", target="10.50.1.10")]
        settings.closed[1].dhcp, settings.closed[1].relay = False, "10.50.1.5"
        live.validate(settings, uplink_network=self.UPLINK)
        rules = [" ".join(item) for item in live.forward_commands(settings)]
        self.assertTrue(any("-o eth1 -d 10.50.1.10/32 -p tcp --dport 3389" in item for item in rules))
        self.assertIn("dhcp-relay=172.20.20.1,10.50.1.5", live.dnsmasq_config(settings))

    def test_route_on_the_eth0_side(self):
        settings = self.lab(live.RouteSetting("Office", "10.20.0.0/16", "192.168.1.254", 20))
        self.assertEqual(live.validate(settings, uplink_network=self.UPLINK), [])
        eth0 = live.uplink_networkd(settings)
        self.assertIn("[Route]\nDestination=10.20.0.0/16\nGateway=192.168.1.254\nMetric=20", eth0)
        with self.assertRaisesRegex(live.LiveConfigError, "must be in eth0's network"):
            live.validate(self.lab(live.RouteSetting("", "10.20.0.0/16", "192.168.9.254")), uplink_network=self.UPLINK)
        warnings = live.validate(settings)  # eth0 has no address yet
        self.assertTrue(any("once eth0 has an address" in item for item in warnings))

    def test_route_validation(self):
        cases = (
            (live.RouteSetting("", "0.0.0.0/0", "192.168.1.254"), "Default gateway"),
            (live.RouteSetting("", "10.50.0.0/16", "10.50.0.1"), "cannot be inside"),
            (live.RouteSetting("", "172.20.10.128/25", "192.168.1.254"), "overlaps closed network eth1"),
            (live.RouteSetting("", "192.168.1.0/25", "172.20.10.254"), "overlaps the eth0 network"),
            (live.RouteSetting("", "10.50.0.0/16", "172.20.10.1"), "the appliance itself"),
            (live.RouteSetting("", "lab", "172.20.10.254"), "not a subnet"),
            (live.RouteSetting("", "10.50.0.0/16", "router"), "not an IPv4 address"),
            (live.RouteSetting("", "10.50.0.0/16", "172.20.10.254", 0), "between 1 and 32767"),
        )
        for route, message in cases:
            with self.assertRaisesRegex(live.LiveConfigError, message, msg=route.destination):
                live.validate(self.lab(route), uplink_network=self.UPLINK)

    def test_primary_and_backup_route_need_different_metrics(self):
        first = live.RouteSetting("A", "10.50.0.0/16", "172.20.10.254", 10)
        second = live.RouteSetting("B", "10.50.0.0/16", "172.20.20.254", 10)
        with self.assertRaisesRegex(live.LiveConfigError, "give one another metric"):
            live.validate(self.lab(first, second), uplink_network=self.UPLINK)
        second.metric = 20
        live.validate(self.lab(first, second), uplink_network=self.UPLINK)

    def test_disabled_and_absent_routes_are_skipped(self):
        off = live.RouteSetting("", "10.50.0.0/16", "172.20.10.254", enabled=False)
        self.assertNotIn("10.50.0.0", live.networkd_files(self.lab(off))["11-eth1.network"])
        on = live.RouteSetting("", "10.60.0.0/16", "172.20.20.254")
        files = live.networkd_files(self.lab(on), present=["eth0", "eth1"])
        self.assertFalse(any("10.60.0.0" in text for text in files.values()))

    def test_default_gateway_override(self):
        dhcp = live.uplink_networkd(self.lab(gateway="192.168.1.250"))
        self.assertIn("UseGateway=false", dhcp)
        self.assertIn("[Route]\nGateway=192.168.1.250", dhcp)
        static = self.lab(gateway="192.168.1.250")
        static.uplink = live.UplinkSettings("static", "192.168.1.20/24", "192.168.1.1")
        text = live.uplink_networkd(static)
        self.assertNotIn("Gateway=192.168.1.1", text)
        self.assertIn("Gateway=192.168.1.250", text)
        self.assertNotIn("UseGateway", live.uplink_networkd(self.lab()))
        for bad, message in (("172.20.10.254", "not in a closed network"), ("10.9.9.9", "not in eth0's network")):
            with self.assertRaisesRegex(live.LiveConfigError, message):
                live.validate(self.lab(gateway=bad), uplink_network=self.UPLINK)

    def test_routes_round_trip(self):
        settings = self.lab(live.RouteSetting("Lab core", "10.50.0.0/16", "172.20.10.254", 50), gateway="192.168.1.250")
        self.assertEqual(live.LiveSettings.from_json(settings.to_json()), settings)


class RenderTests(unittest.TestCase):
    def test_dnsmasq_serves_dhcp_and_dns_for_closed_networks(self):
        settings = live.LiveSettings(closed=[closed(), closed("eth2", "172.20.20.1", outbound="none")])
        conf = live.dnsmasq_config(settings)
        self.assertIn("interface=eth1", conf)
        self.assertIn("dhcp-range=set:pool-eth1,172.20.10.100,172.20.10.199,255.255.255.0,12h", conf)
        self.assertIn("dhcp-option=tag:pool-eth1,option:dns-server,172.20.10.1", conf)
        self.assertIn("dhcp-option=tag:pool-eth2,option:dns-server\n", conf)
        self.assertIn("resolv-file=/run/systemd/resolve/resolv.conf", conf)
        self.assertNotIn("port=0", conf)
        self.assertIsNone(live.dnsmasq_config(live.LiveSettings()))

    def test_uplink_dhcp_and_static(self):
        self.assertIn("DHCP=ipv4", live.uplink_networkd(live.LiveSettings()))
        self.assertIn("ClientIdentifier=mac", live.uplink_networkd(live.LiveSettings()))
        static = live.LiveSettings(uplink=live.UplinkSettings("static", "192.168.1.20/24", "192.168.1.1", "1.1.1.1 8.8.8.8"))
        text = live.uplink_networkd(static)
        for line in ("Address=192.168.1.20/24", "Gateway=192.168.1.1", "DNS=1.1.1.1", "DNS=8.8.8.8"):
            self.assertIn(line, text)

    def test_settings_round_trip(self):
        settings = live.LiveSettings(hostname="lab1", closed=[closed(label="Servers")], closed_can_talk=True)
        again = live.LiveSettings.from_json(settings.to_json())
        self.assertEqual(again, settings)


class ApplyTests(unittest.TestCase):
    def test_apply_writes_files_and_runs_commands(self):
        settings = live.LiveSettings(closed=[closed("eth1"), closed("eth2", "172.20.20.1")])
        runner = Recorder()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stale = root / "run" / "systemd" / "network" / "13-eth3.network"
            stale.parent.mkdir(parents=True)
            stale.write_text("old", encoding="utf-8")
            warnings = live.apply(settings, ["eth0", "eth1", "eth3"], runner=runner, root=root)
            netdir = root / "run" / "systemd" / "network"
            self.assertEqual(sorted(item.name for item in netdir.iterdir()), ["10-eth0.network", "11-eth1.network"])
            self.assertTrue((root / "run" / "proxylite-dnsmasq.conf").exists())
            saved = json.loads((root / "run" / "proxylite" / "live-settings.json").read_text(encoding="utf-8"))
            self.assertEqual(len(saved["closed"]), 2)
        joined = [" ".join(item) for item in runner.commands]
        self.assertIn("ip -4 address flush dev eth3", joined)
        self.assertIn("networkctl reconfigure eth1", joined)
        self.assertIn("iptables -P FORWARD DROP", joined)
        self.assertTrue(any(item.startswith("dnsmasq --conf-file=") for item in joined))
        self.assertTrue(any("-s 172.20.10.0/24" in item for item in joined))
        self.assertFalse(any("172.20.20.0/24" in item for item in joined), "absent eth2 is skipped")
        self.assertEqual(len(warnings), 1)

    def test_reapply_only_touches_changed_adapters(self):
        settings = live.LiveSettings(closed=[closed("eth1")])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            live.apply(settings, ["eth0", "eth1"], runner=Recorder(), root=root)
            again = Recorder()
            live.apply(settings, ["eth0", "eth1"], runner=again, root=root)
            self.assertFalse(any(item[0] == "networkctl" for item in again.commands), "nothing changed")
            settings.closed[0].gateway = "172.20.11.1"
            settings.closed[0].dhcp_start, settings.closed[0].dhcp_end = live.suggest_pool("172.20.11.1", 24)
            edit = Recorder()
            live.apply(settings, ["eth0", "eth1"], runner=edit, root=root)
        joined = [" ".join(item) for item in edit.commands]
        self.assertIn("networkctl reconfigure eth1", joined)
        self.assertIn("ip -4 address flush dev eth1", joined)
        self.assertNotIn("networkctl reconfigure eth0", joined, "an eth1 edit must not restart eth0's DHCP")
        self.assertTrue(any(item.startswith("dnsmasq ") for item in joined), "pool changed: DHCP restarts")

    def test_outbound_change_keeps_dhcp_running(self):
        settings = live.LiveSettings(closed=[closed("eth1")])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            live.apply(settings, ["eth0", "eth1"], runner=Recorder(), root=root)
            settings.closed[0].outbound = "internet+lan"
            edit = Recorder()
            live.apply(settings, ["eth0", "eth1"], runner=edit, root=root)
        joined = [" ".join(item) for item in edit.commands]
        self.assertFalse(any(item.startswith("dnsmasq ") for item in joined), "DHCP/DNS untouched")
        self.assertFalse(any(item.startswith("networkctl") for item in joined))
        self.assertTrue(any("-s 172.20.10.0/24 -d 0.0.0.0/0 -j ACCEPT" in item for item in joined))

    def test_resolver_link_replaces_an_empty_resolv_conf(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "etc").mkdir()
            (root / "etc" / "resolv.conf").write_text("", encoding="ascii")
            live.ensure_resolver(root)
            path = root / "etc" / "resolv.conf"
            if not path.is_symlink():
                self.skipTest("this system cannot create symlinks")
            import os
            self.assertEqual(os.readlink(path), live.STUB_RESOLV)

    def test_apply_refuses_invalid_settings_before_touching_anything(self):
        runner = Recorder()
        settings = live.LiveSettings(closed=[closed(gateway="172.20.10.0")])
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(live.LiveConfigError):
                live.apply(settings, ["eth0", "eth1"], runner=runner, root=Path(temp))
            self.assertFalse((Path(temp) / "run").exists())
        self.assertEqual(runner.commands, [])


class ObservationTests(unittest.TestCase):
    def test_ip_json_parsing(self):
        text = json.dumps([
            {"ifname": "eth0", "addr_info": [{"family": "inet", "local": "192.168.1.50", "prefixlen": 24}]},
            {"ifname": "eth1", "addr_info": []},
        ])
        addresses = live.parse_ip_addresses(text)
        self.assertEqual(addresses, {"eth0": ["192.168.1.50/24"]})
        self.assertEqual(str(live.uplink_network(addresses)), "192.168.1.0/24")

    def test_lldp_single_and_multiple_neighbours(self):
        single = {"lldp": {"interface": {"eth1": {
            "chassis": {"SW-LAB-01": {"id": {"type": "mac", "value": "00:11:22:33:44:55"}}},
            "port": {"id": {"type": "ifname", "value": "Gi1/0/7"}, "descr": "GigabitEthernet1/0/7"},
        }}}}
        self.assertEqual(live.parse_lldp_neighbors(json.dumps(single)), {"eth1": "SW-LAB-01 / GigabitEthernet1/0/7"})
        multiple = {"lldp": {"interface": [
            {"eth1": {"chassis": {"tinyPinger": {"id": {}}}, "port": {"id": {"type": "mac", "value": "aa:bb"}}}},
            {"eth2": {"chassis": {"id": {"type": "mac", "value": "x"}}, "port": {"id": {"value": "port 3"}}}},
        ]}}
        self.assertEqual(live.parse_lldp_neighbors(json.dumps(multiple)), {"eth1": "tinyPinger / aa:bb", "eth2": "port 3"})
        self.assertEqual(live.parse_lldp_neighbors("not json"), {})

    def test_discover_lists_ethernet_adapters_in_order(self):
        with tempfile.TemporaryDirectory() as temp:
            for name in ("lo", "eth10", "eth0", "eth2", "docker0"):
                (Path(temp) / name).mkdir()
            self.assertEqual(live.discover(Path(temp)), ["eth0", "eth2", "eth10"])


class PingerTests(unittest.TestCase):
    def test_stats_parse_replies_losses_and_errors(self):
        stats = pinger.PingStats()
        stats.feed("PING 10.0.0.1 (10.0.0.1) 56(84) bytes of data.")
        stats.feed("64 bytes from 10.0.0.1: icmp_seq=1 ttl=64 time=0.512 ms")
        stats.feed("no answer yet for icmp_seq=2")
        stats.feed("From 10.0.0.254 icmp_seq=3 Destination Host Unreachable")
        stats.feed("64 bytes from 10.0.0.1: icmp_seq=4 ttl=64 time=1.5 ms")
        self.assertEqual((stats.sent, stats.received), (4, 2))
        self.assertAlmostEqual(stats.avg_ms, 1.006)
        self.assertEqual(stats.loss_percent, 50.0)
        self.assertEqual(stats.sparkline(10), "|.!|")
        self.assertEqual(stats.state(), "flaky")

    def test_targets_lists_and_ranges(self):
        self.assertEqual(pinger.expand_targets("10.0.0.1, 10.0.0.9"), ["10.0.0.1", "10.0.0.9"])
        self.assertEqual(pinger.expand_targets("172.20.10.40-42"), ["172.20.10.40", "172.20.10.41", "172.20.10.42"])
        self.assertEqual(len(pinger.expand_targets("10.0.0.250-10.0.1.5")), 12)
        for bad in ("", "10.0.0.300", "10.0.0.9-3", "10.0.0.1-200", "224.0.0.1", "host; rm -rf /"):
            with self.assertRaises(pinger.PingInputError, msg=bad):
                pinger.expand_targets(bad)

    def test_options_become_fixed_arguments(self):
        options = pinger.validate_options("0.5", "1472", "172.20.10.1", "5")
        job = pinger.PingJob("8.8.8.8", options)
        self.assertEqual(job.command(), [pinger.PING, "-n", "-O", "-W", "1", "-i", "0.5", "-s", "1472", "-I", "172.20.10.1", "-t", "5", "8.8.8.8"])
        for args in (("0.1", "56", "", "0"), ("1", "70000", "", "0"), ("1", "56", "eth0", "0"), ("1", "56", "", "300")):
            with self.assertRaises(pinger.PingInputError):
                pinger.validate_options(*args)

    def test_trace_and_sweep_inputs(self):
        self.assertIn("-s", pinger.TraceJob("1.1.1.1", "172.20.10.1").command())
        self.assertEqual(len(pinger.sweep_hosts("172.20.10.0/24")), 254)
        with self.assertRaises(pinger.PingInputError):
            pinger.sweep_hosts("10.0.0.0/16")


class BootTests(unittest.TestCase):
    def test_missing_floppy_is_fine_only_when_optional(self):
        missing = str(ROOT / "no-such-floppy")
        self.assertEqual(appliance.main(["--optional", "--wait-seconds", "0", missing]), 0)
        self.assertEqual(appliance.main(["--wait-seconds", "0", missing]), 1)

    def test_empty_floppy_is_fine_when_optional(self):
        with tempfile.TemporaryDirectory() as temp:
            blank = Path(temp) / "blank.vfd"
            blank.write_bytes(b"\0" * 1024)
            self.assertEqual(appliance.main(["--optional", "--wait-seconds", "0", str(blank)]), 0)

    def test_floppy_dhcp_does_not_log_to_the_callers_pipe(self):
        from configurator.proxy_config import DEFAULT_PROFILE, build_config_xml
        config = appliance.parse_config_bytes(build_config_xml(DEFAULT_PROFILE))
        self.assertNotIn("log-facility=-", appliance.dnsmasq_config(config))

    def test_image_starts_console_and_lldp(self):
        hook = (ROOT / "appliance" / "config" / "hooks" / "live" / "010-proxylite.hook.chroot").read_text(encoding="utf-8")
        self.assertIn("systemctl enable proxylite-console.service", hook)
        self.assertIn("systemctl enable lldpd.service", hook)
        self.assertIn("systemctl mask ifup@.service", hook, "no second DHCP client on eth0")
        packages = (ROOT / "appliance" / "config" / "package-lists" / "proxylite.list.chroot").read_text(encoding="utf-8").split()
        for package in ("lldpd", "iputils-ping", "traceroute", "dnsmasq-base", "python3"):
            self.assertIn(package, packages)
        service = (INCLUDES / "etc" / "systemd" / "system" / "proxylite-console.service").read_text(encoding="utf-8")
        self.assertIn("TTYPath=/dev/tty1", service)
        self.assertIn("console.py", service)
        floppy = (INCLUDES / "etc" / "systemd" / "system" / "proxylite-appliance.service").read_text(encoding="utf-8")
        self.assertIn("--optional", floppy)
        self.assertIn("consoleblank=0", (ROOT / "appliance" / "auto" / "config").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
