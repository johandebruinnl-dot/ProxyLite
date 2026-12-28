from __future__ import annotations

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "appliance" / "config" / "includes.chroot" / "usr" / "local" / "lib" / "proxylite"))
sys.path.insert(0, str(ROOT))

import appliance  # noqa: E402
import live  # noqa: E402
import store  # noqa: E402
from configurator.proxy_config import DEFAULT_PROFILE, build_config_image  # noqa: E402


def lab() -> live.LiveSettings:
    """Everything the console can set, so a field that is not saved shows up here."""
    return live.LiveSettings(
        hostname="lab-gw",
        uplink=live.UplinkSettings("static", "192.168.1.20/24", "192.168.1.1", "1.1.1.1"),
        closed=[
            live.ClosedNetwork("eth1", "Servers", "172.20.10.1", 24, dhcp=False, outbound="none"),
            live.ClosedNetwork("eth2", "Clients", "172.20.20.1", 24, dhcp=False, relay="172.20.10.10", reach="eth1"),
        ],
        forwards=[live.PortForward("RDP", target="172.20.10.10", allowed_from="192.168.1.0/24 10.20.0.0/16")],
        routes=[live.RouteSetting("Core", "10.50.0.0/16", "172.20.10.254", 50)],
        default_gateway="192.168.1.250",
        macs={"eth0": "00:15:5d:00:00:01", "eth1": "00:15:5d:00:00:02", "eth2": "00:15:5d:00:00:03"},
    )


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.floppy = Path(self.temp.name) / "fd0"

    def make(self, data=b"", size=store.FLOPPY_BYTES) -> store.Medium:
        self.floppy.write_bytes(data + b"\0" * (size - len(data)))
        return store.inspect(self.floppy, True)

    def test_full_round_trip_on_a_blank_floppy(self):
        medium = self.make()
        self.assertEqual(medium.kind, store.BLANK)
        store.write(medium, lab().to_json())
        self.assertEqual(self.floppy.stat().st_size, store.FLOPPY_BYTES)
        again = store.newest([store.inspect(self.floppy, True)])
        self.assertEqual(live.LiveSettings.from_json(again.settings), lab())

    def test_newest_save_wins_and_a_torn_save_keeps_the_previous_one(self):
        medium = self.make()
        for name in ("one", "two", "three"):
            medium = store.write(medium, live.LiveSettings(hostname=name).to_json())
        self.assertEqual(live.LiveSettings.from_json(medium.settings).hostname, "three")
        data = bytearray(self.floppy.read_bytes())
        slot = (medium.sequence % store.SLOTS) * store.SLOT_SIZE
        data[slot + 150] ^= 0xFF  # the last save was cut off or damaged
        self.floppy.write_bytes(data)
        self.assertEqual(live.LiveSettings.from_json(store.inspect(self.floppy, True).settings).hostname, "two")

    def test_old_configurator_floppy_needs_a_confirmation(self):
        medium = self.make(build_config_image(DEFAULT_PROFILE))
        self.assertEqual(medium.kind, store.LEGACY)
        before = self.floppy.read_bytes()
        with self.assertRaisesRegex(store.StoreError, "holds something else"):
            store.write(medium, lab().to_json())
        self.assertEqual(self.floppy.read_bytes(), before)
        store.write(medium, lab().to_json(), overwrite=True)
        self.assertEqual(live.LiveSettings.from_json(store.inspect(self.floppy, True).settings), lab())

    def test_a_disk_with_data_is_never_written_even_when_confirmed(self):
        for data in (b"\0" * 1080 + b"\x53\xef", b"\0" * (3 * 1024 * 1024 - 512) + b"EFI PART"):
            disk = Path(self.temp.name) / "sda"
            disk.write_bytes(data + b"\0" * (3 * 1024 * 1024 - len(data)))
            before = disk.read_bytes()
            medium = store.inspect(disk, False)
            self.assertEqual(medium.kind, store.OTHER)
            self.assertIsNone(store.target([medium]))
            with self.assertRaises(store.StoreError):
                store.write(medium, lab().to_json(), overwrite=True)
            self.assertEqual(disk.read_bytes(), before)

    def test_floppy_is_read_sparingly(self):
        """An emulated floppy manages about 40 KB/s."""
        medium = store.write(self.make(), lab().to_json())
        reads = []
        original = store._read
        store._read = lambda handle, count: reads.append(count) or original(handle, count)
        try:
            store.inspect(medium.path, True)
        finally:
            store._read = original
        self.assertLessEqual(sum(reads), 64 * 1024)

    def test_the_largest_possible_setup_fits_in_a_slot(self):
        settings = lab()
        settings.closed = [live.ClosedNetwork(f"eth{n}", "A long network name here", f"172.20.{n}.1", 24, True,
                                              f"172.20.{n}.100", f"172.20.{n}.199") for n in range(1, 21)]
        settings.forwards = [live.PortForward(f"RDP to server number {n}", "tcp+udp", 3389 + n, "172.20.10.10", 3389,
                                              "192.168.100.0/24 192.168.101.0/24") for n in range(live.MAX_FORWARDS)]
        settings.routes = [live.RouteSetting(f"Route number {n}", f"10.{n}.0.0/16", "172.20.10.254", 100)
                           for n in range(live.MAX_ROUTES)]
        self.assertEqual(live.LiveSettings.from_json(store.write(self.make(), settings.to_json()).settings), settings)

    def test_only_small_unpartitioned_writable_disks_are_looked_at(self):
        block, dev = Path(self.temp.name) / "block", Path(self.temp.name) / "dev"
        dev.mkdir()

        def disk(name, size, ro="0", partition=False):
            (block / name / "holders").mkdir(parents=True)
            (block / name / "size").write_text(str(size // 512))
            (block / name / "ro").write_text(ro)
            if partition:
                (block / name / (name + "1")).mkdir()
                (block / name / (name + "1") / "partition").write_text("1")

        disk("sda", 1024 ** 3)
        disk("sdb", 1024 ** 3, partition=True)
        disk("sdc", 40 * 1024 ** 3)
        disk("sdd", 1024 ** 3, ro="1")
        disk("sr0", 300 * 1024 ** 2)
        disk("loop0", 300 * 1024 ** 2)
        self.assertEqual(store._small_disks(block, dev), [dev / "sda"])

    def test_target_prefers_the_existing_save_then_floppy_then_empty_disk(self):
        saved = store.Medium(Path("sda"), False, store.OURS, 1, 5.0, "{}")
        floppy = store.Medium(Path("fd0"), True, store.BLANK)
        disk = store.Medium(Path("sdb"), False, store.BLANK)
        self.assertIs(store.target([floppy, saved, disk]), saved)
        self.assertIs(store.target([disk, floppy]), floppy)
        self.assertIs(store.target([disk]), disk)
        self.assertIsNone(store.target([]))

    def test_boot_step_leaves_a_saved_floppy_to_the_console(self):
        medium = self.make()
        for _ in range(3):  # both slots, so also the start of the floppy
            medium = store.write(medium, lab().to_json())
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(appliance.main(["--optional", "--wait-seconds", "0", str(self.floppy)]), 0)
            self.assertIn("console", output.getvalue())


class AdapterNameTests(unittest.TestCase):
    SAVED = {"eth0": "aa:00", "eth1": "aa:01", "eth2": "aa:02"}

    def test_swapped_adapters_get_their_own_name_back(self):
        present = {"eth0": "aa:00", "eth1": "aa:02", "eth2": "aa:01"}
        self.assertEqual(live.plan_renames(self.SAVED, present), {"eth1": "eth2", "eth2": "eth1"})
        self.assertEqual(live.plan_renames(self.SAVED, {"eth0": "aa:01", "eth1": "AA:00", "eth2": "aa:02"}),
                         {"eth0": "eth1", "eth1": "eth0"})

    def test_a_new_adapter_never_inherits_saved_settings(self):
        present = {"eth0": "aa:00", "eth1": "bb:99", "eth2": "aa:02"}
        self.assertEqual(live.plan_renames(self.SAVED, present), {"eth1": "eth3"})

    def test_nothing_happens_without_saved_macs_or_changes(self):
        present = {"eth0": "aa:00", "eth1": "aa:01", "eth2": "aa:02", "eth3": "bb:03"}
        self.assertEqual(live.plan_renames({}, present), {})
        self.assertEqual(live.plan_renames(self.SAVED, present), {})

    def test_missing_uplink(self):
        present = {"eth1": "aa:01", "eth2": "aa:02", "eth3": "bb:03"}
        self.assertEqual(live.plan_renames(self.SAVED, present, starting=True), {"eth3": "eth0"})
        self.assertEqual(live.plan_renames(self.SAVED, present), {}, "a spare adapter must not become the uplink")
        self.assertEqual(live.plan_renames(self.SAVED, {**present, "eth0": "bb:00"}), {})

    def test_all_adapters_changed_keeps_every_closed_network_off(self):
        present = {"eth0": "bb:00", "eth1": "bb:01", "eth2": "bb:02"}
        renames = live.plan_renames(self.SAVED, present, starting=True)
        names = {renames.get(name, name) for name in present}
        self.assertEqual(names, {"eth0", "eth3", "eth4"})

    def test_record_macs_follows_configured_adapters(self):
        settings = lab()
        settings.remove_closed("eth2")
        settings.macs["eth0"] = "old"
        live.record_macs(settings, {"eth0": "AA:00", "eth1": "zz", "eth3": "bb"})
        self.assertEqual(settings.macs, {"eth0": "aa:00", "eth1": "00:15:5d:00:00:02"})

    def test_networkd_only_configures_the_right_adapter(self):
        self.assertIn("Name=eth1\nMACAddress=00:15:5d:00:00:02\n", live.networkd_files(lab())["11-eth1.network"])


class NoInternetTests(unittest.TestCase):
    """A closed network without Internet that still takes RDP from two subnets."""

    def test_only_the_forward_gets_in_and_nothing_gets_out(self):
        settings = lab()
        live.validate(settings)
        rules = [" ".join(item) for item in live.forward_commands(settings)]
        accepts = [item for item in rules if "PROXYLITE-FWD" in item and item.endswith("ACCEPT")]
        self.assertFalse(any("-o eth0" in item and "172.20.10.0/24" in item for item in accepts))
        self.assertFalse(any("MASQUERADE" in item and "172.20.10.0/24" in item for item in rules))
        into = [item for item in accepts if "-i eth0" in item]
        self.assertEqual(len(into), 2)
        for source in ("192.168.1.0/24", "10.20.0.0/16"):
            self.assertTrue(any(f"-s {source} -d 172.20.10.10/32 -p tcp --dport 3389" in item for item in into))
        # Subnets behind a lab router in the blocked network are blocked too.
        self.assertFalse(any("10.50.0.0/16" in item and "-o eth0" in item for item in accepts))
        self.assertFalse(any("--dport 53" in " ".join(item) and "eth1" in item for item in live.input_commands(settings)))


if __name__ == "__main__":
    unittest.main()
