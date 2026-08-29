# Proxy Appliance Lite

[![CI](https://github.com/johandebruinnl-dot/ProxyLite/actions/workflows/ci.yml/badge.svg)](https://github.com/johandebruinnl-dot/ProxyLite/actions/workflows/ci.yml)

Proxy Appliance Lite is a local configuration and deployment application for a
diskless Linux network proxy appliance. It is **not** the proxy operating system
itself. The application replaces hand-edited appliance XML with a browser-based
network configurator, creates the native virtual-floppy configuration consumed
at boot, and prepares or deploys the appliance VM on common hypervisors.

The repository now includes the complete source and reproducible build for the
**ProxyLite Open Appliance**. It follows the proven virtual-lab proxy model:
one production-facing interface, up to nine isolated interfaces, routed
masquerade networks, and optional static IP mappings. A legacy third-party ISO
can still be selected explicitly, but it is no longer required.

The repository also contains **tinyPinger Live CD**, a graphical Debian Live
test endpoint for the protected side of ProxyLite. It boots without a disk,
tries DHCP, supports validated manual IPv4 configuration, and runs several
independent ping panels at once.

## What the application does

- Runs a local web console on `http://127.0.0.1:8787` and keeps configuration
  processing on the computer where it is launched.
- Configures DHCP or static IPv4 on the front/production adapter, always
  appliance interface `eth0`.
- Configures one to nine isolated networks on `eth1` through `eth9`, including
  each proxy gateway, prefix, optional DHCP pool, and DNS servers.
- Derives sensible DHCP defaults from the gateway and prefix and updates the
  live topology example as networks are added.
- Configures a same-size masquerade CIDR for each isolated subnet. The
  appliance uses one-to-one Linux `NETMAP` translation, preserving the host
  portion of every address.
- Optionally permits routing among isolated interfaces. They remain separated
  when that option is disabled.
- Creates whole-IP pinholes from unused production-side addresses to selected
  isolated VMs. These are IP mappings, not TCP/UDP port forwards.
- Validates overlapping networks, invalid DHCP pools, gateway conflicts,
  masquerade-prefix mismatches, and pinholes outside their selected subnet.
- Imports an existing appliance VFD or settings XML for its network settings
  without copying embedded private keys or password hashes.
- Saves editable JSON profiles and exports native `config.vfd` images: appliance
  settings-v2 XML padded to exactly 1,474,560 bytes.
- Displays the Windows and Linux routes required to reach each masquerade
  network from production.
- Produces reviewable deployment plans and portable deployment bundles, or
  creates the appliance VM directly after an explicit confirmation phrase.

The application does not install an agent inside the appliance. The appliance
reads the VFD at boot, so a configuration change is applied by replacing the
virtual floppy and rebooting the VM.

## Network model

```mermaid
flowchart LR
    C["Production client<br/>10.20.0.50"] -->|"route 172.31.10.0/24<br/>via 10.20.0.25"| E0["Proxy eth0<br/>10.20.0.25/24"]
    E0 -->|"NETMAP<br/>172.31.10.40 → 172.20.10.40"| E1["Proxy eth1<br/>172.20.10.1/24"]
    E1 --> S1["Private virtual switch A"]
    S1 --> V1["Protected VM<br/>172.20.10.40/24<br/>gateway 172.20.10.1"]
    E0 -->|"NETMAP<br/>172.31.20.60 → 172.20.20.60"| E2["Proxy eth2<br/>172.20.20.1/24"]
    E2 --> S2["Private virtual switch B"]
    S2 --> V2["Protected VM<br/>172.20.20.60/24<br/>gateway 172.20.20.1"]
```

Each isolated row needs a different private virtual switch or port group. The
protected VM uses the proxy's isolated address as its default gateway. The
masquerade address is an alias visible from production and is never assigned to
the protected VM. For example, production address `172.31.10.40` maps to real
isolated address `172.20.10.40`.

See the [complete configuration and routing guide](ProxyAppliance/README.md) for
multiple-network examples and platform-specific virtual-switch instructions.

## Supported deployment targets

| Target | How the configurator deploys it | Prerequisite |
| --- | --- | --- |
| VMware Workstation | Creates a diskless BIOS VMX, attaches the ISO and VFD, adds ordered E1000 adapters, and starts it with `vmrun` | VMware Workstation 17 with `vmrun` |
| Microsoft Hyper-V | Creates a diskless Generation 1 VM, attaches the ISO/VFD, connects ordered vSwitches, and starts it | Windows Pro/Enterprise Hyper-V, elevated process |
| Proxmox VE | Uploads a private deployment directory and creates a SeaBIOS/e1000 VM with `qm` | Key-based SSH and `scp` |
| VMware ESXi/vCenter | Uploads media to a datastore and creates BIOS, CD, floppy, and E1000 devices with `govc` | `govc` and a scoped deployment account |

Allocate at least 1 GB RAM. The open-source ISO was tested end to end on VMware
Workstation 17: its BIOS menu automatically selected the appliance after three
seconds, 1024 MB booted successfully, the generated VFD configured `eth0` and
`eth1`, the firewall/NETMAP service reached its ready state, `eth0` obtained a
VMware NAT lease, and the appliance responded to ICMP on that address. A 512 MB
VM failed while unpacking the initramfs. That smoke test did not include a
second protected VM behind `eth1`. [tinyPinger](TinyPinger/README.md) is now the
purpose-built protected test VM; its own VMware smoke-test result is recorded
separately after its ISO workflow completes. The Proxmox and ESXi adapters have
automated tests and generate reviewable scripts, but should first be exercised
against a disposable lab host.

The configurator refuses to overwrite an existing VM or deployment directory.
Previewing a deployment or downloading its bundle does not modify a hypervisor.

## Quick start

### Windows executable

Download `ProxyApplianceConfigurator.exe` and
`proxylite-appliance-amd64.iso` from the same GitHub Release, place them in the
same directory, and run the executable. It opens the local console
automatically.

The executable is unsigned, so Windows may display a reputation warning. Check
the release SHA-256 before running it.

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

Build or place `proxylite-appliance-amd64.iso` in `ProxyAppliance`, or select
its full path on the deployment page. A sample profile is available at
[`ProxyAppliance/examples/two-network-profile.json`](ProxyAppliance/examples/two-network-profile.json).

## Source files versus release artifacts

| File | Local size | Why it is excluded | Correct distribution method |
| --- | ---: | --- | --- |
| `proxylite-appliance-amd64.iso` | build dependent | It is a reproducible binary assembled from the appliance source and Debian `main` packages. Keeping rebuilt ISO bytes out of Git avoids permanent binary history. | The tag workflow builds it and publishes it as a GitHub Release asset with checksums, package manifest, and source archive. |
| `tinypinger-live-amd64.iso` | build dependent | It is a reproducible graphical Debian Live test endpoint, assembled entirely from this repository and Debian `main`. | The tinyPinger workflow and tagged release build it with checksums, package manifest, and source archive. |
| Legacy `hvproxy.iso` | about 104 MiB | It contains third-party appliance software whose redistribution rights are not granted by this project's MIT license. It also exceeds GitHub's 100 MiB regular-Git file limit. | Optional compatibility media only; obtain it through a licensed source and keep it private. |
| `config.vfd` | exactly 1.44 MB | A VFD is deployment-specific configuration. The supplied original was found to contain a reusable RSA private key and password hashes, so publishing it would clone credentials. | Generate a fresh VFD locally for each environment. Generated images lock local accounts and omit imported SSH key material. |
| `ProxyApplianceConfigurator.exe` | about 9.5 MiB | It is a generated, Windows-specific binary. Committing rebuilt binaries makes every build permanently enlarge Git history and provides no useful source diff. | Build it with GitHub Actions and attach the EXE plus `SHA256SUMS.txt` to a GitHub Release. |

The manual workflows build the Windows configurator, open appliance, and
tinyPinger independently. Pushing a `v*` tag runs the combined release workflow,
which builds all three on clean operating-system runners and publishes
immutable release assets. The Windows executable never embeds an ISO or VFD.

For a private single-folder build, the executable build script supports
`-IncludeApplianceMedia`. Public releases keep the EXE and open ISO as separate
verifiable assets. See [the media and provenance guide](ProxyAppliance/MEDIA.md).

## Build and test

Build the standalone Windows executable:

```powershell
cd ProxyAppliance
powershell -ExecutionPolicy Bypass -File .\build-executable.ps1
```

Run the test suite and JavaScript syntax check from the repository root:

```powershell
python -m unittest discover -s ProxyAppliance/tests -v
node --check ProxyAppliance/configurator/static/app.js
```

Build the open appliance on Debian or with the **Build open appliance ISO**
workflow:

```sh
cd ProxyAppliance/appliance
sudo apt-get install -y live-build xorriso isolinux syslinux-common \
  grub-efi-amd64-bin grub-pc-bin squashfs-tools
sudo ./build.sh
```

Build and test tinyPinger the same way, or run the **Build tinyPinger ISO**
workflow:

```sh
cd TinyPinger
python3 -m unittest discover -s tests -v
sudo ./build.sh
```

## Security and scope

- IPv4 only.
- The HTTP service binds to localhost by default; do not expose it to an
  untrusted network.
- Appliance accounts in newly generated VFDs are locked by default.
- Pinholes translate an entire IP. Enforce protocol and port restrictions with
  production firewall rules or ACLs.
- Keep every isolated switch free of physical uplinks unless its exposure has
  been deliberately designed and reviewed.
- Retain the previous known-good VFD before changing a deployed appliance.

See [SECURITY.md](SECURITY.md), [research and compatibility notes](ProxyAppliance/RESEARCH.md),
and [the changelog](CHANGELOG.md) for further detail.

## License

The configurator and ProxyLite appliance integration code are MIT-licensed.
Debian packages inside the built ISO retain their individual licenses and
copyright notices. The project license does not cover a legacy `hvproxy.iso`,
a vendor-supplied `config.vfd`, Veeam software, or other third-party media. See
[ProxyAppliance/LICENSE-CONFIGURATOR.txt](ProxyAppliance/LICENSE-CONFIGURATOR.txt).
