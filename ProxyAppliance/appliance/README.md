# ProxyLite Open Appliance

This directory builds the redistributable, diskless Linux appliance used by
Proxy Appliance Lite. It contains no Veeam or other vendor appliance files.

The image is based on Debian Live `bookworm` and includes only packages from
Debian's `main` archive. Repository code provides the boot-time service that
reads settings-v2 XML from the raw 1.44 MB virtual floppy at `/dev/fd0` and
configures:

- `eth0` with DHCP or a static production address;
- `eth1` through `eth9` as downstream VM gateways;
- optional DHCP service on downstream interfaces;
- persistent static routes through selected downstream transit interfaces;
- forwarding with downstream-to-downstream traffic denied by default;
- direct Router mode with open or restricted scoped forwarding and optional
  selective egress masquerade; or
- Proxy mode with one-to-one subnet NETMAP translation and optional whole-IP
  pinhole DNAT/SNAT mappings.

The mode is read from `nat/mode` in the settings-v2 VFD. Missing mode fields
default to `proxy` for compatibility with existing VFDs. Router mode rejects
NETMAP and pinhole entries, routes real downstream CIDRs unchanged, and only
adds source NAT when explicit egress masquerade sources are configured. An
ordered preserved-destination list bypasses that NAT for management traffic.

No SSH server, web server, persistent disk, default password, vendor key, or
remote management agent is included. Boot status is written to the VM console
and systemd journal, including per-interface carrier/address state plus bounded
gateway-DNS, public TCP, and DNS-resolution checks. BIOS and UEFI boot menus automatically start their default
appliance entry after three seconds, so hypervisor deployment is unattended.

## Build on Debian

```sh
sudo apt-get update
sudo apt-get install -y live-build xorriso isolinux syslinux-common \
  grub-efi-amd64-bin grub-pc-bin squashfs-tools
sudo ./build.sh
```

The output is `output/proxylite-appliance-amd64.iso` with
`output/SHA256SUMS.txt`. The GitHub workflow performs the same build in a clean
Debian container and publishes package/license manifests alongside the ISO.

Debian package components retain their own licenses. The appliance integration
code in this directory is covered by the repository MIT license; the resulting
ISO is a collective distribution whose individual package license texts are
included under `/usr/share/doc`.
