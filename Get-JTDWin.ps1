<#
.SYNOPSIS
    Downloads (or updates) JTDWin from GitHub onto this PC.

.DESCRIPTION
    Downloads the repo as a zip, extracts it to %USERPROFILE%\JTDWin, and keeps
    your existing config.json. On first run it creates config.json from the
    example and opens it in Notepad. If the forwarder is already installed, it
    restarts it so the new version runs.

    One-line use, in a PowerShell window:
      irm https://raw.githubusercontent.com/jtddigital/JTDWin/claude/sharp-volta-fyq9mc/Get-JTDWin.ps1 | iex
#>

$ErrorActionPreference = 'Stop'
$Repo    = 'jtddigital/JTDWin'
$Branch  = 'claude/sharp-volta-fyq9mc'   # change to 'main' once merged
$Dest    = Join-Path $env:USERPROFILE 'JTDWin'
$TaskName = 'JTDWin Notification Forwarder'

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$tmp     = Join-Path $env:TEMP ("JTDWin-" + [guid]::NewGuid().ToString('N'))
$zip     = "$tmp.zip"
$url     = "https://github.com/$Repo/archive/refs/heads/$Branch.zip"

Write-Host "Downloading $url ..."
Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
Expand-Archive -Path $zip -DestinationPath $tmp -Force
$src = Get-ChildItem $tmp -Directory | Select-Object -First 1   # e.g. JTDWin-claude-sharp-volta-fyq9mc

# Keep the user's config.json across updates.
$configPath = Join-Path $Dest 'windows\config.json'
$savedConfig = $null
if (Test-Path $configPath) { $savedConfig = Get-Content -Raw $configPath }

New-Item -ItemType Directory -Path $Dest -Force | Out-Null
Copy-Item -Path (Join-Path $src.FullName '*') -Destination $Dest -Recurse -Force

if ($savedConfig) {
    Set-Content -Path $configPath -Value $savedConfig -Encoding UTF8 -NoNewline
}

Remove-Item $zip, $tmp -Recurse -Force -ErrorAction SilentlyContinue
Get-ChildItem $Dest -Recurse -Filter *.ps1 | Unblock-File

Write-Host "JTDWin is in $Dest"

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($task) {
    Stop-ScheduledTask  -TaskName $TaskName -ErrorAction SilentlyContinue
    Start-ScheduledTask -TaskName $TaskName
    Write-Host 'Forwarder was already installed; restarted it on the new version.'
}
elseif (-not $savedConfig) {
    Copy-Item (Join-Path $Dest 'windows\config.example.json') $configPath
    Write-Host ''
    Write-Host 'Next steps:'
    Write-Host "  1. Fill in HomeAssistantUrl and WebhookId in the Notepad window that just opened, then save."
    Write-Host "  2. cd `"$Dest\windows`""
    Write-Host '  3. powershell -ExecutionPolicy Bypass -File .\NotificationForwarder.ps1 -Test'
    Write-Host '  4. powershell -ExecutionPolicy Bypass -File .\Install.ps1'
    Start-Process notepad.exe $configPath
}
else {
    Write-Host "Your config.json was kept. To install: cd `"$Dest\windows`"; powershell -ExecutionPolicy Bypass -File .\Install.ps1"
}
