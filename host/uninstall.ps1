<#
.SYNOPSIS
    Removes the Telecue host: the Chrome registration and %LOCALAPPDATA%\Telecue (venv, logs, state).

.PARAMETER KeepData
    Only remove the Chrome registration; keep the files.
#>
param([switch]$KeepData)

$ErrorActionPreference = 'Stop'
$HostName = 'com.telecue.host'
$Data = Join-Path $env:LOCALAPPDATA 'Telecue'

$key = "HKCU:\Software\Google\Chrome\NativeMessagingHosts\$HostName"
if (Test-Path $key) {
    Remove-Item -Path $key -Recurse -Force
    Write-Host 'Removed the Chrome registration.'
}

if ($KeepData -or -not (Test-Path $Data)) { return }

# A running host keeps venv\Scripts\python.exe locked: stop only processes started from our venv.
$venvPrefix = (Join-Path $Data 'venv') + '\'
Get-Process -Name python, pythonw -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith($venvPrefix, [StringComparison]::OrdinalIgnoreCase) } |
    Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500

Remove-Item -Path $Data -Recurse -Force
Write-Host "Removed $Data."
Write-Host 'Remove the extension itself in chrome://extensions.'
