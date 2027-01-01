# Proxy.meNOW!

<img src="ProxyAppliance/brand/proxy-menow-logo.png" alt="Proxy.meNOW!" width="420">

**Proxy.meNOW!** (formerly ProxyLite) is a meNOW! product
([menow.page](https://menow.page/)). Its web page is
[proxymenow.menow.page](https://proxymenow.menow.page/).
The repository, folders, file names and service names keep the ProxyLite name, so
existing builds, scripts and deployments keep working.

[![CI](https://github.com/johandebruinnl-dot/ProxyLite/actions/workflows/ci.yml/badge.svg)](https://github.com/johandebruinnl-dot/ProxyLite/actions/workflows/ci.yml)

ProxyLite is an open-source, diskless network proxy appliance and its local
configuration/deployment application. It is intended for virtual labs where
one VM connects a production-facing virtual network to one or more isolated
virtual networks.

This repository contains two bootable Debian Live appliances:

- **ProxyLite Open Appliance** can operate as a translated proxy using
  one-to-one NETMAP aliases, or as a conventional IPv4 router that forwards
  the real downstream subnets without NAT.
- **tinyPinger Live CD** is a disposable graphical test VM for the protected
  side. It provides DHCP/static addressing, concurrent ping panels,
  traceroute, and LLDP advertisement/discovery.

The included **Proxy Appliance Configurator** replaces hand-edited XML. Its
browser console creates profiles, validates networks, generates a native
`config.vfd`, displays required routes, and deploys the proxy to VMware
Workstation, Hyper-V, Proxmox VE, or VMware ESXi/vCenter.

No licensed legacy ISO is required to build or run the open-source system.

## Repository contents

| Component | Location | Purpose |
| --- | --- | --- |
| Proxy configurator | [`ProxyAppliance/configurator`](ProxyAppliance/configurator) | Local web UI and API for profiles, VFD generation, routes, and deployment |
| Open proxy appliance | [`ProxyAppliance/appliance`](ProxyAppliance/appliance) | Reproducible Debian Live ISO source and Linux routing/firewall service |
| tinyPinger | [`TinyPinger`](TinyPinger) | Reproducible graphical Debian Live network-test ISO |
| Deployment adapters | [`ProxyAppliance/configurator/deployment.py`](ProxyAppliance/configurator/deployment.py) | VMware Workstation, Hyper-V, Proxmox, and ESXi/vCenter deployment |
| Tests | [`ProxyAppliance/tests`](ProxyAppliance/tests) and [`TinyPinger/tests`](TinyPinger/tests) | Configuration, appliance, deployment, and diagnostic tests |

The detailed proxy configuration guide is in
[`ProxyAppliance/README.md`](ProxyAppliance/README.md). The dedicated
tinyPinger guide is in [`TinyPinger/README.md`](TinyPinger/README.md).

## Downloads: source, Actions artifacts, and Releases

The source code is stored in Git. Generated ISOs, the Windows EXE, and VFDs are
not committed to Git history. This keeps the repository reviewable and avoids
publishing deployment credentials.

| Deliverable | Stored in Git commits? | How it becomes downloadable |
| --- | --- | --- |
| Source code and build scripts | **Yes** | Clone or download the repository |
| `proxylite-appliance-amd64.iso` | No | Run [**Build open appliance ISO**](https://github.com/johandebruinnl-dot/ProxyLite/actions/workflows/build-appliance.yml), or download it from a tagged GitHub Release |
| `tinypinger-live-amd64.iso` | No | Run [**Build tinyPinger ISO**](https://github.com/johandebruinnl-dot/ProxyLite/actions/workflows/build-tinypinger.yml), or download it from a tagged GitHub Release |
| `ProxyApplianceConfigurator.exe` | No | Run [**Build Windows executable**](https://github.com/johandebruinnl-dot/ProxyLite/actions/workflows/build-windows.yml), or download it from a tagged GitHub Release |
| `config.vfd` | **Never published** | Generate it locally with the configurator for the specific deployment |
| Legacy `hvproxy.iso` | **Never published** | Optional licensed compatibility media; it is not needed for ProxyLite Open Appliance |

Manual workflow artifacts are attached to an individual successful Actions
run and GitHub may expire them according to repository retention settings.
GitHub Release assets are the permanent, versioned download mechanism. Pushing
a tag whose name starts with `v` (for example `v1.0.0`) runs the combined
release workflow and publishes both ISOs, the Windows EXE, manifests, source
archives, and SHA-256 files.

To obtain a manual build, open the required workflow above, choose **Run
workflow**, wait for the green check mark, open that run, and download the named
artifact at the bottom of its summary page. GitHub supplies each artifact as a
ZIP download.

At the time this README was updated, the repository had no `v*` release tag.
That means the builds can exist as Actions artifacts without yet appearing on
the repository's **Releases** page. Do not assume that a local file or an
Actions build is a permanent Release asset.

The VFD is intentionally different. It is not a universal installer image; it
contains the selected IP networks and appliance settings. An imported legacy
VFD can also contain password hashes or private keys. Generate a fresh VFD for
each environment and retain it with that environment's private deployment
records.

## Quick start

### Use a Windows build

1. Obtain `ProxyApplianceConfigurator.exe` and
   `proxylite-appliance-amd64.iso` from the same trusted workflow run or GitHub
   Release.
2. Put them in the same folder.
3. Verify the published SHA-256 values.
4. Run `ProxyApplianceConfigurator.exe`. The unsigned community build may
   trigger Windows reputation protection.
5. The configurator opens <http://127.0.0.1:8787> in the default browser.
6. Select **Proxy / NETMAP** or **Router / direct**, configure the external and
   downstream networks, validate the profile, and export `config.vfd`.
7. Preview the deployment plan before creating the proxy VM.

The Windows EXE does not embed either ISO or a VFD.

### Run from source

Python 3.10 or newer is required:

```powershell
cd ProxyAppliance
powershell -ExecutionPolicy Bypass -File .\start-configurator.ps1
```

On Linux or macOS:

```sh
cd ProxyAppliance
./start-configurator.sh
```

A two-network example is available at
[`ProxyAppliance/examples/two-network-profile.json`](ProxyAppliance/examples/two-network-profile.json).

## Live console

The `live-console` branch boots straight into a full-screen, keyboard-driven
console on the VM screen. A virtual floppy or small empty disk is optional: `F2`
saves the settings on it and they come back at the next start.

| Key | Screen | What it does |
| --- | --- | --- |
| `1` | Network | Every adapter as it appears, with MAC, link, address, DHCP and LLDP neighbour. `Enter` sets one up; saving applies it at once. |
| `2` | Ping | `N` starts pings to several addresses at once (`172.20.10.40 8.8.8.8` or `172.20.10.40-50`), with source, interval, size and TTL. `G` pings the uplink gateway and 1.1.1.1. `Space` pauses, `R` resets, `Del` removes. |
| `3` | Trace | `T` traceroute, `W` sweeps a subnet and lists who answered. |
| `4` | Info | Routes, DHCP leases handed out, LLDP neighbours, upstream DNS. |

`O` opens options (hostname, let closed networks reach each other, LLDP on
eth0), `S` opens a root shell and `X` restarts or powers off. Settings live in
memory until you save them with `F2`. Adapters are recognised by MAC address.

Roles: **eth0 is always the uplink** to the network with Internet access. Each
other adapter can be a **closed network**: the appliance is its gateway, can
hand out DHCP and DNS, and NATs its traffic out through eth0. Outbound policy
per closed network is *Internet only* (all private ranges blocked), *Internet
and uplink LAN*, or *No Internet (blocked)*. From the eth0 side only the port
forwards you add can connect in.

### Hyper-V (Generation 2) quick start

1. New VM, **Generation 2**, no virtual disk, **1 GB static memory**.
2. Firmware: **Secure Boot off**, boot from the DVD drive with the ISO.
3. Network adapter 1 on the external switch (becomes eth0).
4. Start the VM. Add network adapters on **Private** switches whenever you
   like, also while it runs: they appear on the Network screen as `NEW`.
   Match adapters by MAC address (Hyper-V Manager, adapter, Advanced Features).

`ProxyAppliance/New-ProxyLiteHyperV.ps1` creates such a VM.
The eth numbers follow the order in which Linux finds the adapters, which is
not always the order in the VM settings (VMware swapped eth1 and eth2 in a
test), so always match by MAC address.
On a guest Wi-Fi with a sign-in page (captive portal), eth0 gets an address
but no Internet, because the appliance has no browser to accept the portal.
Generation 1 VMs work too, but Hyper-V only adds network adapters to them while
they are off.

## Proxy mode versus Router mode

| Mode | Production route destination | Address translation | Pinholes | Best use |
| --- | --- | --- | --- | --- |
| **Proxy / NETMAP** | Masquerade CIDR, such as `172.31.10.0/24` | One-to-one NETMAP to real `172.20.10.0/24` | Optional whole-IP DNAT/SNAT | Labs that need distinct production-facing aliases |
| **Router / direct** | Real attached or statically routed downstream CIDR | None by default; optional selective egress masquerade | Scoped allow rules | Routed infrastructure with controlled management access |

Router mode is deliberately simple. A VM remains `172.20.10.40/24` with
gateway `172.20.10.1`; the production router gets
`172.20.10.0/24 via <ProxyLite eth0 IP>`. Packets retain their original
source and destination addresses in both directions. Use a static or reserved
`eth0` address. The configurator can either forward openly or enforce scoped
stateful allow rules on the appliance.

The downstream VMnet, vSwitch, bridge, or port group remains separate at Layer
2. Router mode makes it reachable at Layer 3 only where a route and firewall
policy permit it. It does not bridge the downstream broadcast domain into
production. Optional Internet masquerade can be limited to selected downstream
source CIDRs while preserving production/controller destinations without NAT.

## Network model

`eth0` is always the production-facing adapter. Every additional configurator
row creates an isolated proxy interface (`eth1` through `eth9`). Each isolated
interface must connect to its own private virtual switch, port group, bridge,
or VMnet.

```mermaid
flowchart LR
    P["Production client<br/>10.20.0.50"] -->|"route 172.31.10.0/24<br/>via 10.20.0.25"| E0["ProxyLite eth0<br/>10.20.0.25/24"]
    E0 -->|"NETMAP<br/>172.31.10.40 → 172.20.10.40"| E1["ProxyLite eth1<br/>172.20.10.1/24"]
    E1 --> SW1["Isolated switch A<br/>no physical uplink"]
    SW1 --> TP["tinyPinger<br/>172.20.10.40/24<br/>gateway 172.20.10.1"]
    E0 -->|"NETMAP<br/>172.31.20.60 → 172.20.20.60"| E2["ProxyLite eth2<br/>172.20.20.1/24"]
    E2 --> SW2["Isolated switch B<br/>no physical uplink"]
    SW2 --> VM2["Protected VM<br/>172.20.20.60/24<br/>gateway 172.20.20.1"]
```

Three address concepts matter:

1. The **real isolated network**, such as `172.20.10.0/24`, is assigned to
   protected VMs.
2. The **gateway IP**, such as `172.20.10.1`, belongs to the proxy's isolated
   NIC. Protected VMs use it as their default gateway.
3. The **masquerade network**, such as `172.31.10.0/24`, is an alias visible
   from production. It is routed to ProxyLite's `eth0` address and is not
   configured on protected VMs.

The host part is preserved. Production destination `172.31.10.40` maps to real
isolated host `172.20.10.40`. An upstream router therefore needs a route such
as `172.31.10.0/24 via 10.20.0.25`. For a first test, the configurator also
prints a route command that can be installed on one production client.

Whole-IP pinholes are separate from masquerade networks. A pinhole such as
`10.20.0.80 -> 172.20.10.80` places an unused production-side IP on the proxy
and maps all IP traffic to one protected VM. Restrict access with upstream
firewall rules or ACLs; it is not a port-specific forwarding rule.

## Configurator capabilities

- DHCP or static IPv4 on front adapter `eth0`.
- Explicit Proxy/NETMAP or Router/direct operating mode saved in the profile
  and VFD.
- One to nine isolated networks on `eth1` through `eth9`.
- Gateway, prefix, optional DHCP pool, and DNS per network; Proxy mode also
  requires a masquerade CIDR.
- DHCP suggestions derived from the entered gateway and prefix.
- A live topology example that updates as networks are added.
- Optional routing between isolated interfaces; disabled keeps them separated.
- Whole-IP pinholes from external addresses to selected isolated hosts in
  Proxy mode.
- Persistent Router-mode routes for networks beyond a directly attached
  transit, with independent next hops and metrics for primary/backup paths.
- Router-mode open or restricted stateful forwarding with ordered allow/drop
  rules scoped by direction, source/destination CIDRs, protocol, and ports.
- Optional egress masquerade for selected routed sources with explicit
  no-NAT destination CIDRs to preserve management and telemetry identities.
- Validation for overlaps, invalid pools, gateway conflicts, mismatched
  masquerade prefixes, and out-of-subnet mappings.
- Safe settings import from XML or VFD without copying imported private keys or
  password hashes.
- Editable JSON profiles and exact 1,474,560-byte `config.vfd` export.
- Windows and Linux route commands for either masquerade networks or real
  directly routed networks, depending on the selected mode.
- Reviewable plans, offline deployment bundles, and confirmed direct
  deployment.

Configuration is read from the virtual floppy at boot. To change a deployed
proxy, shut it down, replace the VFD, confirm NIC order, and boot it again.
See the [ProxyLite backup and recovery runbook](ProxyAppliance/BACKUP-AND-RECOVERY.md)
for protected JSON/VFD exports, clean-host reconstruction, validation, and rollback.

## Test the protected side with tinyPinger

tinyPinger boots directly from its ISO, automatically logs in to a restricted
account, and opens a full-screen GTK network console. It has no virtual disk
and does not need a virtual floppy.

It provides:

- automatic IPv4 DHCP followed by validated manual address configuration;
- current IP, prefix, default gateway, and configuration mode;
- multiple simultaneous ping panels, each with independent start/stop state;
- bounded IPv4 traceroute panels; and
- automatic LLDP advertisement as `tinyPinger` plus visible LLDP neighbors.

For the topology above, attach tinyPinger's only NIC to the same isolated
network as ProxyLite `eth1`. If ProxyLite DHCP is disabled and VMware's DHCP is
enabled on that VMnet, tinyPinger can receive an unexpected `192.168.x.x`
address from VMware. DHCP is a broadcast protocol, so any DHCP server sharing
the Layer-2 network can answer.

Use one of these valid arrangements:

- enable ProxyLite DHCP and disable the hypervisor's DHCP on that isolated
  network;
- create a dedicated isolated virtual network with no hypervisor DHCP; or
- leave DHCP as-is and configure tinyPinger manually, for example
  `172.20.10.40/24` with gateway `172.20.10.1`.

After applying the address, select **Ping gateway**. Then trace the gateway or
add more targets in separate panels. LLDP is limited to the local Layer-2
segment and virtual switches may filter its link-local frames, so an empty LLDP
neighbor list does not necessarily indicate an application failure.

Deploy a VMware Workstation test VM with:

```powershell
.\TinyPinger\deploy-workstation.ps1 `
  -IsoPath .\TinyPinger\output\tinypinger-live-amd64.iso `
  -Network VMnet1 `
  -Name tinyPinger-lab
```

The helper explicitly disables the VMware virtual floppy, preventing the
floppy error seen with earlier VM definitions. On other hypervisors, create a
1-vCPU, 1-GB RAM, diskless VM, attach the tinyPinger ISO as the boot CD/DVD, and
connect its single NIC to the required isolated network.

## Hypervisor support

| Target | ProxyLite deployment | tinyPinger attachment |
| --- | --- | --- |
| VMware Workstation 17 | Diskless BIOS VMX, ISO, VFD, ordered E1000 NICs, optional automatic start through `vmrun` | Same custom VMnet as the chosen isolated proxy NIC; deployment helper included |
| Microsoft Hyper-V | Diskless Generation 1 VM, ISO, VFD, ordered vSwitches | Same Private/Internal vSwitch as the chosen isolated proxy NIC |
| Proxmox VE | SeaBIOS/e1000 VM created through `qm`; media uploaded through key-based SSH/SCP | Same isolated Linux bridge or bridge/VLAN |
| VMware ESXi/vCenter | BIOS VM with CD, floppy, and ordered E1000 devices through `govc` | Same isolated port group |

Allocate at least 1 GB RAM to both live appliances. ProxyLite's open ISO was
boot-tested on VMware Workstation 17 with the generated VFD: `eth0` obtained a
VMware NAT lease, `eth1` received its configured gateway, the routing/firewall
service reached ready state, and the appliance answered ICMP. A 512 MB proxy VM
failed while unpacking its initramfs.

The Proxmox and ESXi deployment adapters have automated tests and produce
reviewable commands, but should first be exercised on a disposable lab host.
The configurator refuses to overwrite an existing VM or deployment directory.

## Build and test

Build the standalone Windows executable:

```powershell
cd ProxyAppliance
powershell -ExecutionPolicy Bypass -File .\build-executable.ps1
```

Run the local tests from the repository root:

```powershell
python -m unittest discover -s ProxyAppliance/tests -v
python -m unittest discover -s TinyPinger/tests -v
node --check ProxyAppliance/configurator/static/app.js
```

Build the open proxy ISO on Debian 12 or with the **Build open appliance ISO**
workflow:

```sh
cd ProxyAppliance/appliance
sudo apt-get install -y live-build xorriso isolinux syslinux-common \
  grub-efi-amd64-bin grub-pc-bin squashfs-tools
sudo ./build.sh
```

Build tinyPinger on Debian 12 or with **Build tinyPinger ISO**:

```sh
cd TinyPinger
python3 -m unittest discover -s tests -v
sudo ./build.sh
```

Both ISO builds produce the image, `SHA256SUMS.txt`, the exact Debian package
manifest, a license-file inventory, and a source archive under their ignored
`output` directories.

## Security and limitations

- IPv4 only.
- The configurator binds to localhost by default; do not expose it to an
  untrusted network.
- Newly generated VFDs lock appliance accounts and do not reuse imported SSH
  key material.
- Keep isolated virtual switches free of physical uplinks unless exposure is
  deliberately designed and reviewed.
- Retain a known-good VFD before reconfiguring an appliance.
- tinyPinger accepts IPv4 literals for diagnostics and invokes fixed command
  arguments rather than a shell.
- ISO packages retain their own Debian licenses. The repository's MIT license
  does not grant rights to redistribute a legacy third-party ISO.

See [`SECURITY.md`](SECURITY.md),
[`ProxyAppliance/MEDIA.md`](ProxyAppliance/MEDIA.md),
[`ProxyAppliance/RESEARCH.md`](ProxyAppliance/RESEARCH.md), and
[`CHANGELOG.md`](CHANGELOG.md) for more detail.

## License

ProxyLite's original configurator, appliance integration, build, and
tinyPinger source is MIT-licensed. Debian packages included in generated ISOs
retain their individual copyright and license terms. Legacy vendor media,
vendor VFD contents, and other third-party software are not covered by this
repository's MIT license; see [THIRD-PARTY.md](THIRD-PARTY.md).
