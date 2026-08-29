[CmdletBinding()]
param(
    [Parameter(Mandatory = $false)]
    [string]$IsoPath = (Join-Path $PSScriptRoot 'output\tinypinger-live-amd64.iso'),

    [Parameter(Mandatory = $false)]
    [ValidatePattern('^VMnet\d+$')]
    [string]$Network = 'VMnet1',

    [Parameter(Mandatory = $false)]
    [ValidateRange(768, 16384)]
    [int]$MemoryMB = 1024,

    [Parameter(Mandatory = $false)]
    [string]$Name = 'tinyPinger',

    [Parameter(Mandatory = $false)]
    [string]$OutputRoot = (Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'TinyPingerVMs'),

    [switch]$NoStart
)

$ErrorActionPreference = 'Stop'
$iso = (Resolve-Path -LiteralPath $IsoPath).Path
$safeName = $Name -replace '[^A-Za-z0-9._-]', '-'
if (-not $safeName) { throw 'Name must contain at least one letter, number, dot, underscore, or hyphen.' }
$directory = Join-Path $OutputRoot $safeName
if (Test-Path -LiteralPath $directory) { throw "Deployment directory already exists; refusing to overwrite it: $directory" }

$vmrunCandidates = @(
    (Join-Path ${env:ProgramFiles(x86)} 'VMware\VMware Workstation\vmrun.exe'),
    (Join-Path $env:ProgramFiles 'VMware\VMware Workstation\vmrun.exe')
)
$vmrun = $vmrunCandidates | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } | Select-Object -First 1
if (-not $vmrun -and -not $NoStart) { throw 'VMware Workstation vmrun.exe was not found.' }

New-Item -ItemType Directory -Path $directory | Out-Null
$vmx = Join-Path $directory "$safeName.vmx"
$vmxIso = $iso.Replace('\', '/')
$vmxText = @"
.encoding = "windows-1252"
config.version = "8"
virtualHW.version = "19"
displayName = "$safeName"
guestOS = "debian12-64"
firmware = "bios"
memsize = "$MemoryMB"
numvcpus = "1"
ide1:0.present = "TRUE"
ide1:0.deviceType = "cdrom-image"
ide1:0.fileName = "$vmxIso"
ide1:0.startConnected = "TRUE"
bios.bootOrder = "cdrom"
bios.bootDelay = "2000"
floppy0.present = "FALSE"
floppy0.autodetect = "FALSE"
ethernet0.present = "TRUE"
ethernet0.virtualDev = "e1000"
ethernet0.addressType = "generated"
ethernet0.startConnected = "TRUE"
ethernet0.connectionType = "custom"
ethernet0.vnet = "$Network"
usb.present = "FALSE"
sound.present = "FALSE"
serial0.present = "FALSE"
parallel0.present = "FALSE"
"@
Set-Content -LiteralPath $vmx -Value $vmxText -Encoding ascii

if (-not $NoStart) {
    & $vmrun -T ws start $vmx gui
    if ($LASTEXITCODE -ne 0) { throw "vmrun failed with exit code $LASTEXITCODE." }
}

[pscustomobject]@{
    Name = $safeName
    VMXPath = $vmx
    ISOPath = $iso
    Network = $Network
    Started = -not $NoStart
} | Format-List
