#!/usr/bin/env -S pwsh -File
# build_windows.ps1 -- one-file Windows build of the control panel.
#
#   powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
#
# Output: dist\ChromeAccounts.exe (single file, no Python needed on the target)
#
# Data (accounts.txt, flows\, out\) is NOT kept next to the exe: a one-file
# PyInstaller build unpacks into a temp dir, so ui.py writes to
# %LOCALAPPDATA%\ChromeAccounts instead.

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

if (-not (Get-Command pyinstaller -ErrorAction SilentlyContinue)) {
    Write-Host "installing pyinstaller..."
    python -m pip install --upgrade pip pyinstaller | Out-Null
}

# fresh data folder for the packaged app
$Data = Join-Path $env:LOCALAPPDATA "ChromeAccounts"
New-Item -ItemType Directory -Force -Path $Data, (Join-Path $Data "flows"), (Join-Path $Data "out") | Out-Null
Get-ChildItem (Join-Path $Root "flows") -Filter *.json -ErrorAction SilentlyContinue |
    Copy-Item -Destination (Join-Path $Data "flows") -Force

$args = @(
    "--noconfirm", "--clean", "--onefile",
    "--name", "ChromeAccounts",
    "--add-data", "ui.html;.",
    "--add-data", "flows;flows",
    "--add-data", "accounts.sample.txt;.",
    "--add-data", "README.md;.",
    "--add-data", "HUONG-DAN.md;.",
    "--collect-submodules", "chrome_ctl",
    "--hidden-import", "chrome_ctl.cdp",
    "--hidden-import", "chrome_ctl.launcher",
    "--hidden-import", "chrome_ctl.page",
    "--hidden-import", "chrome_ctl.humanize",
    "--hidden-import", "chrome_ctl.stealth",
    "--hidden-import", "chrome_ctl.proxy",
    "--hidden-import", "chrome_ctl.mailbox",
    "--hidden-import", "chrome_ctl.captcha",
    "--hidden-import", "chrome_ctl.flow",
    "--hidden-import", "chrome_ctl.runner",
    "--hidden-import", "chrome_ctl.inspect",
    "--hidden-import", "chrome_ctl.assist",
    "ui.py"
)

python -m PyInstaller @args
if ($LASTEXITCODE -ne 0) { throw "pyinstaller failed" }

Write-Host ""
Write-Host "built: dist\ChromeAccounts.exe"
Write-Host "data:  $Data"
