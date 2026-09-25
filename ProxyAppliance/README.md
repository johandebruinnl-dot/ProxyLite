# Proxy Appliance Configurator

Proxy Appliance Configurator is a local, dependency-free configuration and
deployment console for a diskless network proxy appliance. It replaces manual
XML editing with an intuitive browser UI, generates the appliance's native
1.44 MB `config.vfd`, and prepares or creates the appliance VM on four
hypervisor families.

The application supports:

- Proxy/NETMAP mode or direct Router mode
- DHCP or static IPv4 on the front/external adapter (`eth0`)
- Up to nine back/isolated networks (`eth1` through `eth9`)
- Gateway, masquerade range, and optional DHCP on each isolated network
- Optional routing between isolated vNICs
- Whole-IP one-to-one pinholes from a front-side address to an isolated VM
- Import of an existing VFD or XML configuration without copying credentials
- Editable JSON profiles, native VFD downloads, route commands, and deployment
  plans
- Direct local deployment to VMware Workstation and Hyper-V
- Key-based SSH deployment to Proxmox VE
- `govc`-based deployment to VMware ESXi/vCenter
- Downloadable offline deployment bundles for every target

The UI and API bind to `127.0.0.1` by default. Configuration data is processed
locally and is not uploaded.

## What is and is not included

The repository contains the configurator source, the complete ProxyLite Open
Appliance source, tinyPinger source, tests, documentation, build scripts, and
GitHub Actions workflows. Generated binaries and deployment-specific data
remain excluded from Git commits:

| File | Reason |
| --- | --- |
| `proxylite-appliance-amd64.iso` | This is reproducibly built from [`appliance/`](appliance/) and Debian `main` packages. It is published as a release artifact rather than committed binary history. |
| Legacy `hvproxy.iso` | This optional compatibility image is third-party appliance software, not MIT-licensed project source. The tested image is also about 104 MiB, above GitHub's 100 MiB regular-Git limit. |
| `config.vfd` | This is environment-specific configuration. The supplied original contained a reusable private key and password hashes. Generate a fresh VFD locally; this tool locks appliance accounts and omits imported SSH key material. |
| `ProxyApplianceConfigurator.exe` | This is a reproducible Windows build output rather than source. Publish it with its SHA-256 as a workflow artifact or GitHub Release asset instead of permanently growing Git history with every rebuild. |
| `tinypinger-live-amd64.iso` | This graphical diagnostic ISO is reproducibly built from [`../TinyPinger`](../TinyPinger). It is distributed through its build workflow or a tagged GitHub Release. |

See [MEDIA.md](MEDIA.md) for placement and provenance instructions. A private
builder may use `build-executable.ps1 -IncludeApplianceMedia`; public builds
publish the open ISO separately and always exclude the VFD and legacy ISO.

Manual Actions artifacts belong to a specific workflow run and can expire.
Permanent versioned downloads are created by pushing a `v*` tag, which runs the
combined release workflow. The VFD is never a public release asset because it
is generated for one network environment and can contain sensitive settings.

## Run the configurator

### Standalone Windows executable

Download `ProxyApplianceConfigurator.exe` and
`proxylite-appliance-amd64.iso` from a workflow artifact or release, place them
beside each other, and run the executable. It opens
<http://127.0.0.1:8787> and shows detected local hypervisors and networks.

The executable has no Python runtime dependency. Windows may show a reputation
warning for an unsigned community build; verify the published SHA-256 before
running it.

### From source

Python 3.10 or newer is required. From this directory:

```powershell
powershell -ExecutionPolicy Bypass -File .\start-configurator.ps1
```

On Linux or macOS:

```sh
./start-configurator.sh
```

Or on any platform:

```text
python configurator/server.py
```

If a browser does not open, visit <http://127.0.0.1:8787>. Configure the front
and back networks, validate the profile, save the editable JSON, and download
`config.vfd`. A two-network sample is available at
[examples/two-network-profile.json](examples/two-network-profile.json).

## Deploy an appliance VM

Open **Deploy appliance VM** in the configurator. Choose a target, enter one
hypervisor network for each configured appliance interface, and preview the
plan. NIC order is significant: the external network is always adapter zero,
followed by isolated networks in the same order shown in the profile.

Direct deployment requires typing `DEPLOY <VM name>`. The configurator refuses
to overwrite an existing VM directory or VM with the same identity. Previewing
a plan and downloading a bundle do not modify a hypervisor.

| Target | Local prerequisite | Deployment behavior |
| --- | --- | --- |
| VMware Workstation | Workstation 17 with `vmrun` | Creates a BIOS VMX with no disk, attaches ISO/VFD and ordered E1000 NICs, then starts it |
| Hyper-V | Hyper-V PowerShell module, elevated shell | Creates a Generation 1 VM with no VHD, attaches ISO/VFD and ordered switches, then starts it |
| Proxmox VE | `ssh` and `scp`, key-based root access | Uploads a private media directory and creates a SeaBIOS/e1000 VM with `qm`; the raw VFD is attached through a QEMU floppy argument |
| VMware ESXi/vCenter | VMware `govc` on `PATH` | Uploads media to a datastore, creates the VM and its CD/floppy/NIC devices, then powers it on |

Allocate at least 1 GB of RAM. A live VMware Workstation test of the legacy
reference image confirmed that 512 MB panics while its kernel unpacks the
initramfs; the configurator retains the conservative 1024 MB minimum for both
appliance choices.

Proxmox and ESXi deployment has been unit-tested and produces reviewable
scripts/bundles, but should first be used against a disposable lab host. The
Proxmox floppy attachment intentionally uses `qm set --args` because current
Proxmox VM configuration does not expose a first-class virtual floppy option.

### VMware Workstation

Use `nat`, `bridged`, or `hostonly` for the external adapter. Use a specific
VMnet (for example `VMnet1`) for each isolated network. A custom VMnet must
already exist in Workstation's Virtual Network Editor.

Generated files default to `%USERPROFILE%\Documents\ProxyApplianceVMs\<name>`.
The VM has no virtual hard disk: its state comes from the ISO and VFD.

### Hyper-V

Create the required external/private switches first. The deployment uses a
Generation 1 VM because the appliance consumes a virtual floppy and BIOS boot.
Run the configurator from an elevated process when deploying directly.

### Proxmox VE

Configure key-based SSH for the selected user, confirm that the named bridges
exist, and select ISO-capable storage accessible at
`/var/lib/vz/template/iso`. Preview the generated shell operations before the
first deployment. Assign an unused numeric VM ID.

### VMware ESXi or vCenter

Install `govc`, configure the endpoint, username, datastore, resource pool, and
port groups in the UI, then provide the password only for the direct run. The
password is placed in the child process environment and is not stored in the
profile or bundle. Prefer a scoped deployment account and valid TLS; use the
insecure certificate option only in a controlled lab.

## Choose Proxy mode or Router mode

The configurator now writes an explicit operating mode into both the JSON
profile and `config.vfd`. Existing profiles without this field remain in
**Proxy mode**, so the change is backward-compatible.

| | Proxy / NETMAP | Router / direct |
| --- | --- | --- |
| Production route | Alias CIDR via ProxyLite `eth0` | Real downstream CIDR via ProxyLite `eth0` |
| Packet addresses | Translated one-to-one | Unchanged |
| Masquerade field | Required for every network | Hidden and unused |
| Access-IP pinholes | Available | Disabled |
| Protected VM gateway | ProxyLite's matching `ethN` address | ProxyLite's matching `ethN` address |
| East-west routing | Optional | Optional |
| Networks behind a transit peer | Not used | Persistent static routes with interface, gateway, and metric |
| Forward access policy | Mode defaults | Open or restricted ordered allow/drop rules |
| Internet source NAT | NETMAP behavior | Optional per-source masquerade with preserved destinations |

For a simple routed example:

```mermaid
flowchart LR
    C["Production client<br/>10.20.0.50"] -->|"route 172.20.10.0/24<br/>via 10.20.0.25"| E0["ProxyLite eth0<br/>10.20.0.25/24"]
    E0 -->|"forward unchanged<br/>no NAT"| E1["ProxyLite eth1<br/>172.20.10.1/24"]
    E1 --> S1["Private virtual switch"]
    S1 --> V1["Protected VM<br/>172.20.10.40/24<br/>gateway 172.20.10.1"]
```

The private switch is still separate from production at Layer 2. The route
makes the real subnet reachable at Layer 3. Production clients can reach it
only when their router knows the route and firewall policy allows the traffic.
Return traffic works because the protected VM sends non-local destinations to
ProxyLite at `172.20.10.1`.

Router mode never performs NETMAP or access-IP DNAT/SNAT. It performs no source
NAT by default, but can optionally masquerade selected downstream source CIDRs
for Internet access after excluding preserved destinations such as a production
management LAN. Configure a static or reserved `eth0` address so upstream
routes have a stable next hop. If the existing production router cannot accept
routes for the real downstream CIDRs, use Proxy mode instead.

When a downstream network is behind a router or core rather than directly
attached, add a static route that selects the transit interface, peer gateway,
and metric. Duplicate the destination with a higher metric on another transit
for link-carrier failover. This does not detect a failed remote router while
the local link remains electrically up; use dynamic routing or external health
monitoring for that failure mode.

Restricted forwarding accepts established replies, then evaluates configured
allow/drop rules in order by direction/source/destination/protocol/port. For management
appliances, prefer exact `/32` host rules and preserve the controller LAN from
egress masquerade so syslog and flow exporters retain their real source IPs.

An importable example is available at
[`examples/router-profile.json`](examples/router-profile.json).

## How Proxy/NETMAP routing works

An isolated network is not another production VLAN. It is a private virtual
switch with no physical uplink. Attach exactly two kinds of interfaces to it:
the proxy's corresponding `ethN` adapter and the protected VM adapters that
belong to that subnet.

```mermaid
flowchart LR
    C["Production client<br/>10.20.0.50"] -->|"route 172.31.10.0/24<br/>via 10.20.0.25"| E0["Proxy eth0<br/>10.20.0.25/24"]
    E0 -->|"NETMAP<br/>172.31.10.40 becomes 172.20.10.40"| E1["Proxy eth1<br/>gateway 172.20.10.1/24"]
    E1 --> S1["Private virtual switch A"]
    S1 --> V1["Isolated VM<br/>172.20.10.40/24<br/>gateway 172.20.10.1"]
    E0 -->|"172.31.20.0/24 alias"| E2["Proxy eth2<br/>gateway 172.20.20.1/24"]
    E2 --> S2["Private virtual switch B"]
    S2 --> V2["Isolated VM<br/>172.20.20.60/24<br/>gateway 172.20.20.1"]
```

There are three different address concepts:

1. **Real isolated subnet:** the actual addresses configured on the protected
   VMs, such as `172.20.10.0/24`.
2. **Gateway IP:** an address owned by the proxy's isolated NIC, such as
   `172.20.10.1` on `eth1`. Every VM on that private switch uses it as its
   default gateway. When appliance DHCP is enabled, it supplies this gateway.
3. **Masquerade network:** a unique alias CIDR visible from the production
   side, such as `172.31.10.0/24`. Do not assign these addresses to the isolated
   VMs. An upstream route sends this CIDR to the proxy's `eth0` address, and the
   proxy translates each host number to the real subnet.

The host number remains the same: alias `172.31.10.40` maps to real VM
`172.20.10.40`. A production router therefore needs a route equivalent to
`172.31.10.0/24 via 10.20.0.25`. For a first test, the route can be installed
on only one client; for normal use, put it on the upstream router so every
authorized production client can find the alias network.

The open appliance keeps the interfaces in the root namespace and enforces the
selected mode with a dedicated forwarding chain:

| Component | Role |
| --- | --- |
| `eth0` | Front/external network managed by systemd-networkd |
| `eth1`-`eth9` | Back/isolated gateway interfaces managed by systemd-networkd |
| Forwarding policy | Accepts established traffic and front-to-back/back-to-front routing; drops isolated-to-isolated routing unless explicitly enabled |
| Masquerade mapping | `NETMAP` translation from an entire routed CIDR to the corresponding isolated CIDR |
| Access-IP pinhole | Adds an access IP to `eth0` and DNATs the entire IP to one isolated host |
| Direct Router mode | Forwards between `eth0` and each downstream interface without any NAT rules |

The optional legacy image implements its internal boundary with a `VLAB`
network namespace and veth pair. That implementation detail differs, but the
interface order, addressing, routes, NETMAP results, pinhole behavior, and
hypervisor topology remain compatible.

For example, `172.31.10.0/24 -> 172.20.10.0/24` makes
`172.31.10.40` reach isolated VM `172.20.10.40`. The front-side client or
upstream router needs a route for `172.31.10.0/24` through the appliance's
external IP. The configurator prints suitable Windows and Linux route commands.

A pinhole such as `10.10.0.80 -> 172.20.10.80` needs no extra client route when
the access address is on the external subnet. It is whole-IP translation, not
a TCP/UDP port forward. Restrict it with upstream firewall rules or ACLs.

### Adding multiple isolated networks

Every configurator row adds one appliance NIC and needs its own isolated
hypervisor switch or port group:

| Proxy NIC | Private switch | Real VM subnet / proxy gateway | Production-side alias |
| --- | --- | --- | --- |
| `eth1` | Isolated A | `172.20.10.0/24`, gateway `172.20.10.1` | `172.31.10.0/24` |
| `eth2` | Isolated B | `172.20.20.0/24`, gateway `172.20.20.1` | `172.31.20.0/24` |
| `eth3` | Isolated C | `172.20.30.0/24`, gateway `172.20.30.1` | `172.31.30.0/24` |

Keep the real and alias CIDRs unique and non-overlapping. NIC order must match
the configurator rows. Leave **Route between isolated vNICs** disabled when the
networks must stay separated; enable it only when VMs on different isolated
switches should exchange traffic through their real addresses.

Platform equivalents for an isolated switch are:

- VMware Workstation: a dedicated host-only/custom VMnet for each row. Disable
  VMware's own DHCP on a VMnet if appliance DHCP will serve it.
- Hyper-V: a Private vSwitch, or an Internal vSwitch when the Windows host must
  also join the subnet.
- Proxmox VE: a Linux bridge without a physical bridge port.
- ESXi: a port group on a virtual switch with no physical uplink.

## Validate an isolated network with tinyPinger

[tinyPinger](../TinyPinger/README.md) is the companion graphical Debian Live
test endpoint. It boots without a disk, logs in automatically, and starts a
full-screen console for address configuration, concurrent ping, traceroute,
and LLDP. It does not use or require a virtual floppy.

For the first isolated network in the example above, attach tinyPinger's only
NIC to **Isolated A**, the same virtual network used by ProxyLite `eth1`:

```mermaid
flowchart LR
    NAT["Production/NAT"] --- E0["ProxyLite eth0"]
    E0 --- E1["ProxyLite eth1<br/>172.20.10.1/24"]
    E1 --- VMNET["Isolated A / VMnet1<br/>no physical uplink"]
    VMNET --- TP["tinyPinger eth0<br/>172.20.10.40/24<br/>gateway 172.20.10.1"]
```

tinyPinger attempts DHCP first. On VMware Workstation, VMnet1 commonly has
VMware DHCP enabled. If ProxyLite DHCP is disabled, VMware may answer with a
lease such as `192.168.x.x`; that is expected DHCP behavior, not an address
chosen by tinyPinger. DHCP requests are Layer-2 broadcasts and any DHCP server
on the same VMnet can answer them.

Choose exactly one approach for each isolated network:

1. Enable DHCP for that isolated row in ProxyLite and disable the
   hypervisor-provided DHCP service on its private switch.
2. Use a dedicated private virtual network with no hypervisor DHCP service.
3. Configure tinyPinger manually. For this example use address
   `172.20.10.40`, prefix `24`, and gateway `172.20.10.1`.

Once the address is correct, select **Ping gateway**. Replies prove the
tinyPinger NIC, private switch, ProxyLite isolated NIC, and gateway address are
working. Add production or masquerade targets in separate ping panels to test
forwarding. Use traceroute to show where a routed path stops.

tinyPinger also advertises itself as an LLDP neighbor and displays received
LLDP details. LLDP is not routed; both endpoints must share the same Layer-2
segment. Hypervisors can consume or filter IEEE link-local LLDP frames, so an
empty neighbor list does not by itself prove an LLDP fault in the guest.

For VMware Workstation, build or download the tinyPinger ISO and run:

```powershell
.\TinyPinger\deploy-workstation.ps1 `
  -IsoPath .\TinyPinger\output\tinypinger-live-amd64.iso `
  -Network VMnet1 `
  -Name tinyPinger-lab
```

Run that command from the repository root. The generated VMX explicitly sets
`floppy0.present = "FALSE"` and disables floppy autodetection. For Hyper-V,
Proxmox, or ESXi, create a diskless 1-vCPU/1-GB VM, attach the ISO as bootable
CD/DVD media, and connect its single NIC to the relevant private vSwitch,
bridge, or port group.

To test multiple ProxyLite isolated networks, deploy one tinyPinger VM on each
private virtual network and give each endpoint an address from that row's real
subnet. Do not connect one tinyPinger NIC to several isolated networks; that
would undermine the separation the test is intended to verify.

## Reconfigure or recover

Configuration is applied at boot:

1. Export the current JSON profile and retain the last known-good VFD.
2. Power off the appliance VM.
3. Replace its virtual floppy with the newly generated `config.vfd`.
4. Confirm that NIC count and order still match the profile, then boot.

If startup fails, reattach the last known-good VFD and restore the earlier NIC
order. The open appliance treats the VFD as read-only and writes diagnostics to
the VM console and volatile systemd journal. A legacy image may write failure
data back to its VFD, so never keep only one copy of a legacy configuration.

The complete [backup and recovery runbook](BACKUP-AND-RECOVERY.md) documents
protected JSON/VFD exports, hashes, clean-host reconstruction, validation,
unsupported live-export expectations, and rollback across all hypervisors.

## Build the Windows executable

The build uses an isolated virtual environment under `.build`:

```powershell
powershell -ExecutionPolicy Bypass -File .\build-executable.ps1
```

Output is written to `dist` and excluded from Git. The normal Windows build does
not embed an ISO. `-IncludeApplianceMedia` creates a private single-folder build
from either the open or legacy ISO found locally. Public releases publish the
open ISO as a separate checksum-protected asset.

## Build the open appliance ISO

On a Debian `bookworm` build host:

```sh
cd appliance
sudo apt-get update
sudo apt-get install -y live-build xorriso isolinux syslinux-common \
  grub-efi-amd64-bin grub-pc-bin squashfs-tools
sudo ./build.sh
```

The output directory contains the hybrid BIOS/UEFI ISO, SHA-256 file, exact
Debian package manifest, license-file manifest, and appliance source archive.
The **Build open appliance ISO** workflow runs the same build in a clean Debian
container. A `v*` tag publishes both the ISO and Windows configurator while
preserving all four hypervisor deployment adapters.

## Test

From the repository root:

```text
python -m unittest discover -s ProxyAppliance/tests -v
node --check ProxyAppliance/configurator/static/app.js
```

## Security, limits, and licensing

- IPv4 only; imported IPv6 entries are not carried into generated profiles.
- Pinholes map an entire IP because the native settings-v2 `map` element has no
  protocol or port fields.
- Changes require a reboot; this is a deployment configurator, not a persistent
  in-guest agent.
- Keep isolated switches private and apply production firewall policy outside
  the appliance.
- Do not expose the configurator's HTTP listener to an untrusted network.

The configurator and ProxyLite appliance integration source are MIT-licensed
under [LICENSE-CONFIGURATOR.txt](LICENSE-CONFIGURATOR.txt). Debian packages in
the built ISO retain their individual licenses. The MIT license does not cover
legacy third-party appliance media. See [SECURITY.md](../SECURITY.md) for reporting and
operational boundaries, [RESEARCH.md](RESEARCH.md) for the inspected boot
behavior and vendor references, and [CHANGELOG.md](../CHANGELOG.md) for release
history.
