# SPDX-License-Identifier: GPL-3.0-or-later
# Puts the Studiohand broker on your own Cloudflare account and gives it this PC's key.
#   powershell -ExecutionPolicy Bypass -File cloudflare\setup-broker.ps1
# Needs Node.js and a free Cloudflare account. The key is never shown. Run it again to update.

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:WRANGLER_SEND_METRICS = 'false'
$wrangler = @('--yes', 'wrangler@4')

function Stop-Setup($text) { Write-Host "`n$text" -ForegroundColor Yellow; exit 1 }

if (-not (Get-Command npx.cmd -ErrorAction SilentlyContinue)) { Stop-Setup 'Install Node.js first: https://nodejs.org' }
if (-not (Test-Path 'public\kit.zip')) { Stop-Setup 'First run: python scripts/build_exe.py --kit' }
$settings = if ($env:STUDIOHAND_HOME) { $env:STUDIOHAND_HOME } else { Join-Path $env:APPDATA 'Studiohand' }
$file = Join-Path $settings 'config.json'
if (-not (Test-Path $file)) { Stop-Setup 'Open Studiohand once first: it makes the key.' }
$key = (Get-Content $file -Raw -Encoding UTF8 | ConvertFrom-Json).relay_auth

Write-Host "`n1/3  Cloudflare sign-in: your browser opens, press Allow there." -ForegroundColor Cyan
& npx.cmd @wrangler login
if ($LASTEXITCODE) { Stop-Setup 'The sign-in did not finish. Run this again.' }

Write-Host "`n2/3  Putting the broker on your account" -ForegroundColor Cyan
$address = $null
& npx.cmd @wrangler deploy | ForEach-Object {
    Write-Host $_
    if ($_ -match 'https://[a-z0-9.-]+\.workers\.dev') { $address = $Matches[0] }
}
if ($LASTEXITCODE -or -not $address) { Stop-Setup 'The broker was not set up. The lines above say why.' }

Write-Host "`n3/3  Giving it this PC's key" -ForegroundColor Cyan
$key | & npx.cmd @wrangler secret put AUTH_TOKEN | Out-Null
if ($LASTEXITCODE) { Stop-Setup 'The key was not saved. Run this again.' }

# a new address needs a moment; 403 = the key is not there yet, anything else = it was accepted
$ok = $false
foreach ($n in 1..20) {
    Start-Sleep -Seconds 3
    try {
        Invoke-WebRequest "$address/cmd?timeout=1" -Method Post -Body '{}' -UseBasicParsing -TimeoutSec 15 `
            -Headers @{ 'x-relay-auth' = $key } | Out-Null
        $ok = $true
    } catch {
        $r = $_.Exception.Response
        $ok = $r -and [int]$r.StatusCode -notin 401, 403, 404
    }
    if ($ok) { break }
}
if (-not $ok) { Stop-Setup "The broker is at $address but does not answer yet. Try the address in Studiohand in a few minutes." }

Write-Host "`nDone. In Studiohand: Settings > Broker address, paste this, press Save:`n" -ForegroundColor Green
Write-Host "  $address`n"
try { Set-Clipboard $address; Write-Host '(It is already copied.)' } catch { }
