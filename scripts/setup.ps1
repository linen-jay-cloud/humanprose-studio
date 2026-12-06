<#
.SYNOPSIS
  HumanProse Studio one-command setup for Windows (PowerShell 5.1+ / 7+).
.PARAMETER Tier
  Optional override: lite | balanced | pro (default: auto-detected from RAM / NVIDIA VRAM).
.PARAMETER SkipModels
  Skip pulling Ollama models during setup.
.PARAMETER NoShortcut
  Skip creating Desktop and Start Menu shortcuts.
#>
param(
    [ValidateSet("", "lite", "balanced", "pro")]
    [string]$Tier = "",
    [switch]$SkipModels,
    [switch]$NoShortcut
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

Write-Host "[1/4] Creating Python virtual environment (.venv)..." -ForegroundColor Cyan
if (-not (Test-Path ".venv")) {
    python -m venv .venv
}
$VenvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
& $VenvPy -m pip install --upgrade pip -q

Write-Host "[2/4] Installing Python dependencies..." -ForegroundColor Cyan
& $VenvPy -m pip install -r requirements.txt

Write-Host "[3/4] Detecting local hardware and configuring optimal model tier..." -ForegroundColor Cyan
if ($Tier -ne "") {
    & $VenvPy -m core.cli set-tier $Tier | Out-Null
}
& $VenvPy -m core.cli hardware

if (-not $SkipModels) {
    Write-Host "[4/4] Checking Ollama and pulling recommended local models..." -ForegroundColor Cyan
    $OllamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($null -ne $OllamaCmd) {
        $Hum = & $VenvPy -c "from core.hardware import load_config; print(load_config()['humanizer_model'])"
        $Re  = & $VenvPy -c "from core.hardware import load_config; print(load_config()['reorder_model'])"
        $Emb = & $VenvPy -c "from core.hardware import load_config; print(load_config()['embed_model'])"
        Write-Host "  Pulling $Hum ..."
        ollama pull $Hum
        Write-Host "  Pulling $Re ..."
        ollama pull $Re
        Write-Host "  Pulling $Emb ..."
        ollama pull $Emb
    } else {
        Write-Warning "Ollama not found. Install it from https://ollama.com/download, then launch HumanProse Studio and click '模型与设备' to pull models."
    }
}

if (-not $NoShortcut) {
    Write-Host "[5/5] Creating Desktop and Start Menu shortcuts (no console window)..." -ForegroundColor Cyan
    & $VenvPy -m core.cli install-shortcut
}

Write-Host ""
Write-Host "Setup complete! Double-click 'HumanProse Studio' on your Desktop / Start Menu, or run: .\.venv\Scripts\python.exe launch.py" -ForegroundColor Green
