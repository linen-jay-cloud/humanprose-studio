#!/usr/bin/env python3
"""
Cross-platform hardware detection, adaptive model-tier recommendation,
and persistent user configuration for HumanProse Studio.

Supports macOS (Apple Silicon / Intel), Windows (CPU / NVIDIA CUDA), and Linux (CPU / NVIDIA CUDA)
using Python standard library only (zero third-party runtime requirements).
"""
from __future__ import annotations

import ctypes
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
if not DEFAULT_OLLAMA_URL.startswith("http"):
    DEFAULT_OLLAMA_URL = f"http://{DEFAULT_OLLAMA_URL}"

CONFIG_PATH = Path(
    os.environ.get(
        "HUMANPROSE_CONFIG",
        Path.home() / ".config" / "humanprose-studio" / "config.json",
    )
).expanduser()

# Empirically validated non-instruct humanizer quantizations + companion models by hardware tier
MODEL_TIERS: dict[str, dict[str, Any]] = {
    "lite": {
        "id": "lite",
        "name": "Lite (8–12 GB RAM / 6–8 GB VRAM)",
        "label_zh": "轻量档（8–12 GB 内存 / 6–8 GB 显存）",
        "min_ram_gb": 8,
        "recommended_for": "8–12 GB MacBook Air, 8 GB laptops, or 6–8 GB GPUs",
        "humanizer_model": "hf.co/abacusai/Smaug-Humanizer-GGUF:Q3_K_M",
        "humanizer_size_gb": 5.8,
        "alt_humanizer_models": [
            {"id": "hf.co/abacusai/Smaug-Humanizer-GGUF:Q2_K", "size_gb": 4.6, "note": "Ultra-compact 8 GB RAM fallback"},
            {"id": "hf.co/abacusai/Smaug-Humanizer-GGUF:Q3_K_M", "size_gb": 5.8, "note": "Best quality under 6 GB"},
        ],
        "reorder_model": "qwen3.5:2b",
        "reorder_size_gb": 1.9,
        "embed_model": "qwen3-embedding:0.6b",
        "embed_size_gb": 0.6,
        "judge_device": "cpu",
        "default_samples": 3,
        "default_binoculars": False,
        "notes_zh": "使用非指令 Gemma-4-12B 底座 Q3_K_M 量化版，兼顾低内存占用与自然人类文本分布效果；检测器严格串行 CPU 加载避免爆内存。",
    },
    "balanced": {
        "id": "balanced",
        "name": "Balanced (16 GB RAM / 10–12 GB VRAM)",
        "label_zh": "均衡档（推荐 · 16 GB 统一内存 / 10–12 GB 显存）",
        "min_ram_gb": 14,
        "recommended_for": "16 GB Apple Silicon (M1–M5), 16 GB laptops, or RTX 3060/4070 12 GB",
        "humanizer_model": "hf.co/abacusai/Smaug-Humanizer-GGUF:Q4_K_M",
        "humanizer_size_gb": 7.4,
        "alt_humanizer_models": [
            {"id": "hf.co/abacusai/Smaug-Humanizer-GGUF:Q4_K_M", "size_gb": 7.4, "note": "Empirically validated sweet spot"},
            {"id": "hf.co/abacusai/Smaug-Humanizer-GGUF:Q3_K_M", "size_gb": 5.8, "note": "Faster with lower memory headroom"},
        ],
        "reorder_model": "qwen3.5:4b",
        "reorder_size_gb": 3.4,
        "embed_model": "qwen3-embedding:0.6b",
        "embed_size_gb": 0.6,
        "judge_device": "auto",
        "default_samples": 3,
        "default_binoculars": False,
        "notes_zh": "实测性价比最高档位：Smaug-Humanizer Q4_K_M + 双架构检测，生成完自动卸载 12B 权重再加载检测器，16 GB 内存零卡顿。",
    },
    "pro": {
        "id": "pro",
        "name": "Pro (24–32 GB+ RAM / 16 GB+ VRAM)",
        "label_zh": "高精档（24–32 GB+ 内存 / 16 GB+ 显存）",
        "min_ram_gb": 24,
        "recommended_for": "24–64 GB Apple Silicon Pro/Max/Ultra or RTX 4080/4090/5090 (16–24 GB VRAM)",
        "humanizer_model": "hf.co/abacusai/Smaug-Humanizer-GGUF:Q6_K",
        "humanizer_size_gb": 9.8,
        "alt_humanizer_models": [
            {"id": "hf.co/abacusai/Smaug-Humanizer-GGUF:Q6_K", "size_gb": 9.8, "note": "Near-lossless quantization"},
            {"id": "hf.co/abacusai/Smaug-Humanizer-GGUF:Q8_0", "size_gb": 12.7, "note": "Full 8-bit fidelity (32 GB+ RAM)"},
            {"id": "hf.co/abacusai/Smaug-Humanizer-GGUF:Q4_K_M", "size_gb": 7.4, "note": "Fastest 12B option"},
        ],
        "reorder_model": "qwen3.5:4b",
        "reorder_size_gb": 3.4,
        "embed_model": "qwen3-embedding:0.6b",
        "embed_size_gb": 0.6,
        "judge_device": "auto",
        "default_samples": 4,
        "default_binoculars": False,
        "notes_zh": "更高精度 Q6_K/Q8_0 量化与更高并行采样数；NVIDIA 16 GB+ 显存可自动加速本地检测器，Apple Silicon 保持 CPU 避免 Metal 阻塞。",
    },
}

VERIFIED_HUMANIZER_KEYWORDS = (
    "smaug-humanizer",
    "jialinyyzz/humanizer",
)


def is_verified_humanizer(model_name: str) -> bool:
    low = (model_name or "").lower()
    return any(k in low for k in VERIFIED_HUMANIZER_KEYWORDS)


def _detect_ram_gb() -> float:
    sys_name = platform.system()
    try:
        if sys_name == "Darwin":
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=3).strip()
            return round(int(out) / (1024 ** 3), 1)
        if sys_name == "Linux":
            with open("/proc/meminfo", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        kb = int(line.split()[1])
                        return round(kb / (1024 ** 2), 1)
        if sys_name == "Windows":
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return round(stat.ullTotalPhys / (1024 ** 3), 1)
    except Exception:
        pass
    return 16.0


def _detect_cpu_name() -> str:
    sys_name = platform.system()
    try:
        if sys_name == "Darwin":
            return subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True, timeout=3).strip()
        if sys_name == "Linux":
            with open("/proc/cpuinfo", encoding="utf-8") as f:
                for line in f:
                    if line.lower().startswith("model name"):
                        return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or platform.machine()


def _detect_nvidia_gpu() -> dict[str, Any] | None:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return None
    try:
        out = subprocess.check_output(
            [smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            text=True,
            timeout=4,
            stderr=subprocess.DEVNULL,
        ).strip()
        if not out:
            return None
        first = out.splitlines()[0].split(",")
        name = first[0].strip()
        vram_gb = round(float(first[1].strip()) / 1024.0, 1) if len(first) > 1 else 0.0
        return {"name": name, "vram_gb": vram_gb}
    except Exception:
        return None


def detect_hardware() -> dict[str, Any]:
    sys_name = platform.system()
    arch = platform.machine().lower()
    ram_gb = _detect_ram_gb()
    cpu_name = _detect_cpu_name()
    is_apple_silicon = (sys_name == "Darwin" and arch in ("arm64", "aarch64"))
    nvidia = _detect_nvidia_gpu()

    # Effective accelerator budget: unified RAM on Apple Silicon, VRAM on NVIDIA, else system RAM
    if is_apple_silicon:
        accel = f"Apple Silicon Unified Memory ({ram_gb:.0f} GB)"
        effective_gb = ram_gb
    elif nvidia:
        accel = f"NVIDIA {nvidia['name']} ({nvidia['vram_gb']:.1f} GB VRAM)"
        effective_gb = max(nvidia["vram_gb"], ram_gb * 0.5)
    else:
        accel = f"CPU Only ({ram_gb:.0f} GB RAM)"
        effective_gb = ram_gb

    if is_apple_silicon:
        if ram_gb >= 24:
            rec_tier = "pro"
        elif ram_gb >= 14:
            rec_tier = "balanced"
        else:
            rec_tier = "lite"
    elif nvidia:
        if nvidia["vram_gb"] >= 16 and ram_gb >= 20:
            rec_tier = "pro"
        elif nvidia["vram_gb"] >= 10 or ram_gb >= 16:
            rec_tier = "balanced"
        else:
            rec_tier = "lite"
    else:
        rec_tier = "pro" if ram_gb >= 28 else ("balanced" if ram_gb >= 15 else "lite")

    # Recommended PyTorch device for Vanguard + Tropa-Mini:
    # Always CPU on Apple Silicon (avoids ModernBERT/DeBERTa Metal MPS kernel stalls);
    # CUDA on NVIDIA when VRAM >= 10 GB and torch.cuda is available.
    rec_judge_device = "cuda" if (nvidia and nvidia["vram_gb"] >= 10) else "cpu"

    return {
        "os": sys_name,
        "os_version": platform.release(),
        "arch": arch,
        "cpu": cpu_name,
        "ram_gb": ram_gb,
        "is_apple_silicon": is_apple_silicon,
        "nvidia_gpu": nvidia,
        "accelerator_summary": accel,
        "effective_budget_gb": round(effective_gb, 1),
        "recommended_tier": rec_tier,
        "recommended_judge_device": rec_judge_device,
    }


def resolve_judge_device(requested: str | None = None, hw: dict[str, Any] | None = None) -> str:
    req = (requested or "auto").lower().strip()
    if req in ("cpu", "cuda", "mps"):
        return req
    info = hw or detect_hardware()
    if info["is_apple_silicon"]:
        return "cpu"
    if info.get("nvidia_gpu") and info["nvidia_gpu"].get("vram_gb", 0) >= 10:
        try:
            import torch
            if torch.cuda.is_available():
                return "cuda"
        except Exception:
            pass
    return "cpu"


def default_config_for_hardware(hw: dict[str, Any] | None = None) -> dict[str, Any]:
    info = hw or detect_hardware()
    tier_id = info["recommended_tier"]
    tier = MODEL_TIERS[tier_id]
    return {
        "tier": tier_id,
        "humanizer_model": tier["humanizer_model"],
        "reorder_model": tier["reorder_model"],
        "embed_model": tier["embed_model"],
        "judge_device": tier["judge_device"],
        "ollama_url": DEFAULT_OLLAMA_URL,
    }


def load_config(installed_models: list[str] | None = None) -> dict[str, Any]:
    hw = detect_hardware()
    cfg = default_config_for_hardware(hw)
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for k in ("tier", "humanizer_model", "reorder_model", "embed_model", "judge_device", "ollama_url"):
                    if saved.get(k):
                        cfg[k] = str(saved[k]).strip()
        except Exception:
            pass
    elif installed_models:
        # First-run convenience: prefer exact tier default if already installed, else any installed verified humanizer
        if cfg["humanizer_model"] not in installed_models:
            for m in installed_models:
                if is_verified_humanizer(m):
                    cfg["humanizer_model"] = m
                    break
        if cfg["reorder_model"] not in installed_models:
            for m in installed_models:
                if m.startswith("qwen3.5:"):
                    cfg["reorder_model"] = m
                    break
    # Environment variable overrides for CI / headless / agent automation
    if os.environ.get("HUMANPROSE_HUMANIZER_MODEL"):
        cfg["humanizer_model"] = os.environ["HUMANPROSE_HUMANIZER_MODEL"].strip()
    if os.environ.get("HUMANPROSE_REORDER_MODEL"):
        cfg["reorder_model"] = os.environ["HUMANPROSE_REORDER_MODEL"].strip()
    if os.environ.get("HUMANPROSE_EMBED_MODEL"):
        cfg["embed_model"] = os.environ["HUMANPROSE_EMBED_MODEL"].strip()
    if os.environ.get("HUMANPROSE_JUDGE_DEVICE"):
        cfg["judge_device"] = os.environ["HUMANPROSE_JUDGE_DEVICE"].strip()
    if os.environ.get("OLLAMA_HOST"):
        cfg["ollama_url"] = DEFAULT_OLLAMA_URL
    return cfg


def save_config(updates: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    if updates.get("tier") in MODEL_TIERS and not updates.get("keep_custom_models"):
        t = MODEL_TIERS[updates["tier"]]
        cfg["tier"] = t["id"]
        cfg["humanizer_model"] = t["humanizer_model"]
        cfg["reorder_model"] = t["reorder_model"]
        cfg["embed_model"] = t["embed_model"]
        cfg["judge_device"] = t["judge_device"]
    for k in ("tier", "humanizer_model", "reorder_model", "embed_model", "judge_device", "ollama_url"):
        if updates.get(k) is not None and str(updates[k]).strip():
            cfg[k] = str(updates[k]).strip()
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return cfg


def find_ollama_binary() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    home = Path.home()
    candidates = [
        home / ".local" / "bin" / "ollama",
        Path("/opt/homebrew/bin/ollama"),
        Path("/usr/local/bin/ollama"),
        Path("/Applications/Ollama.app/Contents/Resources/ollama"),
        home / "AppData" / "Local" / "Programs" / "Ollama" / "ollama.exe",
    ]
    for p in candidates:
        if p.exists() and os.access(p, os.X_OK):
            return str(p)
    return None
