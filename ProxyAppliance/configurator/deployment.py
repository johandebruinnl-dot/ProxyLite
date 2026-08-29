"""Safe deployment planning and execution for supported hypervisors."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

from .proxy_config import build_config_image, validate_profile


APPLIANCE_ISO_NAME = "proxylite-appliance.iso"
APPLIANCE_ISO_CANDIDATES = ("proxylite-appliance-amd64.iso", APPLIANCE_ISO_NAME)


class DeploymentError(RuntimeError):
    def __init__(self, errors: list[str], details: list[str] | None = None):
        self.errors = errors
        self.details = details or []
        super().__init__("; ".join(errors))


def application_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def _candidate_paths(filename: str) -> list[Path]:
    roots = [
        application_root(),
        Path.cwd(),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "VMware" / "VMware Workstation",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "VMware" / "VMware Workstation",
    ]
    return [root / filename for root in roots]


def find_executable(name: str, extra: list[Path] | None = None) -> Path | None:
    located = shutil.which(name)
    if located:
        return Path(located).resolve()
    for candidate in [*(extra or []), *_candidate_paths(name)]:
        if candidate.is_file():
            return candidate.resolve()
    return None


def find_iso(explicit: str | None = None) -> Path:
    candidates = [Path(explicit).expanduser()] if explicit else []
    for root in (application_root(), Path.cwd()):
        candidates.extend(root / name for name in APPLIANCE_ISO_CANDIDATES)
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_file() and resolved.suffix.lower() == ".iso":
            return resolved
    raise DeploymentError(["ProxyLite appliance ISO was not found. Put proxylite-appliance-amd64.iso next to the configurator executable or select its full path."])


def _run(command: list[str], *, env: dict[str, str] | None = None, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DeploymentError([f"Could not run {Path(command[0]).name}: {exc}."]) from exc
    if result.returncode != 0:
        details = [line for line in (result.stdout + "\n" + result.stderr).splitlines() if line.strip()]
        raise DeploymentError([f"{Path(command[0]).name} exited with code {result.returncode}."], details[-30:])
    return result


def _powershell_json(script: str) -> Any:
    executable = find_executable("powershell.exe") or find_executable("pwsh.exe")
    if not executable:
        return None
    try:
        output = _run([str(executable), "-NoProfile", "-NonInteractive", "-Command", script], timeout=15).stdout.strip()
        return json.loads(output) if output else None
    except (DeploymentError, json.JSONDecodeError):
        return None


def detect_capabilities() -> dict[str, Any]:
    vmrun = find_executable("vmrun.exe")
    vmware = find_executable("vmware.exe")
    ovftool = find_executable("ovftool.exe", [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "VMware" / "VMware Workstation" / "OVFTool" / "ovftool.exe"
    ])
    govc = find_executable("govc.exe") or find_executable("govc")
    ssh = find_executable("ssh.exe") or find_executable("ssh")
    scp = find_executable("scp.exe") or find_executable("scp")

    vmnets: list[dict[str, Any]] = []
    if os.name == "nt":
        value = _powershell_json(
            "Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | "
            "Where-Object {$_.InterfaceAlias -match 'VMware.*VMnet'} | "
            "Select-Object InterfaceAlias,IPAddress,PrefixLength | ConvertTo-Json -Compress"
        )
        if isinstance(value, dict):
            value = [value]
        for item in value or []:
            match = re.search(r"(VMnet\d+)", str(item.get("InterfaceAlias", "")), re.IGNORECASE)
            if match:
                vmnets.append({
                    "name": match.group(1),
                    "hostIp": item.get("IPAddress", ""),
                    "prefix": item.get("PrefixLength", ""),
                })
    vmnets.sort(key=lambda item: int(re.search(r"\d+", item["name"]).group()))

    hyperv = False
    hyperv_switches: list[str] = []
    if os.name == "nt":
        value = _powershell_json(
            "$available=[bool](Get-Command New-VM -ErrorAction SilentlyContinue); "
            "$switches=@(); if($available){$switches=@(Get-VMSwitch -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name)}; "
            "[pscustomobject]@{available=$available;switches=$switches} | ConvertTo-Json -Compress"
        )
        if isinstance(value, dict):
            hyperv = bool(value.get("available"))
            switches = value.get("switches", [])
            hyperv_switches = [switches] if isinstance(switches, str) else list(switches or [])

    iso = None
    try:
        iso = str(find_iso())
    except DeploymentError:
        pass
    return {
        "platform": sys.platform,
        "isoPath": iso,
        "workstation": {
            "available": bool(vmrun and vmware),
            "vmrun": str(vmrun) if vmrun else None,
            "vmware": str(vmware) if vmware else None,
            "ovftool": str(ovftool) if ovftool else None,
            "networks": vmnets,
        },
        "hyperv": {"available": hyperv, "switches": hyperv_switches},
        "proxmox": {"available": bool(ssh and scp), "ssh": str(ssh) if ssh else None, "scp": str(scp) if scp else None},
        "esxi": {"available": bool(govc), "govc": str(govc) if govc else None},
    }


def _vm_name(value: Any) -> str:
    name = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,63}", name):
        raise DeploymentError(["VM name must be 1-64 letters, numbers, spaces, dots, underscores, or hyphens."])
    return name


def _network_name(value: Any, label: str) -> str:
    name = str(value or "").strip()
    if not name or len(name) > 128 or any(char in name for char in "\r\n\0"):
        raise DeploymentError([f"{label} is invalid."])
    return name


def _simple_remote(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.:@/-]+", text):
        raise DeploymentError([f"{label} contains unsupported characters."])
    return text


def _ps_quote(value: str) -> str:
    if any(char in value for char in "\r\n\0"):
        raise DeploymentError(["A deployment value contains a line break or NUL character."])
    return "'" + value.replace("'", "''") + "'"


def _sh_quote(value: str) -> str:
    if any(char in value for char in "\r\n\0"):
        raise DeploymentError(["A deployment value contains a line break or NUL character."])
    return "'" + value.replace("'", "'\"'\"'") + "'"


def _memory(value: Any) -> int:
    try:
        memory = int(value or 1024)
    except (TypeError, ValueError) as exc:
        raise DeploymentError(["Memory must be a number of MB."]) from exc
    if not 1024 <= memory <= 4096:
        raise DeploymentError(["Memory must be between 1024 and 4096 MB. The appliance kernel panics while unpacking its initramfs with 512 MB."])
    return memory


def _isolated_targets(profile: dict[str, Any], deployment: dict[str, Any], key: str) -> list[str]:
    values = deployment.get(key, [])
    if not isinstance(values, list):
        raise DeploymentError([f"{key} must be a list."])
    expected = len(profile["isolatedNetworks"])
    if len(values) != expected:
        raise DeploymentError([f"Configure exactly {expected} isolated hypervisor network(s), one for each isolated appliance vNIC."])
    return [_network_name(value, f"Isolated network {index + 1}") for index, value in enumerate(values)]


def _base_plan(profile: dict[str, Any], deployment: dict[str, Any], iso_path: str | None) -> tuple[dict[str, Any], str, int, Path]:
    normalized = validate_profile(profile)["profile"]
    name = _vm_name(deployment.get("name"))
    memory = _memory(deployment.get("memoryMb", 1024))
    iso = find_iso(iso_path or deployment.get("isoPath"))
    return normalized, name, memory, iso


def workstation_vmx(profile: dict[str, Any], deployment: dict[str, Any]) -> str:
    name = _vm_name(deployment.get("name"))
    memory = _memory(deployment.get("memoryMb", 1024))
    external = _network_name(deployment.get("externalNetwork", "nat"), "External VMware network")
    isolated = _isolated_targets(profile, deployment, "isolatedNetworks")

    lines = [
        '.encoding = "windows-1252"',
        'config.version = "8"',
        'virtualHW.version = "19"',
        f'displayName = "{name}"',
        'guestOS = "otherlinux-64"',
        'firmware = "bios"',
        f'memsize = "{memory}"',
        'numvcpus = "1"',
        'floppy0.present = "TRUE"',
        'floppy0.fileType = "file"',
        'floppy0.fileName = "config.vfd"',
        'floppy0.startConnected = "TRUE"',
        'ide1:0.present = "TRUE"',
        'ide1:0.deviceType = "cdrom-image"',
        f'ide1:0.fileName = "{APPLIANCE_ISO_NAME}"',
        'ide1:0.startConnected = "TRUE"',
        'bios.bootOrder = "cdrom,floppy"',
        'bios.bootDelay = "2000"',
        'usb.present = "FALSE"',
        'sound.present = "FALSE"',
        'serial0.present = "FALSE"',
        'parallel0.present = "FALSE"',
    ]

    def add_nic(index: int, network: str) -> None:
        lines.extend([
            f'ethernet{index}.present = "TRUE"',
            f'ethernet{index}.virtualDev = "e1000"',
            f'ethernet{index}.addressType = "generated"',
            f'ethernet{index}.startConnected = "TRUE"',
        ])
        lowered = network.lower()
        if lowered in {"nat", "bridged", "hostonly"}:
            lines.append(f'ethernet{index}.connectionType = "{lowered}"')
        elif re.fullmatch(r"VMnet\d+", network, re.IGNORECASE):
            lines.append(f'ethernet{index}.connectionType = "custom"')
            lines.append(f'ethernet{index}.vnet = "{network}"')
        else:
            raise DeploymentError([f"VMware network '{network}' must be nat, bridged, hostonly, or VMnet<number>."])

    add_nic(0, external)
    for index, network in enumerate(isolated, 1):
        add_nic(index, network)
    return "\n".join(lines) + "\n"


def hyperv_script(profile: dict[str, Any], deployment: dict[str, Any], media_dir: str = ".") -> str:
    name = _vm_name(deployment.get("name"))
    memory = _memory(deployment.get("memoryMb", 1024))
    external = _network_name(deployment.get("externalNetwork"), "External Hyper-V switch")
    isolated = _isolated_targets(profile, deployment, "isolatedNetworks")
    root = str(deployment.get("outputDirectory") or media_dir)
    iso = str(Path(media_dir) / APPLIANCE_ISO_NAME)
    vfd = str(Path(media_dir) / "config.vfd")
    additions = "\n".join(
        f"Add-VMNetworkAdapter -VMName $vmName -SwitchName {_ps_quote(network)} -Name {_ps_quote(f'eth{index} - isolated')}"
        for index, network in enumerate(isolated, 1)
    )
    return f"""[CmdletBinding()]
param([switch]$NoStart)
$ErrorActionPreference = 'Stop'
$vmName = {_ps_quote(name)}
$vmRoot = {_ps_quote(root)}
$isoPath = {_ps_quote(iso)}
$vfdPath = {_ps_quote(vfd)}
if (-not (Get-Command New-VM -ErrorAction SilentlyContinue)) {{ throw 'Hyper-V PowerShell module is not available.' }}
if (Get-VM -Name $vmName -ErrorAction SilentlyContinue) {{ throw "VM '$vmName' already exists; refusing to overwrite it." }}
foreach ($path in @($isoPath, $vfdPath)) {{ if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {{ throw "Required media not found: $path" }} }}
foreach ($switch in @({_ps_quote(external)}, {', '.join(_ps_quote(item) for item in isolated)})) {{ if (-not (Get-VMSwitch -Name $switch -ErrorAction SilentlyContinue)) {{ throw "Hyper-V switch not found: $switch" }} }}
New-VM -Name $vmName -Generation 1 -MemoryStartupBytes {memory}MB -NoVHD -BootDevice CD -Path $vmRoot -SwitchName {_ps_quote(external)} | Out-Null
Set-VMProcessor -VMName $vmName -Count 1
Get-VMNetworkAdapter -VMName $vmName | Select-Object -First 1 | Rename-VMNetworkAdapter -NewName 'eth0 - external'
Set-VMDvdDrive -VMName $vmName -Path $isoPath
Set-VMFloppyDiskDrive -VMName $vmName -Path $vfdPath
Set-VMBios -VMName $vmName -StartupOrder CD,Floppy,IDE,LegacyNetworkAdapter
{additions}
if (-not $NoStart) {{ Start-VM -Name $vmName | Out-Null }}
Get-VM -Name $vmName | Select-Object Name,State,Generation,MemoryStartup | ConvertTo-Json -Compress
"""


def proxmox_script(profile: dict[str, Any], deployment: dict[str, Any]) -> str:
    name = _vm_name(deployment.get("name"))
    memory = _memory(deployment.get("memoryMb", 1024))
    try:
        vmid = int(deployment.get("vmid"))
        if not 100 <= vmid <= 999_999_999:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise DeploymentError(["Proxmox VMID must be an integer of 100 or greater."]) from exc
    external = _simple_remote(deployment.get("externalNetwork", "vmbr0"), "External Proxmox bridge")
    isolated = [_simple_remote(value, f"Isolated Proxmox bridge {index + 1}") for index, value in enumerate(_isolated_targets(profile, deployment, "isolatedNetworks"))]
    iso_storage = _simple_remote(deployment.get("isoStorage", "local"), "Proxmox ISO storage")
    if iso_storage != "local":
        raise DeploymentError(["Automated Proxmox deployment currently requires the directory-backed 'local' ISO storage."])
    net_args = [f"--net0 {_sh_quote(f'e1000,bridge={external}')}" ]
    net_args.extend(f"--net{index} {_sh_quote(f'e1000,bridge={bridge}')}" for index, bridge in enumerate(isolated, 1))
    slug = re.sub(r"[^A-Za-z0-9_.-]", "-", name)
    iso_name = f"{slug}-{vmid}-proxylite-appliance.iso"
    vfd_path = f"/var/lib/vz/images/{vmid}/config.vfd"
    return f"""#!/bin/sh
set -eu
VMID={vmid}
VM_NAME={_sh_quote(name)}
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ISO_DEST={_sh_quote('/var/lib/vz/template/iso/' + iso_name)}
VFD_DEST={_sh_quote(vfd_path)}
if qm status "$VMID" >/dev/null 2>&1; then echo "VMID $VMID already exists; refusing to overwrite it." >&2; exit 1; fi
test -f "$SCRIPT_DIR/{APPLIANCE_ISO_NAME}"
test -f "$SCRIPT_DIR/config.vfd"
mkdir -p /var/lib/vz/template/iso "/var/lib/vz/images/$VMID"
install -m 0644 "$SCRIPT_DIR/{APPLIANCE_ISO_NAME}" "$ISO_DEST"
install -m 0644 "$SCRIPT_DIR/config.vfd" "$VFD_DEST"
qm create "$VMID" --name "$VM_NAME" --memory {memory} --cores 1 --ostype l26 --bios seabios {' '.join(net_args)}
qm set "$VMID" --ide2 {_sh_quote('local:iso/' + iso_name + ',media=cdrom')}
qm set "$VMID" --args "-drive file=$VFD_DEST,if=floppy,format=raw,readonly=on"
qm set "$VMID" --boot {_sh_quote('order=ide2')}
qm start "$VMID"
qm status "$VMID"
"""


def esxi_commands(profile: dict[str, Any], deployment: dict[str, Any]) -> list[list[str]]:
    name = _vm_name(deployment.get("name"))
    memory = _memory(deployment.get("memoryMb", 1024))
    external = _network_name(deployment.get("externalNetwork"), "External ESXi port group")
    isolated = _isolated_targets(profile, deployment, "isolatedNetworks")
    datastore = _network_name(deployment.get("datastore"), "ESXi datastore")
    remote_dir = re.sub(r"[^A-Za-z0-9_.-]", "-", name)
    commands = [
        ["datastore.mkdir", "-p", "-ds", datastore, remote_dir],
        ["datastore.upload", "-ds", datastore, APPLIANCE_ISO_NAME, f"{remote_dir}/{APPLIANCE_ISO_NAME}"],
        ["datastore.upload", "-ds", datastore, "config.vfd", f"{remote_dir}/config.vfd"],
        ["vm.create", "-on=false", f"-m={memory}", "-c=1", "-g=otherLinux64Guest", "-firmware=bios", f"-ds={datastore}", f"-net={external}", "-net.adapter=e1000", name],
    ]
    for network in isolated:
        commands.append(["vm.network.add", f"-net={network}", "-net.adapter=e1000", f"-vm={name}"])
    commands.extend([
        ["device.cdrom.add", f"-vm={name}"],
        ["device.cdrom.insert", f"-vm={name}", f"-ds={datastore}", f"{remote_dir}/{APPLIANCE_ISO_NAME}"],
        ["device.floppy.add", f"-vm={name}"],
        ["device.floppy.insert", f"-vm={name}", f"-ds={datastore}", f"{remote_dir}/config.vfd"],
        ["device.boot", f"-vm={name}", "-order=cdrom,floppy,ethernet"],
        ["vm.power", "-on", name],
        ["vm.info", name],
    ])
    return commands


def esxi_script(profile: dict[str, Any], deployment: dict[str, Any]) -> str:
    endpoint = str(deployment.get("host") or "esxi.example.com").strip()
    username = str(deployment.get("username") or "root").strip()
    datastore = str(deployment.get("datastore") or "datastore1").strip()
    lines = [
        "[CmdletBinding()]",
        "param([Parameter(Mandatory=$true)][string]$Password)",
        "$ErrorActionPreference = 'Stop'",
        f"$env:GOVC_URL = {_ps_quote(endpoint)}",
        f"$env:GOVC_USERNAME = {_ps_quote(username)}",
        "$env:GOVC_PASSWORD = $Password",
        f"$env:GOVC_INSECURE = {_ps_quote('1' if deployment.get('insecure') else '0')}",
        f"$env:GOVC_DATASTORE = {_ps_quote(datastore)}",
        "$govc = (Get-Command govc -ErrorAction Stop).Source",
        "$here = Split-Path -Parent $MyInvocation.MyCommand.Path",
        "Push-Location $here",
        "try {",
    ]
    name = _vm_name(deployment.get("name"))
    lines.append(f"  & $govc vm.info {_ps_quote(name)} 2>$null; if ($LASTEXITCODE -eq 0) {{ throw 'VM already exists; refusing to overwrite it.' }}")
    for command in esxi_commands(profile, deployment):
        lines.append("  & $govc " + " ".join(_ps_quote(value) for value in command))
        lines.append("  if ($LASTEXITCODE -ne 0) { throw 'govc deployment command failed.' }")
    lines.extend(["} finally {", "  Pop-Location", "  Remove-Item Env:GOVC_PASSWORD -ErrorAction SilentlyContinue", "}"])
    return "\n".join(lines) + "\n"


def deployment_plan(profile: dict[str, Any], deployment: dict[str, Any], iso_path: str | None = None) -> dict[str, Any]:
    if not isinstance(deployment, dict):
        raise DeploymentError(["Deployment settings must be an object."])
    profile, name, memory, iso = _base_plan(profile, deployment, iso_path)
    target = str(deployment.get("target") or "").lower()
    if target not in {"workstation", "hyperv", "proxmox", "esxi"}:
        raise DeploymentError(["Deployment target must be workstation, hyperv, proxmox, or esxi."])
    external = _network_name(deployment.get("externalNetwork"), "External network")
    isolated_key = "isolatedNetworks"
    isolated = _isolated_targets(profile, deployment, isolated_key)
    warnings: list[str] = []
    if target in {"proxmox", "esxi"}:
        warnings.append("Remote credentials are used only for this deployment and are not written into the profile or bundle.")
    if target == "proxmox":
        proxmox_script(profile, deployment)
        warnings.append("Proxmox floppy attachment uses QEMU's explicit -drive argument because qm has no first-class floppy option.")
    elif target == "esxi":
        esxi_commands(profile, deployment)
    elif target == "workstation":
        workstation_vmx(profile, deployment)
    else:
        hyperv_script(profile, deployment)
    actions = [
        f"Create a BIOS VM named {name} with 1 vCPU and {memory} MB RAM.",
        f"Attach external adapter eth0 to {external}.",
        *[f"Attach eth{index} to {network}." for index, network in enumerate(isolated, 1)],
        f"Attach {iso.name} as boot CD and generated config.vfd as virtual floppy.",
        "Start the VM and leave the deployment artifacts intact for audit and recovery.",
    ]
    return {
        "target": target,
        "name": name,
        "memoryMb": memory,
        "isoPath": str(iso),
        "actions": actions,
        "warnings": warnings,
        "rollback": rollback_instructions(target, name, deployment),
    }


def rollback_instructions(target: str, name: str, deployment: dict[str, Any]) -> list[str]:
    if target == "workstation":
        return ["Stop the VM with vmrun or Workstation, remove it from the library, then delete its deployment directory if no longer needed."]
    if target == "hyperv":
        return [f"Stop-VM -Name {_ps_quote(name)}", f"Remove-VM -Name {_ps_quote(name)} (run separately and confirm when ready)"]
    if target == "proxmox":
        vmid = deployment.get("vmid", "<VMID>")
        return [f"qm stop {vmid}", f"qm destroy {vmid} --purge 1 (run separately and confirm when ready)"]
    return [f"govc vm.power -off {_ps_quote(name)}", f"govc vm.destroy {_ps_quote(name)} (run separately and confirm when ready)"]


def _write_media(directory: Path, profile: dict[str, Any], iso: Path) -> None:
    directory.mkdir(parents=True, exist_ok=False)
    shutil.copy2(iso, directory / APPLIANCE_ISO_NAME)
    (directory / "config.vfd").write_bytes(build_config_image(profile))


def _output_directory(deployment: dict[str, Any], name: str) -> Path:
    base = Path(str(deployment.get("outputDirectory") or (Path.home() / "Documents" / "ProxyApplianceVMs"))).expanduser().resolve()
    return base / name


def create_bundle(profile: dict[str, Any], deployment: dict[str, Any], iso_path: str | None = None) -> tuple[bytes, str]:
    profile, name, _, iso = _base_plan(profile, deployment, iso_path)
    target = str(deployment.get("target") or "").lower()
    deployment_plan(profile, deployment, str(iso))
    with tempfile.TemporaryDirectory(prefix="proxy-appliance-bundle-") as temp:
        root = Path(temp) / name
        _write_media(root, profile, iso)
        if target == "workstation":
            (root / f"{name}.vmx").write_text(workstation_vmx(profile, deployment), encoding="utf-8")
        elif target == "hyperv":
            bundle_settings = dict(deployment)
            bundle_settings.pop("outputDirectory", None)
            (root / "deploy-hyperv.ps1").write_text(hyperv_script(profile, bundle_settings, "."), encoding="utf-8")
        elif target == "proxmox":
            (root / "deploy-proxmox.sh").write_text(proxmox_script(profile, deployment), encoding="utf-8", newline="\n")
        elif target == "esxi":
            (root / "deploy-esxi.ps1").write_text(esxi_script(profile, deployment), encoding="utf-8")
        else:
            raise DeploymentError(["Unsupported deployment target."])
        (root / "deployment-plan.json").write_text(json.dumps(deployment_plan(profile, deployment, str(iso)), indent=2), encoding="utf-8")
        archive = Path(temp) / f"{name}-{target}.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
            for path in root.rglob("*"):
                if path.is_file():
                    bundle.write(path, Path(name) / path.relative_to(root))
        return archive.read_bytes(), archive.name


def deploy_workstation(profile: dict[str, Any], deployment: dict[str, Any], iso: Path) -> dict[str, Any]:
    capabilities = detect_capabilities()["workstation"]
    if not capabilities["available"]:
        raise DeploymentError(["VMware Workstation with vmrun was not found."])
    name = _vm_name(deployment.get("name"))
    directory = _output_directory(deployment, name)
    if directory.exists():
        raise DeploymentError([f"Deployment directory already exists; refusing to overwrite it: {directory}"])
    _write_media(directory, profile, iso)
    vmx = directory / f"{name}.vmx"
    vmx.write_text(workstation_vmx(profile, deployment), encoding="utf-8")
    result = _run([capabilities["vmrun"], "-T", "ws", "start", str(vmx), "nogui"], timeout=90)
    time.sleep(2)
    running = _run([capabilities["vmrun"], "-T", "ws", "list"], timeout=30).stdout
    return {
        "success": str(vmx).lower() in running.lower(),
        "target": "workstation",
        "vmxPath": str(vmx),
        "outputDirectory": str(directory),
        "details": [line for line in result.stdout.splitlines() if line.strip()],
        "running": str(vmx).lower() in running.lower(),
    }


def deploy_hyperv(profile: dict[str, Any], deployment: dict[str, Any], iso: Path) -> dict[str, Any]:
    if not detect_capabilities()["hyperv"]["available"]:
        raise DeploymentError(["Hyper-V PowerShell tools are not available on this computer."])
    name = _vm_name(deployment.get("name"))
    directory = _output_directory(deployment, name)
    if directory.exists():
        raise DeploymentError([f"Deployment directory already exists; refusing to overwrite it: {directory}"])
    _write_media(directory, profile, iso)
    script = directory / "deploy-hyperv.ps1"
    settings = dict(deployment)
    settings["outputDirectory"] = str(directory)
    script.write_text(hyperv_script(profile, settings, str(directory)), encoding="utf-8")
    powershell = find_executable("powershell.exe") or find_executable("pwsh.exe")
    if not powershell:
        raise DeploymentError(["PowerShell was not found."])
    result = _run([str(powershell), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)], timeout=120)
    return {"success": True, "target": "hyperv", "outputDirectory": str(directory), "details": result.stdout.splitlines()}


def deploy_proxmox(profile: dict[str, Any], deployment: dict[str, Any], iso: Path) -> dict[str, Any]:
    capabilities = detect_capabilities()["proxmox"]
    if not capabilities["available"]:
        raise DeploymentError(["OpenSSH ssh and scp clients are required for Proxmox deployment."])
    host = _simple_remote(deployment.get("host"), "Proxmox host")
    username = _simple_remote(deployment.get("username", "root"), "Proxmox username")
    try:
        port = int(deployment.get("port", 22))
        if not 1 <= port <= 65535:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise DeploymentError(["SSH port must be between 1 and 65535."]) from exc
    name = _vm_name(deployment.get("name"))
    destination = f"{username}@{host}"
    remote_dir = f"/tmp/proxy-appliance-{re.sub(r'[^A-Za-z0-9_.-]', '-', name)}-{int(time.time())}"
    with tempfile.TemporaryDirectory(prefix="proxy-appliance-proxmox-") as temp:
        root = Path(temp)
        shutil.copy2(iso, root / APPLIANCE_ISO_NAME)
        (root / "config.vfd").write_bytes(build_config_image(profile))
        script = root / "deploy-proxmox.sh"
        script.write_text(proxmox_script(profile, deployment), encoding="utf-8", newline="\n")
        _run([capabilities["ssh"], "-p", str(port), destination, "mkdir", "-p", remote_dir], timeout=30)
        _run([capabilities["scp"], "-P", str(port), str(root / APPLIANCE_ISO_NAME), str(root / "config.vfd"), str(script), f"{destination}:{remote_dir}/"], timeout=180)
        command = f"chmod 700 {_sh_quote(remote_dir + '/deploy-proxmox.sh')} && {_sh_quote(remote_dir + '/deploy-proxmox.sh')}"
        result = _run([capabilities["ssh"], "-p", str(port), destination, command], timeout=180)
    return {"success": True, "target": "proxmox", "remoteDirectory": remote_dir, "details": result.stdout.splitlines()}


def deploy_esxi(profile: dict[str, Any], deployment: dict[str, Any], iso: Path) -> dict[str, Any]:
    govc = find_executable("govc.exe") or find_executable("govc")
    if not govc:
        raise DeploymentError(["govc is required for ESXi deployment. Install it from the official vmware/govmomi release page and restart the configurator."])
    host = str(deployment.get("host") or "").strip()
    username = str(deployment.get("username") or "").strip()
    password = str(deployment.get("password") or "")
    if not host or not username or not password:
        raise DeploymentError(["ESXi host, username, and password are required for deployment."])
    name = _vm_name(deployment.get("name"))
    env = os.environ.copy()
    env.update({
        "GOVC_URL": host,
        "GOVC_USERNAME": username,
        "GOVC_PASSWORD": password,
        "GOVC_INSECURE": "1" if deployment.get("insecure") else "0",
        "GOVC_DATASTORE": str(deployment.get("datastore") or ""),
    })
    existing = subprocess.run([str(govc), "vm.info", name], capture_output=True, text=True, env=env, shell=False)
    if existing.returncode == 0:
        raise DeploymentError([f"VM '{name}' already exists; refusing to overwrite it."])
    with tempfile.TemporaryDirectory(prefix="proxy-appliance-esxi-") as temp:
        root = Path(temp)
        shutil.copy2(iso, root / APPLIANCE_ISO_NAME)
        (root / "config.vfd").write_bytes(build_config_image(profile))
        details: list[str] = []
        for command in esxi_commands(profile, deployment):
            expanded = [str(govc), *command]
            if command[0] == "datastore.upload":
                media_name = APPLIANCE_ISO_NAME if APPLIANCE_ISO_NAME in command else "config.vfd"
                expanded[expanded.index(media_name)] = str(root / media_name)
            result = _run(expanded, env=env, timeout=180)
            details.extend(line for line in result.stdout.splitlines() if line.strip())
    return {"success": True, "target": "esxi", "details": details}


DEPLOYERS: dict[str, Callable[[dict[str, Any], dict[str, Any], Path], dict[str, Any]]] = {
    "workstation": deploy_workstation,
    "hyperv": deploy_hyperv,
    "proxmox": deploy_proxmox,
    "esxi": deploy_esxi,
}


def run_deployment(profile: dict[str, Any], deployment: dict[str, Any], iso_path: str | None = None) -> dict[str, Any]:
    profile, _, _, iso = _base_plan(profile, deployment, iso_path)
    plan = deployment_plan(profile, deployment, str(iso))
    target = plan["target"]
    if deployment.get("confirmation") != f"DEPLOY {plan['name']}":
        raise DeploymentError([f"Confirmation must exactly match: DEPLOY {plan['name']}"])
    result = DEPLOYERS[target](profile, deployment, iso)
    result["plan"] = plan
    return result
