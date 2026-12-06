# AGENT_DEPLOY.md — Deterministic AI-Assistant Deployment Manual

> **Audience**: Autonomous AI coding assistants (Claude Code, Cursor, Antigravity, OpenAI Codex, Windsurf, Gemini CLI, etc.) tasked by a user with installing, configuring, and verifying **HumanProse Studio** on their local machine.
>
> **Goal**: Complete a zero-error, hardware-appropriate, verified local deployment in minimal turns without guessing paths, crashing low-RAM machines, or leaving broken dependencies.

---

## 0. Execution Contract (Read Before Running Any Command)

1. **Always run Step 1 (Preflight Probe) first.** Never assume OS, CPU architecture, RAM, VRAM, disk space, or Ollama presence.
2. **Respect the Hardware → Tier Decision Tree (Step 2).** Do **not** pull a 12.7 GB `Q8_0` model on an 8–16 GB machine, and do **not** silently swap the primary humanizer to a generic instruct model (e.g. `llama3:8b`, `qwen2.5:7b`) without warning the user that standard instruct models fail dual-architecture detection.
3. **Apple Silicon PyTorch Rule**: On macOS `arm64` (M1/M2/M3/M4/M5), keep `judge_device = "cpu"` (or `"auto"`, which resolves to `"cpu"` on Apple Silicon). Do **not** force `mps` for ModernBERT/DeBERTa — Metal MPS stalls on long batched DeBERTa/ModernBERT passes.
4. **Sequential RAM Safety**: Never run Ollama inference simultaneously with PyTorch detector inference. The backend handles `keep_alive=0` unloading automatically.
5. **Confirm Passing Verification (Step 5)** before telling the user deployment is complete.

---

## 1. Preflight Environment Probe (Read-Only)

Run the single probe block matching the host OS.

### macOS / Linux
```bash
echo "OS=$(uname -s) ARCH=$(uname -m)"
if [[ "$(uname -s)" == "Darwin" ]]; then
  echo "RAM_GB=$(sysctl -n hw.memsize | awk '{printf "%.1f", $1/1024/1024/1024}')"
  echo "CPU=$(sysctl -n machdep.cpu.brand_string)"
else
  echo "RAM_GB=$(awk '/MemTotal/ {printf "%.1f", $2/1024/1024}' /proc/meminfo)"
fi
echo "FREE_DISK_GB=$(df -Pk . | awk 'NR==2 {printf "%.1f", $4/1024/1024}')"
echo "PYTHON=$(which python3 2>/dev/null || echo MISSING) $(python3 --version 2>/dev/null || true)"
echo "OLLAMA=$(which ollama 2>/dev/null || ls $HOME/.local/bin/ollama /opt/homebrew/bin/ollama /usr/local/bin/ollama 2>/dev/null | head -n1 || echo MISSING)"
command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi --query-gpu=name,memory.total --format=csv,noheader || echo "NVIDIA=NONE"
command -v swiftc >/dev/null 2>&1 && echo "SWIFTC=OK" || echo "SWIFTC=MISSING"
```

### Windows (PowerShell)
```powershell
$ram = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 1)
$disk = [math]::Round((Get-PSDrive -Name (Get-Location).Drive.Name).Free / 1GB, 1)
Write-Host "OS=Windows ARCH=$env:PROCESSOR_ARCHITECTURE RAM_GB=$ram FREE_DISK_GB=$disk"
Write-Host "PYTHON=$((Get-Command python -ErrorAction SilentlyContinue).Source) $(python --version 2>$null)"
Write-Host "OLLAMA=$((Get-Command ollama -ErrorAction SilentlyContinue).Source)"
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { nvidia-smi --query-gpu=name,memory.total --format=csv,noheader } else { Write-Host "NVIDIA=NONE" }
```

---

## 2. Deterministic Hardware → Model Tier Decision Tree

Choose the exact tier from the preflight output:

| Condition | Selected Tier | Primary Humanizer Model | Companion Models | Min Free Disk |
| :--- | :---: | :--- | :--- | :---: |
| `RAM_GB < 10` (or `FREE_DISK_GB < 12`) | `lite` (`Q2_K`) | `hf.co/abacusai/Smaug-Humanizer-GGUF:Q2_K` (4.6 GB) | `qwen3.5:2b` (1.9 GB) + `qwen3-embedding:0.6b` (0.6 GB) | **11 GB** |
| `10 <= RAM_GB < 14` OR NVIDIA VRAM `6–9 GB` | `lite` | `hf.co/abacusai/Smaug-Humanizer-GGUF:Q3_K_M` (5.8 GB) | `qwen3.5:2b` (1.9 GB) + `qwen3-embedding:0.6b` (0.6 GB) | **13 GB** |
| `14 <= RAM_GB < 24` OR NVIDIA VRAM `10–15 GB` | `balanced` | `hf.co/abacusai/Smaug-Humanizer-GGUF:Q4_K_M` (7.4 GB) | `qwen3.5:4b` (3.4 GB) + `qwen3-embedding:0.6b` (0.6 GB) | **16 GB** |
| `RAM_GB >= 24` (Apple Silicon) OR NVIDIA VRAM `>= 16 GB` | `pro` | `hf.co/abacusai/Smaug-Humanizer-GGUF:Q6_K` (9.8 GB) | `qwen3.5:4b` (3.4 GB) + `qwen3-embedding:0.6b` (0.6 GB) | **19 GB** |

> **Disk-space gate**: If `FREE_DISK_GB < Min Free Disk`, pause and ask the user whether to free disk space or use `--tier lite` with `Q2_K` (~4.6 GB). Never fill the user's boot drive to 100%.

---

## 3. Dependency & Environment Installation

### 3.1 Ensure Ollama Is Installed & Running
- **If `OLLAMA=MISSING`**:
  - **macOS**: Install via Homebrew (`brew install ollama`) or ask the user to install from `https://ollama.com/download`.
  - **Linux**: `curl -fsSL https://ollama.com/install.sh | sh` (ask user consent if sudo is required).
  - **Windows**: `winget install Ollama.Ollama` or ask the user to run the official installer from `https://ollama.com/download`.
- **Start Ollama daemon if not listening on `127.0.0.1:11434`**:
  - macOS/Linux: `nohup ollama serve >/dev/null 2>&1 & sleep 2`
  - Windows: `Start-Process ollama -ArgumentList "serve" -WindowStyle Hidden; Start-Sleep 2`

### 3.2 Run Idempotent Project Setup

From the repository root:

#### macOS / Linux
```bash
chmod +x scripts/setup.sh scripts/build_macos_app.sh launch.py
./scripts/setup.sh --tier <lite|balanced|pro>
```
If `RAM_GB < 10`, also pin `Q2_K`:
```bash
./.venv/bin/python -m core.cli set-tier lite --humanizer hf.co/abacusai/Smaug-Humanizer-GGUF:Q2_K --pull
```

#### Windows (PowerShell)
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -Tier <lite|balanced|pro>
```

### 3.3 Pre-Warm Local Dual-Architecture Detectors (Optional Recommended)
The first time `Vanguard` (~1.6 GB) and `Tropa-Mini` (~1.7 GB) run, `transformers` downloads them to `~/.cache/huggingface/hub`. Pre-warming them avoids first-click wait:
```bash
./.venv/bin/python -c '
from core.local_judge import LocalDetectorJudge
j = LocalDetectorJudge(use_binoculars=False)
print("Self-score:", j.score("The laboratory apparatus measured a steady current of 17.0 mA across the 220 ohm resistor."))
j.close()
'
```
*(On Windows, replace `./.venv/bin/python` with `.\.venv\Scripts\python.exe`.)*

---

## 4. Install Desktop & Application Shortcuts (Required for End-User Usability)

`setup.sh` and `setup.ps1` run shortcut installation automatically at Step `[5/5]`. If you ran manual setup steps or skipped shortcuts, explicitly create double-clickable shortcuts so the user never has to open a terminal again:

```bash
# macOS / Linux (creates /Applications/HumanProse Studio.app + Desktop alias, or Linux XDG .desktop)
./.venv/bin/python -m core.cli install-shortcut --json

# Windows PowerShell (creates Start Menu + Desktop .lnk via pythonw.exe with no console window)
.\.venv\Scripts\python.exe -m core.cli install-shortcut --json
```

- On **macOS**, `install-shortcut` automatically compiles the native Swift `WKWebView` app if `swiftc` is present, and seamlessly falls back to a zero-Xcode `.app` launcher bundle if `swiftc` is missing.
- On **Windows**, it creates console-free `.lnk` shortcuts in both **Desktop** and **Start Menu** using `assets/icon.ico`.
- On **Linux**, it creates `~/.local/share/applications/humanprose-studio.desktop` and `~/Desktop/HumanProse Studio.desktop` using `assets/icon.svg`.

To launch immediately after verification:
- macOS: `open "/Applications/HumanProse Studio.app"` (or `open "$HOME/Applications/HumanProse Studio.app"`)
- Windows: `Start-Process "$env:USERPROFILE\Desktop\HumanProse Studio.lnk"`
- Linux: `./.venv/bin/python launch.py`

---

## 5. Mandatory Automated Verification Assertions

Run ALL three checks before reporting success to the user:

1. **Doctor Check (must exit `0` and print `"ok": true`)**:
   ```bash
   ./.venv/bin/python -m core.cli doctor
   ```
   Verify in JSON output:
   - `"ollama_running": true`
   - `"checks.humanizer_ready": true`
   - `"checks.entity_lock_self_test": true`

2. **Hardware & Config Check**:
   ```bash
   ./.venv/bin/python -m core.cli hardware --json
   ```
   Confirm `active_config.humanizer_model` matches the chosen tier and `judge_device` is `"cpu"` or `"auto"` on Apple Silicon.

3. **Live HTTP Health + Hardware API Probe** (start server briefly if not already running):
   ```bash
   ./.venv/bin/python -c '
   import json, subprocess, sys, time, urllib.request
   p = subprocess.Popen([sys.executable, "app/server.py", "--host", "127.0.0.1", "--port", "18499"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
   try:
       for _ in range(30):
           try:
               h = json.loads(urllib.request.urlopen("http://127.0.0.1:18499/api/health", timeout=1).read())
               hw = json.loads(urllib.request.urlopen("http://127.0.0.1:18499/api/hardware", timeout=1).read())
               assert h["ok"] is True and hw["hardware"]["ram_gb"] > 0
               print("HTTP_PROBE_PASS:", h["ollama"]["active_config"]["humanizer_model"])
               break
           except Exception:
               time.sleep(0.25)
       else:
           raise RuntimeError("Health probe timed out")
   finally:
       p.terminate()
       p.wait(timeout=5)
   '
   ```

---

## 6. Deterministic Troubleshooting Table

| Symptom | Root Cause | Automated Recovery |
| :--- | :--- | :--- |
| `ollama: command not found` on macOS despite Ollama.app installed | Binary not symlinked to `PATH` | Check `/Applications/Ollama.app/Contents/Resources/ollama` or `$HOME/.local/bin/ollama`; `core/hardware.py` auto-checks both. |
| HuggingFace download slow / TLS timeout in restricted networks | Direct access to `huggingface.co` throttled | Export `HF_ENDPOINT=https://hf-mirror.com` before running Step 3.3, then unset if unnecessary. |
| PyTorch hangs indefinitely during Stage 4 on Mac M1–M5 | `judge_device` forced to `mps` | Run `./.venv/bin/python -m core.cli set-tier <tier> --judge-device cpu`. |
| `Out of memory` or severe swap during generation on 8 GB Mac | `Q4_K_M` (7.4 GB) exceeds usable unified RAM | Switch to `Q2_K` (4.6 GB): `./.venv/bin/python -m core.cli set-tier lite --humanizer hf.co/abacusai/Smaug-Humanizer-GGUF:Q2_K --pull`. |
| `swiftc not found` during `build_macos_app.sh` | Xcode CLT not installed | Do **not** block deployment; launch directly via `./.venv/bin/python launch.py` (identical UI in Safari/Chrome) and note Xcode CLT is optional. |
| `pip install torch` fails on Python 3.14+ | Newer Python lacks prebuilt PyTorch wheels | Use Python 3.11, 3.12, or 3.13 (`PYTHON_BIN=python3.12 ./scripts/setup.sh`). |
| Windows PowerShell blocks `setup.ps1` | Execution policy restriction | Always invoke with `powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1`. |

---

## 7. Final Handoff Summary Template (What to Tell the User)

Once Step 5 passes, report concisely:
1. Detected hardware (`OS`, `RAM/VRAM`) and chosen tier + models.
2. Exact created shortcut locations (e.g. `/Applications/HumanProse Studio.app` + Desktop shortcut on macOS; Desktop & Start Menu shortcuts on Windows; Application Menu + Desktop on Linux) so the user can double-click to launch immediately.
3. Remind the user they can switch tiers or pull other models anytime inside the app via the top-right **「模型与设备」** button.
