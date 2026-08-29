[CmdletBinding()]
param(
    [switch]$IncludeApplianceMedia
)

$ErrorActionPreference = 'Stop'
$projectDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$buildDirectory = Join-Path $projectDirectory '.build'
$environmentDirectory = Join-Path $buildDirectory 'pyinstaller-env'
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    throw 'Python 3.10 or newer is required to build the executable.'
}

if (-not (Test-Path -LiteralPath $environmentDirectory)) {
    & $python.Source -m venv $environmentDirectory
}

$buildPython = Join-Path $environmentDirectory 'Scripts\python.exe'
& $buildPython -m pip install --disable-pip-version-check --upgrade 'pyinstaller==6.22.2'
if ($LASTEXITCODE -ne 0) {
    throw 'Installing the isolated PyInstaller build dependency failed.'
}

Push-Location $projectDirectory
try {
    & $buildPython -m PyInstaller --clean --noconfirm '.\ProxyApplianceConfigurator.spec'
    if ($LASTEXITCODE -ne 0) {
        throw 'PyInstaller failed.'
    }
    if ($IncludeApplianceMedia) {
        $media = @('.\proxylite-appliance-amd64.iso', '.\proxylite-appliance.iso', '.\hvproxy.iso') |
            Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
            Select-Object -First 1
        if (-not $media) {
            throw 'No appliance ISO was found to include.'
        }
        Copy-Item -LiteralPath $media -Destination '.\dist\proxylite-appliance.iso' -Force
    }
    Copy-Item -LiteralPath '.\README.md' -Destination '.\dist\README.md' -Force
    Copy-Item -LiteralPath '.\MEDIA.md' -Destination '.\dist\MEDIA.md' -Force
    Copy-Item -LiteralPath '.\LICENSE-CONFIGURATOR.txt' -Destination '.\dist\LICENSE-CONFIGURATOR.txt' -Force
    Get-Item '.\dist\ProxyApplianceConfigurator.exe' | Select-Object FullName,Length
    Get-FileHash '.\dist\ProxyApplianceConfigurator.exe' -Algorithm SHA256
} finally {
    Pop-Location
}
