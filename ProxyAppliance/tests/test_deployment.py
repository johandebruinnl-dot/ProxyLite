from __future__ import annotations

import copy
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from configurator.deployment import (  # noqa: E402
    DeploymentError,
    create_bundle,
    deployment_plan,
    esxi_commands,
    find_iso,
    hyperv_script,
    proxmox_script,
    run_deployment,
    workstation_vmx,
)
from configurator.proxy_config import DEFAULT_PROFILE  # noqa: E402


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.iso_path = Path(self.temp_directory.name) / "hvproxy.iso"
        self.iso_path.write_bytes(b"test iso")

    def tearDown(self):
        self.temp_directory.cleanup()

    def profile(self):
        return copy.deepcopy(DEFAULT_PROFILE)

    def settings(self, target):
        base = {
            "target": target,
            "name": "Lab Proxy 01",
            "memoryMb": 1024,
            "externalNetwork": "nat" if target == "workstation" else "Front Network",
            "isolatedNetworks": ["VMnet1" if target == "workstation" else "Isolated Network"],
        }
        if target == "proxmox":
            base.update({"host": "pve.example.com", "username": "root", "port": 22, "vmid": 9001, "isoStorage": "local", "externalNetwork": "vmbr0", "isolatedNetworks": ["vmbr1"]})
        if target == "esxi":
            base.update({"host": "https://esxi.example.com/sdk", "username": "root", "datastore": "datastore1", "externalNetwork": "VM Network", "isolatedNetworks": ["Lab Isolated"]})
        return base

    def test_workstation_vmx_has_ordered_nics_and_boot_media(self):
        vmx = workstation_vmx(self.profile(), self.settings("workstation"))
        self.assertIn('firmware = "bios"', vmx)
        self.assertIn('floppy0.fileName = "config.vfd"', vmx)
        self.assertIn('ide1:0.fileName = "proxylite-appliance.iso"', vmx)
        self.assertIn('ethernet0.connectionType = "nat"', vmx)
        self.assertIn('ethernet1.connectionType = "custom"', vmx)
        self.assertIn('ethernet1.vnet = "VMnet1"', vmx)
        self.assertLess(vmx.index("ethernet0.present"), vmx.index("ethernet1.present"))

    def test_hyperv_script_creates_generation_one_vm(self):
        settings = self.settings("hyperv")
        script = hyperv_script(self.profile(), settings, r"C:\ProxyMedia")
        self.assertIn("-Generation 1", script)
        self.assertIn("Set-VMFloppyDiskDrive", script)
        self.assertIn("Add-VMNetworkAdapter", script)
        self.assertIn("refusing to overwrite", script)

    def test_proxmox_script_uses_seabios_e1000_and_floppy_drive(self):
        script = proxmox_script(self.profile(), self.settings("proxmox"))
        self.assertIn("--bios seabios", script)
        self.assertIn("e1000,bridge=vmbr0", script)
        self.assertIn("e1000,bridge=vmbr1", script)
        self.assertIn("if=floppy", script)
        self.assertIn('qm start "$VMID"', script)

    def test_esxi_commands_use_native_cdrom_and_floppy_devices(self):
        commands = esxi_commands(self.profile(), self.settings("esxi"))
        verbs = [command[0] for command in commands]
        self.assertIn("vm.create", verbs)
        self.assertIn("device.cdrom.insert", verbs)
        self.assertIn("device.floppy.insert", verbs)
        self.assertIn("vm.network.add", verbs)
        self.assertEqual(verbs[-2:], ["vm.power", "vm.info"])

    def test_plan_requires_one_hypervisor_network_per_isolated_network(self):
        settings = self.settings("workstation")
        settings["isolatedNetworks"] = []
        with self.assertRaises(DeploymentError) as caught:
            deployment_plan(self.profile(), settings, str(self.iso_path))
        self.assertIn("exactly 1", str(caught.exception))

    def test_memory_below_live_boot_minimum_is_rejected(self):
        settings = self.settings("workstation")
        settings["memoryMb"] = 512
        with self.assertRaises(DeploymentError) as caught:
            deployment_plan(self.profile(), settings, str(self.iso_path))
        self.assertIn("kernel panics", str(caught.exception))

    def test_run_requires_exact_confirmation_before_creating_vm(self):
        settings = self.settings("workstation")
        settings["confirmation"] = "yes"
        with self.assertRaises(DeploymentError) as caught:
            run_deployment(self.profile(), settings, str(self.iso_path))
        self.assertIn("DEPLOY Lab Proxy 01", str(caught.exception))

    def test_bundle_contains_media_plan_and_target_definition(self):
        with tempfile.TemporaryDirectory() as temp:
            fake_iso = Path(temp) / "hvproxy.iso"
            fake_iso.write_bytes(b"test iso")
            archive, name = create_bundle(self.profile(), self.settings("workstation"), str(fake_iso))
        self.assertEqual(name, "Lab Proxy 01-workstation.zip")
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            names = bundle.namelist()
            self.assertIn("Lab Proxy 01/proxylite-appliance.iso", names)
            self.assertIn("Lab Proxy 01/config.vfd", names)
            self.assertIn("Lab Proxy 01/Lab Proxy 01.vmx", names)
            self.assertIn("Lab Proxy 01/deployment-plan.json", names)

    def test_every_hypervisor_bundle_uses_open_appliance_media_name(self):
        definitions = {
            "workstation": "Lab Proxy 01/Lab Proxy 01.vmx",
            "hyperv": "Lab Proxy 01/deploy-hyperv.ps1",
            "proxmox": "Lab Proxy 01/deploy-proxmox.sh",
            "esxi": "Lab Proxy 01/deploy-esxi.ps1",
        }
        for target, definition in definitions.items():
            with self.subTest(target=target):
                archive, _ = create_bundle(self.profile(), self.settings(target), str(self.iso_path))
                with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
                    names = bundle.namelist()
                    self.assertIn("Lab Proxy 01/proxylite-appliance.iso", names)
                    self.assertIn("Lab Proxy 01/config.vfd", names)
                    self.assertIn(definition, names)

    def test_open_iso_name_is_preferred_but_legacy_name_remains_supported(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            legacy = root / "hvproxy.iso"
            legacy.write_bytes(b"legacy")
            self.assertEqual(find_iso(str(legacy)), legacy.resolve())
            open_iso = root / "proxylite-appliance-amd64.iso"
            open_iso.write_bytes(b"open")
            self.assertEqual(find_iso(str(open_iso)), open_iso.resolve())


if __name__ == "__main__":
    unittest.main()
