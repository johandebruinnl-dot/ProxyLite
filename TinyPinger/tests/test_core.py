from __future__ import annotations

import importlib.util
import ipaddress
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CORE_PATH = ROOT / "config/includes.chroot/usr/local/lib/tinypinger/core.py"
APP_PATH = ROOT / "config/includes.chroot/usr/local/lib/tinypinger/app.py"
HELPER_PATH = ROOT / "config/includes.chroot/usr/local/sbin/tinypinger-network"
LLDP_HELPER_PATH = ROOT / "config/includes.chroot/usr/local/sbin/tinypinger-lldp"
WORKSTATION_DEPLOY_PATH = ROOT / "deploy-workstation.ps1"

spec = importlib.util.spec_from_file_location("tinypinger_core", CORE_PATH)
assert spec and spec.loader
core = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = core
spec.loader.exec_module(core)


class ValidationTests(unittest.TestCase):
    def test_static_config_accepts_proxylite_example(self) -> None:
        result = core.validate_static("172.20.10.40", "24", "172.20.10.1", "1.1.1.1, 9.9.9.9")
        self.assertEqual(result.address, ipaddress.ip_address("172.20.10.40"))
        self.assertEqual(result.prefix, 24)
        self.assertEqual(len(result.dns_servers), 2)

    def test_static_config_rejects_gateway_outside_subnet(self) -> None:
        with self.assertRaisesRegex(core.NetworkConfigError, "inside"):
            core.validate_static("172.20.10.40", 24, "192.168.1.1")

    def test_static_config_rejects_network_and_broadcast(self) -> None:
        for address in ("172.20.10.0", "172.20.10.255"):
            with self.subTest(address=address), self.assertRaises(core.NetworkConfigError):
                core.validate_static(address, 24, "172.20.10.1")

    def test_target_is_ipv4_only(self) -> None:
        self.assertEqual(core.validate_target(" 8.8.8.8 "), "8.8.8.8")
        for invalid in ("example.com", "::1", "8.8.8.8; reboot"):
            with self.subTest(invalid=invalid), self.assertRaises(core.NetworkConfigError):
                core.validate_target(invalid)

    def test_target_error_uses_the_callers_label(self) -> None:
        with self.assertRaisesRegex(core.NetworkConfigError, "Traceroute target"):
            core.validate_target("example.com", "Traceroute target")


class RenderingTests(unittest.TestCase):
    def test_dhcp_is_ipv4_and_eth0_only(self) -> None:
        rendered = core.render_dhcp()
        self.assertIn("Name=eth0", rendered)
        self.assertIn("DHCP=ipv4", rendered)
        self.assertIn("IPv6AcceptRA=no", rendered)

    def test_static_rendering_has_validated_values(self) -> None:
        config = core.validate_static("10.50.0.20", 24, "10.50.0.1", "10.50.0.53")
        rendered = core.render_static(config)
        self.assertIn("Address=10.50.0.20/24", rendered)
        self.assertIn("Gateway=10.50.0.1", rendered)
        self.assertIn("DNS=10.50.0.53", rendered)


class ApplianceSourceTests(unittest.TestCase):
    def test_gui_spawns_ping_without_a_shell(self) -> None:
        source = APP_PATH.read_text(encoding="utf-8")
        self.assertIn('["/usr/bin/ping", "-n", "-W", "1", self.target]', source)
        self.assertNotIn("shell=True", source)

    def test_gui_spawns_bounded_traceroute_without_a_shell(self) -> None:
        source = APP_PATH.read_text(encoding="utf-8")
        self.assertIn('["/usr/bin/traceroute", "-n", "-m", "20", "-q", "1", "-w", "2", self.target]', source)
        self.assertNotIn("shell=True", source)

    def test_lldp_helper_has_a_fixed_read_only_command(self) -> None:
        source = LLDP_HELPER_PATH.read_text(encoding="utf-8")
        self.assertIn('[ "$#" -ne 1 ] || [ "$1" != "status" ]', source)
        self.assertIn("/usr/sbin/lldpcli show chassis details", source)
        self.assertIn("/usr/sbin/lldpcli show interfaces ports eth0 details", source)
        self.assertIn("/usr/sbin/lldpcli show statistics ports eth0", source)
        self.assertIn("/usr/sbin/lldpcli show neighbors ports eth0 details", source)
        self.assertNotIn("eval", source)

    def test_helper_is_fixed_to_eth0_network_file(self) -> None:
        source = HELPER_PATH.read_text(encoding="utf-8")
        self.assertIn('Path("/etc/systemd/network/20-tinypinger.network")', source)
        self.assertIn('["/usr/bin/networkctl", "reconfigure", "eth0"]', source)
        self.assertNotIn("shell=True", source)

    def test_live_build_has_graphical_autologin_components(self) -> None:
        packages = (ROOT / "config/package-lists/tinypinger.list.chroot").read_text(encoding="utf-8")
        for package in (
            "lightdm", "openbox", "python3-gi", "gir1.2-gtk-3.0",
            "iputils-ping", "traceroute", "lldpd",
        ):
            self.assertIn(package, packages)

    def test_lldp_is_enabled_and_restricted_to_eth0(self) -> None:
        hook = (ROOT / "config/hooks/live/010-tinypinger.hook.chroot").read_text(encoding="utf-8")
        config = (ROOT / "config/includes.chroot/etc/lldpd.d/tinypinger.conf").read_text(encoding="utf-8")
        sudoers = (ROOT / "config/includes.chroot/etc/sudoers.d/tinypinger-lldp").read_text(encoding="utf-8")
        self.assertIn("systemctl enable lldpd.service", hook)
        self.assertIn("configure system interface pattern eth0", config)
        self.assertIn("/usr/local/sbin/tinypinger-lldp status", sudoers)

    def test_workstation_deployment_explicitly_disables_floppy(self) -> None:
        source = WORKSTATION_DEPLOY_PATH.read_text(encoding="utf-8")
        self.assertIn('floppy0.present = "FALSE"', source)
        self.assertIn('floppy0.autodetect = "FALSE"', source)

    def test_live_build_has_virtual_display_support(self) -> None:
        packages = (ROOT / "config/package-lists/tinypinger.list.chroot").read_text(encoding="utf-8")
        for package in (
            "xserver-xorg-video-fbdev",
            "xserver-xorg-video-vesa",
            "xserver-xorg-video-vmware",
            "xserver-xorg-video-qxl",
        ):
            self.assertIn(package, packages)

    def test_session_does_not_abort_when_virtual_x_lacks_dpms(self) -> None:
        session = (ROOT / "config/includes.chroot/usr/local/bin/tinypinger-session").read_text(encoding="utf-8")
        self.assertIn("xset -dpms || true", session)
        self.assertNotIn("set -eu", session)


if __name__ == "__main__":
    unittest.main()
