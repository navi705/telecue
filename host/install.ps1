<#
.SYNOPSIS
    Installs the Telecue host for Chrome on this Windows user account.

.DESCRIPTION
    Creates a Python virtual environment in %LOCALAPPDATA%\Telecue\venv, installs the host into it,
    writes the Native Messaging manifest and registers it for Chrome under HKCU (no admin rights).
    Run it again to update the host. Works in Windows PowerShell 5.1 and PowerShell 7.

.PARAMETER Dev
    Install in editable mode: the venv runs the code from this checkout.

.PARAMETER ExtensionId
    ID of the Telecue extension. By default it is computed from the key in extension\manifest.json.

.PARAMETER Python
    The python.exe (3.11 or newer) used to create the venv. By default the newest one found.
#>
param(
    [switch]$Dev,
    [string]$ExtensionId,
    [string]$Python
)

$ErrorActionPreference = 'Stop'
$HostName = 'com.telecue.host'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent $Here
$Data = Join-Path $env:LOCALAPPDATA 'Telecue'
$Venv = Join-Path $Data 'venv'
$VenvPython = Join-Path $Venv 'Scripts\python.exe'

function Write-Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }

function Test-PythonVersion($exe, $prefix) {
    try {
        $out = & $exe @prefix -c "import sys; print('%d.%d' % sys.version_info[:2]); print(sys.executable)" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $out) { return $null }
        $lines = @($out)
        $v = [version]$lines[0]
        if ($v -ge [version]'3.11') { return $lines[1] }
    } catch { }
    return $null
}

function Find-Python {
    if ($Python) {
        $found = Test-PythonVersion $Python @()
        if (-not $found) { throw "$Python is not Python 3.11 or newer." }
        return $found
    }
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in '3.13', '3.12', '3.11', '3') {
            $found = Test-PythonVersion 'py' @("-$v")
            if ($found) { return $found }
        }
    }
    foreach ($name in 'python', 'python3') {
        if (Get-Command $name -ErrorAction SilentlyContinue) {
            $found = Test-PythonVersion $name @()
            if ($found) { return $found }
        }
    }
    throw 'Python 3.11 or newer was not found. Install it from https://www.python.org/downloads/ and run this script again.'
}

function Get-ExtensionId {
    $manifestPath = Join-Path $Root 'extension\manifest.json'
    $manifest = Get-Content $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $manifest.key) { throw "No key in $manifestPath; pass -ExtensionId." }
    $der = [Convert]::FromBase64String($manifest.key)
    $sha = [Security.Cryptography.SHA256]::Create().ComputeHash($der)
    # Chrome's extension ID: the first 128 bits of the key's SHA-256, hex digits 0-f written as a-p.
    $hex = -join ($sha[0..15] | ForEach-Object { $_.ToString('x2') })
    return -join ($hex.ToCharArray() | ForEach-Object { [char]([Convert]::ToInt32([string]$_, 16) + 97) })
}

New-Item -ItemType Directory -Force $Data | Out-Null

if (-not (Test-Path $VenvPython)) {
    $basePython = Find-Python
    Write-Step "Creating the Python environment with $basePython"
    & $basePython -m venv $Venv
    if ($LASTEXITCODE -ne 0) { throw 'Creating the virtual environment failed.' }
}

Write-Step 'Installing the host and its dependencies (yt-dlp, pychromecast)'
& $VenvPython -m pip install --disable-pip-version-check --quiet --upgrade pip
if ($Dev) {
    & $VenvPython -m pip install --disable-pip-version-check --quiet --upgrade -e $Here
} else {
    & $VenvPython -m pip install --disable-pip-version-check --quiet --upgrade $Here
}
if ($LASTEXITCODE -ne 0) { throw 'pip install failed.' }

& $VenvPython -c "import telecue_host, yt_dlp, pychromecast"
if ($LASTEXITCODE -ne 0) { throw 'The installed host does not import.' }

Write-Step 'Registering the host with Chrome'
$launcher = Join-Path $Data 'telecue-host.bat'
$bat = "@echo off`r`n`"%~dp0venv\Scripts\python.exe`" -I -m telecue_host %*`r`n"
[IO.File]::WriteAllText($launcher, $bat, (New-Object System.Text.ASCIIEncoding))

if (-not $ExtensionId) { $ExtensionId = Get-ExtensionId }
$manifestFile = Join-Path $Data "$HostName.json"
$hostManifest = [ordered]@{
    name            = $HostName
    description     = 'Telecue: plays links on a Chromecast or Google TV'
    path            = $launcher
    type            = 'stdio'
    allowed_origins = @("chrome-extension://$ExtensionId/")
}
$json = $hostManifest | ConvertTo-Json
[IO.File]::WriteAllText($manifestFile, $json, (New-Object System.Text.UTF8Encoding $false))

$key = "HKCU:\Software\Google\Chrome\NativeMessagingHosts\$HostName"
New-Item -Path $key -Force | Out-Null
Set-Item -Path $key -Value $manifestFile

if (-not ((Get-Command node -ErrorAction SilentlyContinue) -or (Get-Command deno -ErrorAction SilentlyContinue))) {
    Write-Warning 'Neither Node.js nor Deno was found. yt-dlp needs one of them for YouTube: install Node.js LTS from https://nodejs.org/ (then restart Chrome).'
}

Write-Host ''
Write-Host 'Telecue host installed.' -ForegroundColor Green
Write-Host "  Extension ID: $ExtensionId"
Write-Host "  Files:        $Data"
Write-Host ''
Write-Host 'If the extension is not loaded yet: open chrome://extensions, turn on Developer mode,'
Write-Host "click 'Load unpacked' and choose $(Join-Path $Root 'extension')"
