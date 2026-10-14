# Capture your own Transformice connection and save every map you load as XML.
# Run in PowerShell as administrator (pktmon needs it):
#   powershell -ExecutionPolicy Bypass -File tools\capture_maps.ps1
# Then play the official game (Steam) and load maps; press Enter here when done.
$ErrorActionPreference = 'Stop'
$tools = Split-Path -Parent $MyInvocation.MyCommand.Path
$work = Join-Path $env:TEMP 'tfm-capture'
New-Item -ItemType Directory -Force -Path $work | Out-Null
$etl = Join-Path $work 'capture.etl'
$pcap = Join-Path $work ('capture-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.pcapng')
$python = Join-Path $env:LOCALAPPDATA 'Python\bin\python.exe'
if (-not (Test-Path $python)) { $python = 'python' }

pktmon stop 2>$null | Out-Null
pktmon filter remove | Out-Null
pktmon filter add TFM -t TCP | Out-Null
pktmon start --capture --comp nics --pkt-size 0 --file-name $etl --file-size 2048 | Out-Null
Write-Host ''
Write-Host 'Capturing. Load maps in the game now (e.g. /np @code in your tribe house).' -ForegroundColor Yellow
Read-Host 'Press Enter when you are done'
pktmon stop | Out-Null
pktmon filter remove | Out-Null
pktmon etl2pcap $etl --out $pcap | Out-Null
Remove-Item $etl -ErrorAction SilentlyContinue
& $python (Join-Path $tools 'extract_maps.py') $pcap
Write-Host "Capture kept at $pcap"
