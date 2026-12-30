# Install Cutline into a local .venv, fetch the HyperFrames engine, and run doctor.
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

function Write-Step([string]$Message) { Write-Host "==> $Message" }

$Py = "python"
if (-not (Get-Command $Py -ErrorAction SilentlyContinue)) {
    Write-Error "python not found. Install Python 3.10 or newer and add it to PATH."
}
$ver = (& $Py -c "import sys; print('%d.%d' % sys.version_info[:2])").Trim()
if ([version]$ver -lt [version]"3.10") {
    Write-Error "Python 3.10 or newer is required (found $ver)."
}

if (-not (Test-Path "$Root\.venv\Scripts\python.exe")) {
    Write-Step "Creating .venv"
    & $Py -m venv "$Root\.venv"
}
$VPy = "$Root\.venv\Scripts\python.exe"

Write-Step "Installing Cutline (editable) + numpy"
& $VPy -m pip install --quiet --upgrade pip
if ($LASTEXITCODE -ne 0) { Write-Warning "pip upgrade skipped" }
& $VPy -m pip install --quiet -e .
if ($LASTEXITCODE -ne 0) { Write-Error "pip install -e . failed" }
if ($env:CUTLINE_INSTALL_WHISPER -eq "1") {
    Write-Step "Installing faster-whisper (local transcription)"
    & $VPy -m pip install --quiet -e ".[transcribe]"
}

if (Get-Command npm -ErrorAction SilentlyContinue) {
    Write-Step "Installing HyperFrames engine (npm install)"
    npm install --no-audit --no-fund --loglevel=error
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "npm install failed. Run 'npm install' manually to enable still-frame checks and rendering."
    }
} else {
    Write-Warning "npm not found. Install Node.js 20+ and run 'npm install' to enable still-frame checks and rendering."
}

foreach ($tool in @("ffmpeg", "ffprobe")) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        Write-Warning "$tool not found on PATH. Install ffmpeg (for example: winget install Gyan.FFmpeg)."
    }
}

Write-Step "Checking the install (cutline doctor)"
& "$Root\bin\cutline.cmd" doctor

Write-Host ""
Write-Host "Cutline is installed. Try:"
Write-Host "  .\bin\cutline.cmd doctor"
Write-Host "  .\bin\cutline.cmd gaming sfx-pack"
Write-Host "  .\bin\cutline.cmd gaming new `$HOME\edits\my-short --video raw.mp4 --music track.mp3 --template bedwars"
Write-Host "  .\.venv\Scripts\python.exe examples\gaming-demo\make_demo.py --render"
Write-Host ""
Write-Host "For still-frame checks and rendering, install Chrome/Chromium or set CHROME_PATH."
