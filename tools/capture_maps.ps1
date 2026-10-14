# Capture your own Transformice connection and save every map you load as XML.
# Run in PowerShell as administrator (pktmon needs it):
#   powershell -ExecutionPolicy Bypass -File tools\capture_maps.ps1          capture until you press Enter
#   powershell -ExecutionPolicy Bypass -File tools\capture_maps.ps1 -Start   start capturing in the background
#   powershell -ExecutionPolicy Bypass -File tools\capture_maps.ps1 -Stop    stop and extract the maps
param([switch]$Start, [switch]$Stop)
$ErrorActionPreference = 'Continue'
$tools = Split-Path -Parent $MyInvocation.MyCommand.Path
$work = Join-Path $env:TEMP 'tfm-capture'
New-Item -ItemType Directory -Force -Path $work | Out-Null
$etl = Join-Path $work 'capture.etl'
$log = Join-Path $work 'last-run.log'
$python = Join-Path $env:LOCALAPPDATA 'Python\bin\python.exe'
if (-not (Test-Path $python)) { $python = 'python' }

function Start-Capture {
    cmd /c 'pktmon stop >nul 2>&1'
    cmd /c 'pktmon filter remove >nul 2>&1'
    pktmon filter add TFM -t TCP | Out-Null
    pktmon start --capture --comp nics --pkt-size 0 --file-name $etl --file-size 2048 | Out-Null
    if ($LASTEXITCODE -ne 0) { 'pktmon could not start: run as administrator' | Set-Content $log; Write-Host 'pktmon could not start: run as administrator' -ForegroundColor Red; exit 1 }
}

function Stop-Capture {
    $pcap = Join-Path $work ('capture-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.pcapng')
    pktmon stop | Out-Null
    cmd /c 'pktmon filter remove >nul 2>&1'
    pktmon etl2pcap $etl --out $pcap | Out-Null
    if ($LASTEXITCODE -ne 0) { "could not convert $etl" | Set-Content $log; exit 1 }
    Remove-Item $etl -ErrorAction SilentlyContinue
    $result = & $python (Join-Path $tools 'extract_maps.py') $pcap 2>&1
    $result | Set-Content $log -Encoding UTF8
    $result | Write-Host
    Write-Host "Capture kept at $pcap"
}

if ($Start) { Start-Capture; 'capturing' | Set-Content $log; exit 0 }
if ($Stop) { Stop-Capture; exit 0 }
Start-Capture
Write-Host ''
Write-Host 'Capturing. Load maps in the game now (e.g. /np @code in your tribe house).' -ForegroundColor Yellow
Read-Host 'Press Enter when you are done'
Stop-Capture
