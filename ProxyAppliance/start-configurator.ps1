[CmdletBinding()]
param(
    [int]$Port = 8787,
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
$projectDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$server = Join-Path $projectDirectory 'configurator\server.py'
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    throw 'Python 3.10 or newer is required. Install Python, then run this script again.'
}

$arguments = @($server, '--port', $Port)
if ($NoBrowser) {
    $arguments += '--no-browser'
}

& $python.Source @arguments
