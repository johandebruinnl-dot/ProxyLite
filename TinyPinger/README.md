# tinyPinger Live CD

tinyPinger is a small, open-source Debian Live graphical network probe. It is
designed to boot as a disposable VM behind ProxyLite—or on any isolated virtual
network—without installing an operating system to disk.

At boot it automatically logs into a restricted `tinypinger` account and opens
one full-screen GTK application. The application:

- attempts IPv4 DHCP on `eth0` automatically;
- shows the current address, prefix, default gateway, and network mode;
- accepts a validated manual IPv4 address, prefix, gateway, and up to three DNS
  servers when DHCP is unavailable or belongs to the wrong virtual network;
- creates multiple independent ping panels, one per IPv4 target; and
- starts, stops, and removes each ping process without invoking a shell.

Manual network changes are intentionally runtime-only. Rebooting restores DHCP,
which keeps the ISO safe and repeatable for lab use.

## Use behind ProxyLite in VMware Workstation

Both VMs must share the same isolated VMware network. For the standard example:

```text
production/NAT -- ProxyLite eth0
                       |
              ProxyLite eth1 = 172.20.10.1/24
                       |
                    VMnet1
                       |
                tinyPinger eth0 = 172.20.10.40/24
                gateway = 172.20.10.1
```

1. Keep the running ProxyLite VM's isolated adapter attached to `VMnet1`.
2. Build or download `tinypinger-live-amd64.iso`.
3. From PowerShell, run:

   ```powershell
   .\TinyPinger\deploy-workstation.ps1 -IsoPath .\TinyPinger\output\tinypinger-live-amd64.iso -Network VMnet1 -Name tinyPinger-lab
   ```

4. tinyPinger first tries DHCP. VMware host-only networks commonly run their own
   DHCP server, so a lease such as `192.168.x.x` may appear even though ProxyLite's
   isolated subnet is `172.20.10.0/24`. In that case, enter:

   - IP address: `172.20.10.40`
   - Prefix: `24`
   - Gateway: `172.20.10.1`
   - DNS: optional

   Then select **Apply static IPv4**.
5. Select **Ping gateway**. A terminal panel should show replies from
   `172.20.10.1`. Add other IPv4 targets to open more independent panels.

Do not attach tinyPinger to a bridged production network when the intent is to
test the protected side. Its only vNIC belongs on the same isolated vSwitch,
port group, bridge, or VMnet as the relevant ProxyLite isolated vNIC.

## Other hypervisors

tinyPinger needs one vCPU, 1 GB RAM, the ISO as bootable CD/DVD media, and one
E1000-compatible or standard virtual NIC. Attach that NIC as follows:

The live image includes display and guest-integration support for VMware SVGA,
QXL/SPICE, generic VESA/framebuffer, and kernel modesetting displays. This
covers VMware Workstation/ESXi, Proxmox VE's common VirtIO/QXL displays, and
Hyper-V's synthetic framebuffer. If the graphical application itself cannot
start, the session displays an error instead of silently leaving a black
screen; its detailed diagnostic log is `/tmp/tinypinger-session.log`.

| Hypervisor | tinyPinger NIC attachment |
|---|---|
| Hyper-V | The same private/internal vSwitch used by a ProxyLite isolated adapter |
| Proxmox VE | The same Linux bridge or VLAN-aware bridge/VLAN used by a ProxyLite isolated adapter |
| VMware ESXi/vCenter | The same isolated port group used by a ProxyLite isolated adapter |
| VMware Workstation | The same custom VMnet used by a ProxyLite isolated adapter |

Avoid enabling a second DHCP server on that isolated segment. If a hypervisor's
built-in DHCP cannot be disabled, use tinyPinger's static configuration after
boot, or create a dedicated virtual network without hypervisor DHCP.

## Build the ISO

Build on Debian 12, or inside a privileged Debian 12 container:

```sh
apt-get update
apt-get install -y --no-install-recommends \
  ca-certificates live-build xorriso isolinux syslinux-common \
  grub-efi-amd64-bin grub-pc-bin squashfs-tools python3
cd TinyPinger
chmod +x build.sh auto/config config/hooks/live/*.hook.chroot
python3 -m unittest discover -s tests -v
./build.sh
```

The `output` directory contains the ISO, source archive, package manifest,
license-file inventory, and SHA-256 checksums. GitHub Actions can perform the
same reproducible build with the **Build tinyPinger ISO** workflow.

## Security and limitations

- Ping targets are IPv4 literals, not hostnames or arbitrary command strings.
- Ping processes are created from a fixed argument list with no shell.
- The unprivileged graphical account can only run the fixed network helper with
  `sudo`; the helper validates values and only rewrites the fixed `eth0`
  systemd-networkd file.
- tinyPinger is a diagnostic endpoint, not a traffic generator, vulnerability
  scanner, or general desktop.
- Debian packages retain their original licenses; tinyPinger's own source is
  covered by the repository MIT license.
