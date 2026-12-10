# tools/capture_maps.ps1

What this file does: a Windows PowerShell script that records your own network traffic while you play the official Transformice, then hands the recording to `tools/extract_maps.py`, which pulls every map's XML out of it and saves it in the server database. It uses `pktmon`, the packet monitor built into Windows 10/11, so nothing has to be installed. It can run interactively (capture until you press Enter) or in two steps (`-Start` now, `-Stop` later).

## Where it fits

| Direction | File / program | Why |
|---|---|---|
| Called by | a human, in an administrator PowerShell | see README "Extracting maps" |
| Calls | `pktmon` (Windows) | starts/stops the capture, converts it to pcapng |
| Calls | `tools/extract_maps.py` | parses the `.pcapng` and writes maps into `server/accounts.db` |
| Documented in | `README.md` (section "Extracting maps") | step-by-step usage |

No Python code or test imports this script.

```mermaid
flowchart LR
    you[You, admin PowerShell] --> ps[tools/capture_maps.ps1]
    ps --> pk[pktmon: capture.etl]
    pk -->|etl2pcap| pcap[capture-DATE.pcapng]
    pcap --> ex[tools/extract_maps.py]
    ex --> db[(server/accounts.db maps table)]
```

## Key ideas

- **pktmon**: Windows' command-line packet monitor. It writes captures in Microsoft's `.etl` format; `pktmon etl2pcap` converts that to `.pcapng`, a standard capture format (the one Wireshark uses).
- **pcapng**: "pcap next generation", a file format holding captured network frames plus metadata.
- **Administrator**: capturing packets needs admin rights; without them `pktmon start` fails.
- **`$LASTEXITCODE`**: in PowerShell, the exit code of the last *native* program (like `pktmon`). 0 = success.
- **`| Out-Null`**: throw away a command's normal output.
- **`cmd /c '... >nul 2>&1'`**: run a command through the classic `cmd.exe` so both its output and its errors are silently discarded. Used for "clean up if needed" commands that may fail harmlessly.
- **New-map packet**: the official server sends packet `(5, 2)` whenever a map loads; for custom ("@code") maps it contains the zlib-compressed XML. Vanilla maps are built into the client and carry no XML, so they cannot be extracted.

## Walkthrough

### Lines 1–5 — header comments

```powershell
# Capture your own Transformice connection and save every map you load as XML.
# Run in PowerShell as administrator (pktmon needs it):
#   powershell -ExecutionPolicy Bypass -File tools\capture_maps.ps1          capture until you press Enter
#   powershell -ExecutionPolicy Bypass -File tools\capture_maps.ps1 -Start   start capturing in the background
#   powershell -ExecutionPolicy Bypass -File tools\capture_maps.ps1 -Stop    stop and extract the maps
```

- What the script is for and its three ways to run.
- `-ExecutionPolicy Bypass` lets Windows run an unsigned local script just for this one call, without changing system settings.

### Line 6 — parameters

```powershell
param([switch]$Start, [switch]$Stop)
```

- Declares two optional on/off flags. `-Start` sets `$Start` to true, `-Stop` sets `$Stop`. With neither, the script runs interactively.

### Line 7 — error handling mode

```powershell
$ErrorActionPreference = 'Continue'
```

- PowerShell errors are printed but do not stop the script. The script checks `$LASTEXITCODE` itself where it matters.

### Lines 8–12 — paths

```powershell
$tools = Split-Path -Parent $MyInvocation.MyCommand.Path
$work = Join-Path $env:TEMP 'tfm-capture'
New-Item -ItemType Directory -Force -Path $work | Out-Null
$etl = Join-Path $work 'capture.etl'
$log = Join-Path $work 'last-run.log'
```

- Line 8: folder holding this script (the `tools` folder), so `extract_maps.py` is found next to it no matter the current directory.
- Line 9: work folder `%TEMP%\tfm-capture`.
- Line 10: create it; `-Force` makes it a no-op if it already exists.
- Line 11: pktmon's raw capture file. Always the same name, so a new capture replaces an old unconverted one.
- Line 12: a small log with the result of the last run (useful in `-Start`/`-Stop` mode where no window may be watched).

### Lines 13–14 — find Python

```powershell
$python = Join-Path $env:LOCALAPPDATA 'Python\bin\python.exe'
if (-not (Test-Path $python)) { $python = 'python' }
```

- Line 13: first try `%LOCALAPPDATA%\Python\bin\python.exe` (where the newer Windows "Python install manager" puts its `python.exe`).
- Line 14: if that file is missing, fall back to whatever `python` is on `PATH`.

### Lines 16–22 — `Start-Capture`

```powershell
function Start-Capture {
    cmd /c 'pktmon stop >nul 2>&1'
    cmd /c 'pktmon filter remove >nul 2>&1'
    pktmon filter add TFM -t TCP | Out-Null
    pktmon start --capture --comp nics --pkt-size 0 --file-name $etl --file-size 2048 | Out-Null
    if ($LASTEXITCODE -ne 0) { 'pktmon could not start: run as administrator' | Set-Content $log; Write-Host 'pktmon could not start: run as administrator' -ForegroundColor Red; exit 1 }
}
```

- Line 17: stop any capture still running from before (ignore errors if none).
- Line 18: remove all existing pktmon filters so old filters do not hide traffic.
- Line 19: add a filter named `TFM` that keeps only TCP packets (`-t TCP`). It keeps *all* TCP traffic, not only Transformice; the extractor finds the game packets later.
- Line 20: start capturing:
  - `--capture`: record packets (not only counters).
  - `--comp nics`: only at the network cards, so each packet is logged once, not once per Windows networking layer.
  - `--pkt-size 0`: keep whole packets. pktmon's default keeps only the first 128 bytes, which would cut the map XML.
  - `--file-name $etl`: where to write.
  - `--file-size 2048`: maximum file size in MB (2 GB).
- Line 21: if pktmon failed (almost always: not running as administrator), write the reason to the log, print it in red and exit with code 1.

### Lines 24–35 — `Stop-Capture`

```powershell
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
```

- Line 25: a timestamped output name, e.g. `capture-20261016-143000.pcapng`, so every run keeps its own file.
- Line 26: stop recording; pktmon finishes writing the `.etl`.
- Line 27: clean up the filter so pktmon is left as found.
- Line 28: convert `.etl` to `.pcapng`.
- Line 29: if conversion failed (e.g. no capture was running, so no `.etl`), log it and exit 1.
- Line 30: delete the big `.etl`; the `.pcapng` has the same data.
- Line 31: run `python tools\extract_maps.py <pcap>`. `&` is PowerShell's "call this program" operator. `2>&1` merges errors into the output so tracebacks are captured too. No `--db` is passed, so maps go to the default `server/accounts.db` of this repo.
- Lines 32–33: save the extractor's output to the log and show it on screen.
- Line 34: tell you where the capture is, so you can re-run `extract_maps.py` on it later (e.g. with `--db`).
- The Python exit code is not checked: "no maps found" still ends this function normally.

### Lines 37–38 — two-step mode

```powershell
if ($Start) { Start-Capture; 'capturing' | Set-Content $log; exit 0 }
if ($Stop) { Stop-Capture; exit 0 }
```

- Line 37: `-Start`: begin capturing, write `capturing` to the log, exit. pktmon keeps recording after the script ends.
- Line 38: `-Stop`: stop, convert and extract, then exit.

### Lines 39–43 — interactive mode

```powershell
Start-Capture
Write-Host ''
Write-Host 'Capturing. Load maps in the game now (e.g. /np @code in your tribe house).' -ForegroundColor Yellow
Read-Host 'Press Enter when you are done'
Stop-Capture
```

- Start, print a yellow hint (`/np @code` in your tribe house loads a specific map in the official game), wait for Enter, then stop and extract.

## How it behaves at runtime

```mermaid
sequenceDiagram
    participant U as You
    participant S as capture_maps.ps1
    participant P as pktmon
    participant G as Official game
    participant E as extract_maps.py
    U->>S: run as admin
    S->>P: stop, filter remove, filter add TCP, start
    U->>G: /np @7654321, /np @123 ...
    G-->>P: TCP traffic incl. (5,2) new-map packets
    U->>S: press Enter
    S->>P: stop, etl2pcap
    S->>E: python extract_maps.py capture-....pcapng
    E-->>S: "@7654321  P17  Hockpond#0001 (by X)  (new)" ...
    S-->>U: printed + last-run.log
```

Then restart the private server so it loads the new maps.

## Gotchas

- **Must be admin**; otherwise you get the red "pktmon could not start" message and exit code 1.
- **Windows only** (pktmon). On other systems capture with Wireshark/tcpdump and run `extract_maps.py` yourself.
- **All TCP is captured**, including other apps. The `.pcapng` files in `%TEMP%\tfm-capture` may contain private traffic; delete them when done.
- pktmon writes raw IP packets but labels them as Ethernet in the pcapng; `extract_maps.py` has a special case for that (`looks_like_ip`).
- `--file-size 2048` caps the capture size. Very long sessions may hit that limit; capture in shorter sessions if maps go missing.
- `-Stop` without a previous `-Start` fails at conversion and writes `could not convert ...` to the log.
- Vanilla maps are not extractable (no XML in the packet), only `@code` custom maps.
- The script always extracts into this repo's `server/accounts.db`. To use another DB, re-run `python tools/extract_maps.py <pcap> --db <path>` on the kept capture.
