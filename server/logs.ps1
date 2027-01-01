# Bot logs dekhne ke liye helper (run_phone.ps1 jab background me redirect karke chalta hai).
#
# Usage (from server/):
#   .\logs.ps1                 # last 80 lines (bot log)
#   .\logs.ps1 -Follow         # live tail (Ctrl+C se band)
#   .\logs.ps1 -Errors         # sirf errors/warnings
#   .\logs.ps1 -Calls          # call flow: answer webhook, stream, transcript, TTS, interruptions
#   .\logs.ps1 -Calls -Follow  # live call flow
#   .\logs.ps1 -Lines 200      # zyada lines
#   .\logs.ps1 -Out            # launcher/HTTP output (uvicorn access logs)

param(
    [switch]$Follow,
    [switch]$Errors,
    [switch]$Calls,
    [switch]$Out,
    [int]$Lines = 80
)

$ErrorActionPreference = "Stop"
$dir = Join-Path $env:TEMP "opencode"
$path = if ($Out) { Join-Path $dir "main_phone_cf.out" } else { Join-Path $dir "main_phone_cf.err" }

if (-not (Test-Path $path)) {
    Write-Host "Log file nahi mili: $path"
    Write-Host "Matlab bot abhi is method se start nahi hua hai. Phone mode chalu karein: .\run_phone.ps1"
    exit 1
}

$pattern = $null
if ($Errors) {
    $pattern = "\|\s+(ERROR|WARNING)\s+\||Traceback|Exception|HTTP 429|rate limit|failed|Degraded|DroppedStream|WSS Server"
} elseif ($Calls) {
    $pattern = "Starting bot|Starting resume|Plivo answer webhook|Plivo stream status|final transcript|Bot started speaking|Bot stopped speaking|utterance audio|User started speaking|broadcast interruption|TTS TTFB|TTFB:|released |interrupted|resume greeting"
}

function Clean([string]$line) {
    return ($line -replace '\x1b\[[0-9;]*m', '')
}

if ($Follow) {
    Get-Content -Path $path -Encoding UTF8 -Tail $Lines -Wait | ForEach-Object {
        $clean = Clean $_
        if (-not $pattern -or $clean -match $pattern) {
            Write-Host $clean
        }
    }
} else {
    $all = Get-Content -Path $path -Encoding UTF8 | ForEach-Object { Clean $_ }
    if ($pattern) {
        $all = $all | Where-Object { $_ -match $pattern }
    }
    $all | Select-Object -Last $Lines
}
