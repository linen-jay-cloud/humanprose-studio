# HumanProse Studio

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/linen-jay-cloud/humanprose-studio?color=16a34a)](https://github.com/linen-jay-cloud/humanprose-studio/releases)
[![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Windows%20%7C%20Linux-111827)](#quick-start-for-humans--人类快速上手)
[![Privacy](https://img.shields.io/badge/Privacy-100%25%20Local%20Offline-0ea5e9)](#key-features)
[![UI Languages](https://img.shields.io/badge/UI%20Languages-8%20(incl.%20RTL)-7c3aed)](#key-features)

**100% Local, Hardware-Adaptive Academic Prose Naturalisation & Dual-Architecture AI-Detector Evaluation Workbench**

HumanProse Studio is an open-source, fully offline desktop and web workbench for improving the natural voice, rhythm, and readability of AI-assisted English drafts while strictly protecting every factual number, physical unit, citation, and technical identifier.

<p align="center">
  <img src="assets/screenshot.png" alt="HumanProse Studio Desktop Interface" width="100%" />
</p>

> **Using an AI coding assistant (Claude Code, Cursor, Antigravity, Codex, Windsurf)?**
> Copy this prompt to your AI assistant and it will inspect your computer, pick the right model tier for your RAM/GPU, install dependencies, create Desktop/App shortcuts, and verify everything automatically:
>
> ```text
> Please read AGENT_DEPLOY.md in this repository first, inspect my machine's OS/RAM/GPU, choose the optimal model tier, deploy HumanProse Studio locally with desktop shortcuts, and run the doctor verification checks until everything passes.
> ```
>
> 中文一键部署提示词（直接发给你的 AI 助手）：
> ```text
> 请先完整阅读本仓库的 AGENT_DEPLOY.md，根据我这台电脑的系统、内存和显卡自动选择合适的本地模型档位，帮我完成 HumanProse Studio 的安装部署、自动创建桌面快捷方式，并跑通 doctor 自检后启动软件。
> ```

---

## Key Features

- **100% Local & Private**: Zero text ever leaves your computer. Generation runs locally via [Ollama](https://ollama.com); evaluation runs locally via PyTorch.
- **Hardware-Adaptive Model Selection (`Lite / Balanced / Pro / Custom`)**:
  - Automatically detects Apple Silicon unified memory, NVIDIA GPU VRAM, or CPU RAM.
  - Selects the optimal quantization of the empirically validated non-instruct base humanizer (`Smaug-Humanizer-GGUF`) plus companion models.
  - Includes an in-app **Hardware & Models (模型与设备)** modal with one-click model downloads, live progress tracking, and custom Ollama model support.
- **Anti-Fragmentation Context Engine**:
  - Parses plain text, Markdown (`#` / `##` / `###`), numbered section headings, `.docx`, and highlighted diagnostic `.pdf` reports (automatically freezing already-clean white paragraphs).
  - Packs choppy short paragraphs (`< 90` words) into continuous `~160–235` word context windows so the local model never rewrites isolated 40-word fragments.
- **Dual-Architecture Local Evaluation Gate**:
  - **Vanguard** (`ShantanuT01/vanguard-ai-text-detector`, ModernBERT-large) — binary AI vs human classifier.
  - **Tropa-Mini** (`wasitaigeneratedcom/tropa-mini-ai-text-detector`, DeBERTa-v3-large, 4-class `human / ai / ai_edited / humanized`) — catches paraphraser artifacts.
  - **Binoculars** (`Qwen/Qwen2.5-0.5B` base vs instruct, optional via CLI) — zero-shot cross-perplexity ratio.
  - Strictly unloads Ollama weights (`keep_alive=0`) before loading PyTorch detectors so even 8–16 GB laptops run safely without OOM.
- **Deterministic STEM Entity & Fact Lock (`0` Distortion, `0` Fabricated Stats)**:
  - Protects every number, SI unit, unit capitalization (`m/s` vs `M/s`, `mm` vs `MM`), citation (`[1]`), Figure/Equation reference, and hardware ID.
  - Recognises written-out number equivalence (`ten ↔ 10`, `fifteen ↔ 15`) while hard-blocking any fabricated statistics, percentages, currencies, or years not present in the source.
- **Safe OOXML `.docx` Export**: Preserves Word styles/formatting and validates `word/document.xml` integrity with SHA-256 verification.
- **Cross-Platform, Auto-Shortcuts & 8-Language UI**: Works on **macOS**, **Windows**, and **Linux** — setup automatically installs double-clickable Desktop & Applications / Start Menu shortcuts (no black console window on Windows, native or zero-Xcode `.app` on macOS, XDG `.desktop` on Linux), with instant switching across **中文, English, 日本語, 한국어, Русский, Español, Français, and العربية (with full RTL layout)**.

---

## Architecture Overview

```mermaid
flowchart LR
    In["Input (.txt / .md / .docx / Report .pdf)"] --> Parse["Structure & Heading Parser + White-Block Freeze"]
    Parse --> Pack["Anti-Fragmentation Context Packing (~160-235w)"]
    Pack --> Gen["Local Non-Instruct Humanizer (Ollama: Smaug-Humanizer Q2/Q3/Q4/Q6/Q8)"]
    Gen --> Unload["Unload Ollama Weights (keep_alive=0, RAM Guard)"]
    Unload --> Judge["Local Dual-Architecture Judge (Vanguard + Tropa-Mini)"]
    Judge --> Lock["Deterministic STEM Entity Lock (0 Lost / 0 Fabricated Numbers)"]
    Lock --> Rescue{"Strict Green Gate Pass?"}
    Rescue -- "No (Auto-Rescue)" --> Gen
    Rescue -- "Yes" --> Out["Best-of-N UI + Safe OOXML .docx / .txt Export"]
```

---

## Hardware Tiers & Local Models

> **Why `Smaug-Humanizer` instead of general instruct LLMs?**
> Standard RLHF instruct models (`Llama-Instruct`, `Qwen-Instruct`, `Gemma-Instruct`) share a tight token probability ridge that modern neural detectors flag easily. `Smaug-Humanizer` is fine-tuned from a **non-instruct pretrained base checkpoint (`Gemma-4-12B`)** on pre-2021 human prose, producing genuine human burstiness without training against any detector.

| Tier | Recommended Hardware | Primary Humanizer (Ollama) | Reorder / Embedding | Judge Device |
| :--- | :--- | :--- | :--- | :--- |
| **Lite** | 8–12 GB RAM / 6–8 GB VRAM | `hf.co/abacusai/Smaug-Humanizer-GGUF:Q3_K_M` (~5.8 GB; `Q2_K` ~4.6 GB fallback) | `qwen3.5:2b` + `qwen3-embedding:0.6b` | CPU (sequential RAM guard) |
| **Balanced (Default)** | 16 GB Unified RAM (Apple Silicon M1–M5) / 10–12 GB VRAM | `hf.co/abacusai/Smaug-Humanizer-GGUF:Q4_K_M` (~7.4 GB) | `qwen3.5:4b` + `qwen3-embedding:0.6b` | CPU on Apple Silicon / CUDA on NVIDIA |
| **Pro** | 24–32+ GB RAM / 16–24 GB VRAM | `hf.co/abacusai/Smaug-Humanizer-GGUF:Q6_K` (~9.8 GB; `Q8_0` ~12.7 GB optional) | `qwen3.5:4b` + `qwen3-embedding:0.6b` | CPU on Apple Silicon / CUDA on NVIDIA |
| **Custom** | Any hardware | Any locally installed Ollama model via UI **模型与设备** drawer | User configurable | `auto / cpu / cuda` |

---

## Quick Start (For Humans / 人类快速上手)

### Prerequisites
1. **Python 3.10+**
2. **[Ollama](https://ollama.com/download)** installed locally
3. **10–18 GB free disk space** (for local model weights + cached HuggingFace detectors)

### macOS & Linux
```bash
git clone https://github.com/linen-jay-cloud/humanprose-studio.git
cd humanprose-studio

# Auto-detect RAM/GPU, create .venv, install dependencies, pull the recommended model tier,
# and automatically install double-clickable Applications/App-Menu + Desktop shortcuts:
./scripts/setup.sh
```

- **macOS**: Double-click **`HumanProse Studio`** in `/Applications` or on your **Desktop** (automatically compiles the native `WKWebView` app if Xcode CLT is present, or creates a zero-Xcode `.app` launcher bundle automatically!).
- **Linux**: Launch **`HumanProse Studio`** directly from your Application Menu or Desktop, or run `./.venv/bin/python launch.py`.

### Windows (PowerShell)
```powershell
git clone https://github.com/linen-jay-cloud/humanprose-studio.git
cd humanprose-studio

# Auto-detect RAM / NVIDIA VRAM, install everything, and create Desktop + Start Menu shortcuts:
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1
```
Then simply double-click **`HumanProse Studio`** on your **Desktop** or **Start Menu** (runs via `pythonw.exe` with no black console window).

*(Pass `--no-shortcut` / `-NoShortcut` if you prefer terminal-only usage, or recreate shortcuts anytime via `python -m core.cli install-shortcut`.)*

### Fast Install Without Pre-Downloading Models
If you prefer to pick and download models visually inside the app UI:
```bash
./scripts/setup.sh --skip-models
./.venv/bin/python launch.py
# Then click "模型与设备" in the top bar -> pick your tier -> click "一键下载当前档位缺失模型"
```

---

## CLI Reference

```bash
# Detect hardware & recommended tier
./.venv/bin/python -m core.cli hardware

# Full JSON diagnostics & Entity Lock self-test
./.venv/bin/python -m core.cli doctor

# Switch tier or custom models (add --pull to download immediately)
./.venv/bin/python -m core.cli set-tier lite --pull
./.venv/bin/python -m core.cli set-tier pro --humanizer hf.co/abacusai/Smaug-Humanizer-GGUF:Q8_0

# Score a draft locally with Vanguard + Tropa-Mini (+ optional --binoculars)
./.venv/bin/python -m core.cli judge --file draft.txt

# Verify zero numerical/unit distortion between original and edited prose
./.venv/bin/python -m core.cli verify-lock original.txt edited.txt

# Create or refresh Desktop + Applications / Start Menu shortcuts (macOS / Windows / Linux)
./.venv/bin/python -m core.cli install-shortcut
```

---

## Community Benchmarks & Feedback (欢迎提交匿名实测反馈!)

Because running paid external evaluations across every discipline and hardware configuration is expensive for one person, **real-world community feedback is the #1 way to make HumanProse Studio better for everyone**:

- See verified results and open test priorities in **[BENCHMARKS.md](BENCHMARKS.md)**.
- **Zero-prose, 3-second submission**: After running any draft inside HumanProse Studio, click **`📊 Share Metrics` (`反馈实测数据`)** at the bottom-right of the output pane. It generates an **anonymized numeric metrics card** (0 characters of your document text!) and opens a pre-filled [Benchmark Report Form](https://github.com/linen-jay-cloud/humanprose-studio/issues/new?template=benchmark_report.yml).
- Want to discuss custom quantizations, 8 GB laptops, NVIDIA CUDA speedups, or domain tips? Join **[GitHub Discussions](https://github.com/linen-jay-cloud/humanprose-studio/discussions)**!

---

## Third-Party Models & Attribution

Model weights are **not** bundled in this repository; they are downloaded directly from Ollama / HuggingFace under their respective upstream licenses:
- **Smaug-Humanizer** (`abacusai/Smaug-Humanizer-GGUF`, Gemma-4-12B base) — subject to Gemma Terms of Use
- **Vanguard AI Text Detector** (`ShantanuT01/vanguard-ai-text-detector`, ModernBERT-large)
- **Tropa-Mini AI Text Detector** (`wasitaigeneratedcom/tropa-mini-ai-text-detector`, DeBERTa-v3-large)
- **Qwen3.5 & Qwen3-Embedding** (`qwen3.5`, `qwen3-embedding:0.6b`)

## Responsible Use & Academic Integrity

HumanProse Studio is released under the **MIT License** as an educational and research tool for studying statistical properties of neural text detectors, preserving scientific/engineering fidelity during copy-editing, and improving natural clarity in self-authored writing. Users are solely responsible for complying with their institution's or publisher's AI-use and disclosure policies. Never use automated tools to misrepresent authorship or violate academic integrity rules.
