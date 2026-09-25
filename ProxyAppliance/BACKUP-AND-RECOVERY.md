# ProxyLite configuration backup and recovery

ProxyLite is a diskless appliance. Its supported durable configuration consists of:

1. the editable JSON profile used by Proxy Appliance Configurator; and
2. the exact 1,474,560-byte `config.vfd` exported from that profile.

The appliance reads the VFD at boot and derives systemd-networkd, dnsmasq, route, firewall, and NAT state in RAM. It intentionally has no SSH server, default password, persistent disk, remote configuration API, or independent running/startup configuration database. Manual in-guest changes are unsupported and disappear at reboot.

## What to retain

For every deployed appliance, keep a protected bundle containing:

- the normalized JSON profile;
- its generated `config.vfd`;
- the exact ISO and configurator release names, versions, and SHA-256 hashes;
- the VM definition or a written hardware/NIC-order manifest;
- hypervisor network mappings;
- site-specific WAN address reservation, gateway, DNS, upstream route, and firewall information;
- a validation record and rollback procedure.

Profiles and VFDs normally contain addressing and security policy. Treat them as private operational configuration even though ProxyLite does not embed credentials by default. Do not publish a site profile merely because the application source is public.

## Export and verify

1. In the configurator, select **Save profile** to retain editable JSON.
2. Select **Download config.vfd** after validation.
3. Record hashes:

   ```powershell
   Get-FileHash .\profile.json -Algorithm SHA256
   Get-FileHash .\config.vfd -Algorithm SHA256
   Get-FileHash .\proxylite-appliance-amd64.iso -Algorithm SHA256
   Get-FileHash .\ProxyApplianceConfigurator.exe -Algorithm SHA256
   ```

4. Confirm the VFD size is exactly 1,474,560 bytes.
5. Import the saved VFD into the same configurator version and validate it. The imported normalized profile should match the saved normalized JSON.
6. Store the bundle in protected, versioned backup storage and test extraction.

The attached VM-directory VFD may be exclusively locked while the VM is running. Do not bypass the lock or hot-copy it. Preserve the source VFD used for deployment, or shut down the appliance normally before copying and comparing the attached image.

## Clean-host recovery

1. Install a supported hypervisor and obtain a verified ProxyLite release from the project release page.
2. Verify ISO/configurator hashes before use.
3. Restore and validate the JSON profile; export a new VFD and compare its hash with the retained VFD.
4. Recreate a BIOS-compatible, diskless VM with one vCPU and at least 1024 MB RAM.
5. Attach the ISO as boot CD/DVD and VFD as the virtual floppy.
6. Attach NICs in the exact saved order: `eth0` is external; subsequent adapters map to profile rows as `eth1` through `eth9`.
7. Recreate VMware VMnets, Hyper-V vSwitches, Proxmox bridges, or ESXi port groups before connecting NICs. Names alone do not recreate their Layer-2 membership or uplinks.
8. Recheck WAN address availability/reservation. Never boot an old and replacement appliance with overlapping addresses simultaneously.
9. Boot with downstream links controlled, inspect the console summary, then activate links in stages.
10. Restore upstream/client routes and verify allowed traffic, blocked traffic, source-IP preservation, DNS, and certificate-verified Internet access as applicable.

VMware Workstation and Hyper-V can be deployed directly through the configurator. Proxmox and ESXi deployment bundles remain reviewable before execution. See the main README for current platform prerequisites and limitations.

## Changing an existing configuration

1. Save the current JSON/VFD and their hashes.
2. Edit a copy of the JSON profile.
3. Validate, review XML/routes/warnings, and export the replacement VFD.
4. Shut down the appliance.
5. Replace the attached VFD, keeping the previous image for rollback.
6. Confirm NIC order and boot.
7. Run the same traffic validation used for initial deployment.

Rollback is to shut down the VM, reattach the previous verified VFD, and boot again. If the issue is in the new ISO rather than policy, restore both the prior ISO and its matching VFD. Keep client/upstream route rollback separate and documented.

## What cannot be exported live

ProxyLite does not expose live iptables counters or generated networkd files remotely. This is a deliberate reduction of attack surface. Validate configuration from the authoritative profile/VFD and validate behavior with controlled traffic. A site that needs remote counter collection should add a separately designed, authenticated, read-only management channel rather than enabling a general shell.

Static route metrics only fail over when the preferred route/link becomes unavailable locally. They do not detect a failed remote peer while Ethernet carrier remains up. Use dynamic routing or external health monitoring when that failure mode must be covered.
