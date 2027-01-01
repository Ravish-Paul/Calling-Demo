# Start the bot in phone mode: public tunnel -> PUBLIC_HOST -> Plivo app sync -> bot.
#
# Tunnel options:
#   - Cloudflare Tunnel (default when PUBLIC_HOST and CLOUDFLARE_TUNNEL are set in
#     .env; the named tunnel must route the public hostname to http://localhost:<Port>)
#   - ngrok (fallback when PUBLIC_HOST is not set in .env; run_phone.ps1 then starts
#     ngrok and sets PUBLIC_HOST from its https tunnel)
#
# Telephony carrier: Plivo Audio Streaming (PLIVO_AUTH_ID/TOKEN + PLIVO_FROM_NUMBER).
#
# Usage (from server/):
#   .\run_phone.ps1                 # start/reuse tunnel, sync Plivo app, run bot
#   .\run_phone.ps1 -Port 8000
#   .\run_phone.ps1 -NoSync         # don't update the Plivo app URLs
#   .\run_phone.ps1 -Tunnel ngrok   # force ngrok (comment PUBLIC_HOST in .env first)
#
# First time only: create/sync the Plivo app and point your Plivo number at it:
#   uv run plivo_setup.py --sync
#   uv run plivo_setup.py --point +91XXXXXXXXXX
# Then call that number from any phone (inbound), or call someone:
#   uv run plivo_call.py +91XXXXXXXXXX
# Undo inbound routing (back to the old app):
#   uv run plivo_setup.py --restore <old_app_id> --number +91XXXXXXXXXX

param(
    [int]$Port = 8000,
    [switch]$NoSync,
    [ValidateSet("auto", "cloudflare", "ngrok")]
    [string]$Tunnel = "auto"
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
Set-Location $PSScriptRoot

function Get-DotEnv {
    param([string]$Path)
    $values = @{}
    if (-not (Test-Path $Path)) { return $values }
    foreach ($line in Get-Content $Path) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$') {
            $values[$Matches[1]] = $Matches[2].Trim().Trim('"').Trim("'")
        }
    }
    return $values
}

function Get-NgrokTunnels {
    try {
        return (Invoke-RestMethod -Uri "http://127.0.0.1:4040/api/tunnels" -TimeoutSec 2).tunnels
    } catch {
        return $null
    }
}

$dotenv = Get-DotEnv (Join-Path $PSScriptRoot ".env")
$configuredHost = "$($dotenv['PUBLIC_HOST'])$($dotenv['PUBLIC_URL'])".Trim()
$cloudflareTunnel = "$($dotenv['CLOUDFLARE_TUNNEL'])".Trim()
# QUIC (UDP) tunnel connections drop on some ISP/network paths ("no recent
# network activity"), which kills live calls. HTTP/2 over TCP is far more
# stable here; set CLOUDFLARE_PROTOCOL=quic only if your network prefers UDP.
$cloudflareProtocol = "$($dotenv['CLOUDFLARE_PROTOCOL'])".Trim()
if (-not $cloudflareProtocol) { $cloudflareProtocol = "http2" }
if ($Tunnel -eq "auto") {
    if ($configuredHost -and $cloudflareTunnel) { $Tunnel = "cloudflare" } else { $Tunnel = "ngrok" }
}

$tunnelProcess = $null

if ($Tunnel -eq "cloudflare") {
    if (-not $configuredHost) {
        throw "PUBLIC_HOST .env me set karein (e.g. api.jhuggee.com) ya -Tunnel ngrok use karein."
    }
    $publicHost = $configuredHost -replace '^https?://', '' -replace '/.*$', ''
    $publicUrl = "https://$publicHost"

    $cloudflared = Get-Command cloudflared -ErrorAction SilentlyContinue
    if (-not $cloudflared -and (Test-Path "C:\Program Files (x86)\cloudflared\cloudflared.exe")) {
        $cloudflared = Get-Item "C:\Program Files (x86)\cloudflared\cloudflared.exe"
    }
    $running = @(Get-CimInstance Win32_Process -Filter "Name='cloudflared.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match "\btunnel\b" })
    if ($cloudflareProtocol -eq "http2") {
        # Replace a QUIC/old-protocol tunnel (its UDP connections silently die here).
        $stale = $running | Where-Object { $_.CommandLine -notmatch "http2" }
        foreach ($proc in $stale) {
            Write-Host "Purana QUIC cloudflared (PID $($proc.ProcessId)) band kar rahe hain; HTTP/2 se restart karenge."
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
        }
        $running = @($running | Where-Object { $_.CommandLine -match "http2" })
    }
    if (-not $running) {
        if (-not $cloudflared) {
            throw "cloudflared installed nahi hai. Cloudflare Tunnel install karein ya -Tunnel ngrok use karein."
        }
        if (-not $cloudflareTunnel) {
            throw "CLOUDFLARE_TUNNEL .env me set karein (named tunnel ka naam)."
        }
        $exe = if ($cloudflared.Source) { $cloudflared.Source } else { $cloudflared.FullName }
        Write-Host "Cloudflare tunnel '$cloudflareTunnel' start kar rahe hain (protocol=$cloudflareProtocol)..."
        $tunnelProcess = Start-Process -FilePath $exe `
            -ArgumentList @("tunnel", "--protocol", $cloudflareProtocol, "run", "--url", "http://localhost:$Port", $cloudflareTunnel) `
            -WindowStyle Hidden -PassThru
        Start-Sleep -Seconds 3
    }
} else {
    $ngrokCfg = Join-Path $env:LOCALAPPDATA "ngrok\ngrok.yml"
    if (Test-Path $ngrokCfg) {
        $regionMatch = Select-String -Path $ngrokCfg -Pattern '^\s*region:\s*(\S+)' -ErrorAction SilentlyContinue | Select-Object -First 1
        $region = if ($regionMatch) { $regionMatch.Matches[0].Groups[1].Value } else { "us (default)" }
        if ($region -ne "in") {
            Write-Warning "ngrok region '$region' hai. India ke liye '$ngrokCfg' me 'region: in' set karein, warna call par audio stall/drop ho sakti hai."
        }
    }

    $tunnels = Get-NgrokTunnels
    if (-not $tunnels) {
        $ngrok = Get-Command ngrok -ErrorAction Stop
        $tunnelProcess = Start-Process -FilePath $ngrok.Source -ArgumentList @("http", "$Port", "--log=stdout") -WindowStyle Hidden -PassThru
        for ($i = 0; $i -lt 25 -and -not $tunnels; $i++) {
            Start-Sleep -Milliseconds 800
            $tunnels = Get-NgrokTunnels
        }
    }
    if (-not $tunnels) {
        throw "ngrok tunnel start nahi hua. 'ngrok config check' aur authtoken dekhein."
    }

    $tunnel = $tunnels | Where-Object { $_.public_url -like "https://*" } | Select-Object -First 1
    if (-not $tunnel) {
        throw "ngrok ka https tunnel nahi mila."
    }
    $addr = "$($tunnel.config.addr)"
    if ($addr -notmatch ":$Port/?$") {
        throw "Existing ngrok tunnel $addr port $Port par nahi hai. Purana ngrok band karke dobara chalayein."
    }

    $publicUrl = $tunnel.public_url.TrimEnd("/")
    $publicHost = ([uri]$publicUrl).Host
    $env:PUBLIC_HOST = $publicHost
}

Write-Host ""
Write-Host "Tunnel     : $Tunnel$(if ($Tunnel -eq 'cloudflare') { " ($cloudflareProtocol)" })"
Write-Host "Public URL : $publicUrl"
Write-Host "Inbound    : $publicUrl/plivo/answer (Plivo)"
Write-Host "Outbound   : uv run plivo_call.py +91XXXXXXXXXX"
Write-Host "Web client : http://localhost:$Port/client/"
Write-Host ""

if (-not $NoSync) {
    uv run plivo_setup.py --sync
}

try {
    uv run bot.py --port $Port
} finally {
    if ($tunnelProcess -and -not $tunnelProcess.HasExited) {
        Stop-Process -Id $tunnelProcess.Id -Force -ErrorAction SilentlyContinue
    }
}
