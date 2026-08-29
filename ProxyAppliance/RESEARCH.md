# Appliance research notes

## Open replacement status

The repository now contains a clean ProxyLite Open Appliance implementation
under [`appliance/`](appliance/). It is a Debian Live system assembled from
Debian `main` packages plus original repository code. It reads the same safe,
generated settings-v2 VFD so all existing configurator profiles and all four
hypervisor deployment adapters remain usable.

The open implementation uses systemd-networkd for interfaces, dnsmasq for
isolated DHCP, and iptables for stateful forwarding, whole-subnet NETMAP, and
whole-IP pinholes. It does not copy any kernel, initramfs, script, key, account,
or binary from the inspected legacy media. The rest of this document records
the legacy compatibility research that informed externally visible behavior;
it is not a description of files included in the open ISO.

## What is in the supplied files

`hvproxy.iso` is a small bootable, diskless Linux appliance. Its ISO contains a
kernel, gzip-compressed initramfs, ISOLINUX configuration, and EFI image. The
initramfs includes BusyBox-style system tools, `iproute2`, `iptables`,
`arptables`, `xmlstarlet`, Hyper-V integration daemons, DHCP services, and
network/NAT boot scripts.

`config.vfd` is not a FAT filesystem in this build. It is appliance settings-v2
XML beginning at byte zero and padded with NUL bytes to exactly 1,474,560 bytes.
The appliance reads `/dev/fd0` as XML, validates it against `settings.dtd`, and
applies it during the system initialization runlevel. On a critical failure, it
can write logs back to the same device.

The original media files were not modified by this work.

Live VMware Workstation 17 testing found that the appliance needs at least
1 GB RAM. With 512 MB the kernel runs out of memory while populating the
initramfs and repeatedly resets; with 1024 MB the same generated VFD boots,
obtains DHCP on an E1000 NAT adapter, and responds to ICMP. The deployment UI
therefore enforces a 1024 MB minimum.

Inspection-time SHA-256 values:

- `hvproxy.iso`: `B1C041CE8D2829B6B796D64B6B8E0C97D4B9873CA84EB5CEE1A69753C95EAE20`
- `config.vfd`: `149BE4F8309221DFB12FFCF789B4AFBC5AFC54B8F66C7EF2406D81EF64542C61`

## Observed boot sequence

The relevant boot scripts perform these actions:

1. Read and validate configuration from `/dev/fd0` (or a command-line-overridden
   configuration device).
2. Run configured preboot commands.
3. Rebuild local account, group, shadow, and optional SSH host-key files from
   the XML.
4. Configure `lo` and `eth0` in the root namespace.
5. Create namespace `VLAB` and move every remaining `ethN` into it.
6. Add routes, DNS, and host records.
7. Enable IPv4 forwarding, join the namespaces with a veth pair, and apply
   stateful forwarding/NAT rules.
8. Configure whole-subnet `NETMAP`, individual static-IP DNAT mappings, and
   optional DHCP services.

The isolated namespace's forwarding policy defaults to `DROP`. Established and
related traffic is accepted. Traffic arriving from the root namespace through
the veth link is accepted; optional internal routing adds forwarding among the
isolated vNICs.

## Mapping semantics

The settings schema calls a whole-IP pinhole a `map`:

- `src`: isolated VM address
- `src_dev`: isolated adapter (`eth1`–`eth9`)
- `dst`: external access address
- `dst_dev`: external adapter (`eth0`)

A subnet translation is a `netmap2`:

- `src_net2`: isolated network, netmask, and isolated adapter
- `dst_net2`: masquerade network, same-size netmask, and `eth0`

The configurator uses these native elements instead of injecting arbitrary boot
commands. It also enforces equal isolated/masquerade prefix sizes, which is
required for predictable one-to-one NETMAP translation.

## Security findings

The supplied `config.vfd` contains a reusable RSA private key and two password
hashes. Reusing the image as-is would clone those secrets into every appliance.
Generated VFDs therefore:

- set local shadow entries to locked (`!`),
- omit `ssh_settings`, and
- import network/NAT data only from an existing VFD.

The ordinary Hyper-V runlevel does not start SSH in the inspected image. The
interactive credentials are not needed for its routing role.

## Why the UI is outside the appliance

The image has no writable persistent system disk and consumes configuration
only at boot. Embedding a web UI would require repacking a vendor boot image,
maintaining a second initramfs, opening a management service on a routing
boundary, and repeating the modification after vendor updates. A localhost
generator is smaller, auditable, and leaves the original media intact.

## Vendor documentation cross-check

The observed implementation matches the vendor's documented virtual-lab
design:

- [Proxy Appliance](https://helpcenter.veeam.com/docs/vbr/userguide/surebackup_proxy_appliance_hv.html)
  describes one production-side adapter plus one adapter per isolated network,
  with the appliance acting as the gateway.
- [IP Masquerading](https://helpcenter.veeam.com/docs/vbr/userguide/surebackup_ip_masquerading.html)
  documents a routed masquerade CIDR whose host bits correspond to isolated VM
  addresses.
- [Static IP Mapping](https://helpcenter.veeam.com/docs/vbr/userguide/surebackup_ip_mapping.html)
  documents reserving an unused production-side address and mapping it to an
  isolated VM.
- [Specify Network Settings](https://helpcenter.veeam.com/docs/vbr/userguide/vlab_net_settings_hv.html)
  documents the gateway-IP convention, DHCP option, inter-vNIC routing, and
  nine-isolated-network limit.

These pages describe Veeam Backup & Replication behavior and terminology; they
do not grant a license to redistribute the supplied appliance media.
