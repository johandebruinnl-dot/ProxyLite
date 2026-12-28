<#
.SYNOPSIS
  Creates a diskless Generation 2 Hyper-V VM that boots the Proxy.meNOW! live ISO.

.DESCRIPTION
  eth0 (the first adapter) goes on the external switch that has Internet
  access. Each name in -PrivateSwitch adds one more adapter (eth1, eth2, ...);
  a missing switch is created as a Private switch. More adapters can be added
  later, also while the VM runs:
      Add-VMNetworkAdapter -VMName <name> -SwitchName <private switch>
  The live console on the VM screen shows each new adapter as NEW.

  Run in an elevated PowerShell on the Hyper-V host. Nothing is overwritten:
  the script stops if a VM with the same name exists.

.EXAMPLE
  .\New-ProxyLiteHyperV.ps1 -IsoPath D:\ISO\proxylite-appliance-amd64.iso `
      -ExternalSwitch "External" -PrivateSwitch "Lab-A","Lab-B" -Start
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)] [string] $IsoPath,
    [Parameter(Mandatory)] [string] $ExternalSwitch,
    [string[]] $PrivateSwitch = @(),
    [string] $Name = "Proxy.meNOW",
    [string] $Path,
    [int] $MemoryMB = 1024,
    # Optional: path of a new .vhdx (1 GB, dynamic) on which F2 saves the settings.
    [string] $SettingsDisk,
    [switch] $Start
)

$ErrorActionPreference = "Stop"

if ($MemoryMB -lt 1024) { throw "Proxy.meNOW! needs at least 1024 MB; less fails while unpacking the live image." }
$iso = (Resolve-Path -LiteralPath $IsoPath).Path
if ($SettingsDisk -and (Test-Path -LiteralPath $SettingsDisk)) { throw "'$SettingsDisk' already exists. Choose a new file name." }
if (Get-VM -Name $Name -ErrorAction SilentlyContinue) { throw "A VM named '$Name' already exists. Choose another -Name." }
if (-not (Get-VMSwitch -Name $ExternalSwitch -ErrorAction SilentlyContinue)) {
    throw "Switch '$ExternalSwitch' does not exist. Get-VMSwitch lists the switches on this host."
}

foreach ($switch in $PrivateSwitch) {
    $existing = Get-VMSwitch -Name $switch -ErrorAction SilentlyContinue
    if (-not $existing) {
        if ($PSCmdlet.ShouldProcess($switch, "Create Private switch")) {
            New-VMSwitch -Name $switch -SwitchType Private | Out-Null
            Write-Host "Created Private switch $switch"
        }
    } elseif ($existing.SwitchType -ne "Private") {
        Write-Warning "Switch '$switch' is $($existing.SwitchType), not Private. Machines on it may reach other networks."
    }
}

$newVm = @{ Name = $Name; Generation = 2; MemoryStartupBytes = ([int64]$MemoryMB * 1MB); NoVHD = $true; SwitchName = $ExternalSwitch }
if ($Path) { $newVm.Path = $Path }
if (-not $PSCmdlet.ShouldProcess($Name, "Create Generation 2 VM")) { return }

$vm = New-VM @newVm
Set-VMMemory -VMName $Name -DynamicMemoryEnabled $false
Set-VMProcessor -VMName $Name -Count 1
Get-VMNetworkAdapter -VMName $Name | Rename-VMNetworkAdapter -NewName "eth0-uplink"
$index = 1
foreach ($switch in $PrivateSwitch) {
    Add-VMNetworkAdapter -VMName $Name -SwitchName $switch -Name "eth$index-$switch"
    $index++
}
if ($SettingsDisk) {
    New-VHD -Path $SettingsDisk -SizeBytes 1GB -Dynamic | Out-Null
    Add-VMHardDiskDrive -VMName $Name -Path $SettingsDisk
}
$dvd = Add-VMDvdDrive -VMName $Name -Path $iso -Passthru
# The ISO's boot loader is not signed for Secure Boot.
Set-VMFirmware -VMName $Name -EnableSecureBoot Off -FirstBootDevice $dvd
try {
    # Older hosts (Server 2016) have no automatic checkpoints; that is fine.
    Set-VM -Name $Name -CheckpointType Disabled -ErrorAction Stop
    Set-VM -Name $Name -AutomaticCheckpointsEnabled $false -ErrorAction Stop
} catch {
    Write-Verbose "Checkpoint settings left as they are: $($_.Exception.Message)"
}

Write-Host ""
Write-Host "Created $Name (Generation 2, $MemoryMB MB, Secure Boot off, diskless)."
Get-VMNetworkAdapter -VMName $Name | Format-Table Name, SwitchName, MacAddress -AutoSize
Write-Host "MAC addresses are assigned at first start; compare them with the Network screen of the console."

if ($Start) {
    Start-VM -Name $Name
    vmconnect.exe localhost $Name
}
