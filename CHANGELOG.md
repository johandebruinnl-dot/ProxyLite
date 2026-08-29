# Changelog

## 0.3.0 - 2026-08-29

- Add the fully open ProxyLite Debian Live appliance source and reproducible ISO
  build.
- Apply generated VFD settings at boot with systemd-networkd, dnsmasq, iptables
  NETMAP, whole-IP pinholes, and isolated-interface forwarding policy.
- Preserve deployment planning, bundles, and direct deployment on VMware
  Workstation, Hyper-V, Proxmox VE, and VMware ESXi/vCenter.
- Add manual ISO builds and combined tagged releases containing the open ISO,
  Windows configurator, checksums, package manifest, and appliance source.
- Prefer the open appliance ISO while retaining explicit legacy ISO
  compatibility.
- Autostart the default BIOS and UEFI boot entries after three seconds and
  verify the open ISO, generated VFD, NAT lease, firewall service, and ICMP in
  a VMware Workstation smoke test.

## 0.2.0 - 2026-08-28

- Add the local browser-based network configuration console.
- Generate and import native 1.44 MB `config.vfd` images.
- Configure external and isolated networks, DHCP, inter-network routing,
  masquerade ranges, whole-IP pinholes, and client route instructions.
- Add deployment planning, portable bundles, and direct deployment adapters
  for VMware Workstation, Hyper-V, Proxmox VE, and VMware ESXi.
- Add a PyInstaller-based standalone Windows build.
- Add tests, public-safe media exclusions, security guidance, and CI metadata.
- Enforce the live-tested 1 GB minimum that avoids an initramfs OOM boot loop.
