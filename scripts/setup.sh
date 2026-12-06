#!/usr/bin/env bash
set -euo pipefail

# HumanProse Studio one-command setup for macOS and Linux.
# Options:
#   --tier lite|balanced|pro   Force a specific hardware model tier (default: auto-detect)
#   --skip-models              Skip downloading Ollama models (can download later inside UI)
#   --no-shortcut              Skip creating desktop / Applications / app-menu shortcuts
#   --no-desktop               Install app launcher only (do not place alias on Desktop)
#   --build-app                (Kept for compatibility; macOS .app is now built automatically)

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
TIER_OVERRIDE=""
SKIP_MODELS=0
INSTALL_SHORTCUT=1
NO_DESKTOP=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --tier) TIER_OVERRIDE="$2"; shift 2 ;;
    --skip-models) SKIP_MODELS=1; shift ;;
    --no-shortcut) INSTALL_SHORTCUT=0; shift ;;
    --no-desktop) NO_DESKTOP=1; shift ;;
    --build-app) INSTALL_SHORTCUT=1; shift ;;
    *) echo "Unknown argument: $1"; exit 1 ;;
  esac
done

cd "$REPO_ROOT"

PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "[ERROR] python3 not found. Please install Python 3.10+ first."
  exit 1
fi

echo "[1/4] Creating Python virtual environment (.venv)..."
if [[ ! -d ".venv" ]]; then
  "$PYTHON_BIN" -m venv .venv
fi
VENV_PY="$REPO_ROOT/.venv/bin/python"
"$VENV_PY" -m pip install --upgrade pip -q

echo "[2/4] Installing Python dependencies..."
"$VENV_PY" -m pip install -r requirements.txt

echo "[3/4] Detecting local hardware and configuring optimal model tier..."
if [[ -n "$TIER_OVERRIDE" ]]; then
  "$VENV_PY" -m core.cli set-tier "$TIER_OVERRIDE" >/dev/null
fi
"$VENV_PY" -m core.cli hardware

if [[ "$SKIP_MODELS" -eq 0 ]]; then
  echo "[4/4] Checking Ollama and pulling recommended local models..."
  if command -v ollama >/dev/null 2>&1; then
    if ! curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
      nohup ollama serve >/dev/null 2>&1 &
      sleep 2
    fi
    REC_TIER="$("$VENV_PY" -c 'from core.hardware import load_config; print(load_config()["tier"])')"
    HUM_MDL="$("$VENV_PY" -c 'from core.hardware import load_config; print(load_config()["humanizer_model"])')"
    RE_MDL="$("$VENV_PY" -c 'from core.hardware import load_config; print(load_config()["reorder_model"])')"
    EMB_MDL="$("$VENV_PY" -c 'from core.hardware import load_config; print(load_config()["embed_model"])')"
    echo "Selected tier: $REC_TIER"
    echo "  Pulling $HUM_MDL ..."
    ollama pull "$HUM_MDL"
    echo "  Pulling $RE_MDL ..."
    ollama pull "$RE_MDL"
    echo "  Pulling $EMB_MDL ..."
    ollama pull "$EMB_MDL"
  else
    echo "[WARN] Ollama is not installed yet. Install it from https://ollama.com/download"
    echo "       Then launch HumanProse Studio and click '模型与设备' to download models with 1 click."
  fi
else
  echo "[4/4] Skipped Ollama model pull (--skip-models)."
fi

if [[ "$INSTALL_SHORTCUT" -eq 1 ]]; then
  echo "[5/5] Creating desktop & application launcher shortcuts..."
  if [[ "$NO_DESKTOP" -eq 1 ]]; then
    "$VENV_PY" -m core.cli install-shortcut --no-desktop
  else
    "$VENV_PY" -m core.cli install-shortcut
  fi
fi

echo ""
echo "Setup complete!"
echo "  Double-click shortcut : HumanProse Studio (Applications / Desktop / App Menu)"
echo "  Or run from terminal  : ./.venv/bin/python launch.py"
echo "  Run diagnostics       : ./.venv/bin/python -m core.cli doctor"
