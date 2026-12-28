# Changelog

## 0.6.4 - 2026-12-28

- Settings can be saved: F2 writes them to a virtual floppy, or to a small
  empty virtual disk where there is no floppy drive (Hyper-V Generation 2).
  They come back at the next start. Two copies with checksums, so a power cut
  during a save keeps the previous one. A disk is only used when it is
  completely empty (up to 4 GB) or already holds these settings.
- The screen shows Saved or NOT SAVED; an older Configurator floppy still
  works and is only replaced after a confirmation.
- Settings follow the adapter's MAC address. When the eth order changes, each
  adapter gets its own name back; an unknown adapter never inherits settings.
  M gives the settings of a missing adapter to a new one, or forgets them.
- "No Internet (blocked)" is the new name of outbound "None (fully closed)":
  the network has no way out, while port forwards such as RDP still come in
  from the PCs or subnets in "Only from" (several allowed).
- The console keeps its colours after leaving the shell.
- Tested in VMware: save to floppy (BIOS) and to an empty disk (UEFI), hard
  power-off, restore with eth1 and eth2 swapped; blocked network reachable on
  the RDP port from a listed source only; an old Configurator floppy. Saving
  has not run on Hyper-V yet.

## 0.6.3 - 2026-12-16

- Routing table (console screen 6 Routes): subnets outside the appliance
  reached through a next-hop router, with metric (primary/backup) and on/off.
  The next hop can be on the eth0 side or inside a closed network (a lab
  router or layer-3 switch). Subnets behind a lab router follow that closed
  network's outbound, reach, port-forward and DHCP-relay rules.
- Optional default gateway: replaces the one eth0 gets from DHCP or its
  static setting (must be on eth0's network).
- Screen-test tools kept in ProxyAppliance/tests/harness.

## 0.6.2 - 2026-12-12

- Port forwards ("pinholes") from the eth0 side into one lab machine, for
  example RDP: eth0 port 3389 to 172.20.10.10:3389, TCP, UDP or both, an
  optional "Only from" list (an admin PC or network), on/off per forward.
  New console screen 5 Forwards; the Network and Info screens show them.
  Nothing comes in unless a forward is added.

## 0.6.1 - 2026-12-12

- DHCP per closed network is now a choice: this appliance, relay to a
  server, or off. Relay passes requests on to up to two DHCP servers inside
  other closed networks (for example a Windows DHCP server in the servers
  lab); their replies and the clients' renewals are let through.
- "May reach" per closed network: the other closed networks it may open
  connections to (eth1 eth3, or all). One direction only; replies come back.
  The global "Closed nets reach each other" option stays.
- eth0 has one DHCP client again: the image also started Debian's dhclient
  on eth0 next to systemd-networkd (live-boot's allow-hotplug entry, also in
  0.5.0), which gave upstream DHCP servers a second lease. ifupdown's per
  interface units are now masked, and networkd uses the MAC as its client
  identity.
- The DHCP column shows "static" for a fixed eth0.
- /etc/resolv.conf now points at the appliance's resolver. live-boot leaves it
  empty; the removed dhclient used to fill it, so without this the
  appliance's own name lookups failed.
- The console keeps its colours after returning from the shell.
- Tested in VMware: a client in one closed network got its address from a
  DHCP server in another through the relay; reach allowed client to server
  and kept server to client closed.

## 0.6.0 - 2026-12-05

- Renamed to **Proxy.meNOW!**, a meNOW! product: console, boot screen,
  Configurator title and Hyper-V helper show the new name and the meNOW!
  navy and orange colours; default hostname `proxy-menow`. Internal names
  (repository, folders, ISO file name, services, firewall chains) stay ProxyLite.

- Boot without a virtual floppy: the ISO alone is enough. A full-screen live
  console on tty1 configures the appliance while it runs.
- eth0 is the uplink with Internet access (DHCP or static). Every other adapter
  can become a closed network with its own gateway, optional DHCP pool and an
  outbound policy: Internet only (private ranges blocked), Internet and the
  uplink LAN, or none.
- Closed networks get NAT out through eth0, DNS forwarding from the appliance,
  and stay separate from each other unless switched on. Nothing from the eth0
  side can open a connection into a closed network or to the appliance.
- Adapters are detected while the appliance runs (for example a network adapter
  hot-added to a Hyper-V Generation 2 VM); a set-up adapter that comes back is
  configured again automatically. Adapters beyond eth9 are supported.
- LLDP: lldpd announces the appliance on every adapter (optional on eth0) and
  the console shows each adapter's neighbour.
- Pinger: many continuous pings at once (lists and ranges such as
  172.20.10.40-50), each with source address, interval, payload size and TTL,
  pause/reset/remove, loss and a history bar; traceroute; and a subnet sweep.
- The floppy path still works: a VFD found at boot is applied as before, and
  the console then shows that configuration. Without a floppy, or with an
  empty drive, the console configures the appliance.
- Fix: a VFD with DHCP enabled hung the boot step (dnsmasq logged to the
  caller's pipe); this was also present in 0.5.0.
- Saving a change only touches what changed: editing one closed network no
  longer restarts eth0's DHCP, and DHCP/DNS restarts only when its own
  settings change. Forwarding stays closed while firewall rules reload.
- Tested on the final build in VMware Workstation: UEFI and BIOS boot, no
  floppy and floppy, two closed networks at once, DHCP/DNS/NAT for a client
  VM, isolation of the uplink LAN, outbound policy change without packet
  loss, DHCP pool change (DHCP/DNS restart) with DNS staying up, link
  disconnect/reconnect and PCI hot-remove/rescan of a NIC with automatic
  recovery. Not yet run on Hyper-V; real hot-add was simulated by PCI rescan.

## 0.5.0 - 2026-09-25

- Add arbitrary persistent Router-mode downstream static routes with selectable
  transit interface, next hop, and metric, including primary/backup paths.
- Add a stateful restricted-forwarding policy with ordered allow/drop rules,
  exact source/destination CIDRs, direction, protocol, and destination ports.
- Add optional Router-mode egress masquerade with explicit source CIDRs and
  preserved destination CIDRs so management telemetry retains source identity.
- Add configurator controls, VFD import/export round-tripping, appliance
  networkd/iptables implementation, and regression coverage for these features.
- Document the NetworkMeNOW dual-core routed deployment and its static-route
  failover limitation.
- Print bounded interface, gateway-DNS, public TCP, and DNS-resolution checks
  on the appliance console after configuration is applied.

## 0.4.0 - 2026-09-12

- Add an explicit Proxy/NETMAP or Router/direct operating-mode selector.
- Persist the selected mode in JSON profiles and settings-v2 VFD images while
  keeping existing profiles and VFDs in Proxy mode by default.
- In Router mode, route real downstream CIDRs without NETMAP, DNAT, SNAT, or
  access-IP pinholes.
- Generate mode-correct Windows and Linux upstream route commands and update
  the interactive topology explanation, deployment mapping, and checklist.
- Add an importable two-network Router profile and appliance/configurator
  regression tests.
- Let manual ISO and Windows builds upload directly to an existing GitHub
  release when Actions artifact storage is unavailable.

## 0.3.0 - 2026-08-29

- Add tinyPinger Live CD: a full-screen Debian/GTK protected-side test VM with
  DHCP-first networking, validated runtime static configuration, and multiple
  independent graphical ping terminals.
- Add bounded graphical traceroute panels plus automatic LLDP advertisement,
  local transmit statistics, and LLDP neighbor discovery on tinyPinger `eth0`.
- Add reproducible tinyPinger ISO/source/checksum builds, CI coverage, tagged
  release assets, VMware Workstation deployment helper, and hypervisor network
  placement instructions.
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
