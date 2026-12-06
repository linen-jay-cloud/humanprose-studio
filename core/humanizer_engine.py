#!/usr/bin/env python3
"""
Local Non-Instruct Humanizer Engine for HumanProse Studio.

Supports hardware-adaptive quantizations of non-instruct base-fine-tuned humanizers
(default: abacusai/Smaug-Humanizer-GGUF — Gemma-4-12B base fine-tuned via SFT + MMD-GRPO
on pre-2021 human prose, with zero AI detector in training) as well as custom Ollama models.

Designed for 8–64 GB consumer machines: always unloads the active Ollama model
(`keep_alive=0`) immediately before loading PyTorch dual-architecture detectors.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import urllib.request
from typing import Any, Callable

from core.hardware import DEFAULT_OLLAMA_URL

OLLAMA_URL = DEFAULT_OLLAMA_URL
DEFAULT_SMAUG_MODEL = "hf.co/abacusai/Smaug-Humanizer-GGUF:Q4_K_M"
DEFAULT_EMBED_MODEL = "qwen3-embedding:0.6b"

JIALIN_INSTR = (
    "Rewrite the text below so it reads like a person wrote it, not a language model.\n\n"
    "Reorganize it as you see fit. Vary sentence length on purpose. Cut hedging,\n"
    "throat-clearing, and any sentence that only announces what comes next.\n"
    "Prefer the concrete word over the abstract one. It is fine to sound uneven.\n\n"
    "Every fact, number, unit, date, name and quotation must survive unchanged."
)
JIALIN_SEP = "\n\n### Rewritten:\n\n"

SMAUG_PROMPT = (
    "Rewrite the AI-written text below so that it reads as if a person wrote it, "
    "in a person's own voice, wording and rhythm.\n\n"
    "Keep every fact, number, name and quote. Keep the structure and the language "
    "of the text. Output only the rewritten text.\n\n"
    "Text:\n{text}"
)


def build_jialin_prompt(draft: str) -> str:
    return JIALIN_INSTR + "\n\n" + draft.strip() + JIALIN_SEP


assert hashlib.sha256(build_jialin_prompt("X").encode("utf-8")).hexdigest()[:16] == "cc51d66b4c593fbe"


def _post_json(path: str, payload: dict[str, Any], timeout: int = 300, base_url: str | None = None) -> dict[str, Any]:
    url = f"{(base_url or OLLAMA_URL).rstrip('/')}{path}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def list_ollama_models(base_url: str | None = None) -> list[dict[str, Any]]:
    url = f"{(base_url or OLLAMA_URL).rstrip('/')}/api/tags"
    with urllib.request.urlopen(url, timeout=3.0) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data.get("models", [])


def unload_ollama_model(model: str, base_url: str | None = None) -> None:
    """Explicitly evict a loaded Ollama model from unified RAM / VRAM."""
    if not model:
        return
    try:
        _post_json("/api/generate", {"model": model, "prompt": "", "keep_alive": 0}, timeout=30, base_url=base_url)
    except Exception:
        pass


def pull_ollama_model(
    model: str,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    base_url: str | None = None,
) -> None:
    """Pull an Ollama model with streaming progress callbacks."""
    url = f"{(base_url or OLLAMA_URL).rstrip('/')}/api/pull"
    req = urllib.request.Request(
        url,
        data=json.dumps({"name": model, "stream": True}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=3600) as resp:
        for raw in resp:
            line = raw.decode("utf-8", errors="ignore").strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            if ev.get("error"):
                raise RuntimeError(str(ev["error"]))
            total = ev.get("total") or 0
            completed = ev.get("completed") or 0
            pct = round(100.0 * completed / total, 1) if total > 0 else None
            if on_progress:
                on_progress({
                    "model": model,
                    "status": ev.get("status", "pulling"),
                    "pct": pct,
                    "completed_mb": round(completed / (1024 * 1024), 1) if completed else 0.0,
                    "total_mb": round(total / (1024 * 1024), 1) if total else 0.0,
                })


def _is_clean_english(text: str) -> bool:
    if not text or len(text.split()) < 15:
        return False
    cjk = len(re.findall(r"[\u4e00-\u9fff\u0400-\u04ff]", text))
    if cjk > 3:
        return False
    if "### Rewritten" in text or text.startswith("Rewrite the text below"):
        return False
    return True


def _strip_artifacts(text: str) -> str:
    text = text.replace("<end_of_turn>", "").replace("<start_of_turn>", "")
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    text = re.sub(r"<\|turn\|>.*", "", text, flags=re.S)
    return text.strip()


def generate_humanized(
    draft: str,
    model: str = DEFAULT_SMAUG_MODEL,
    seed: int | None = None,
    keep_alive: str | int = "5m",
    max_retries: int = 2,
    temperature: float = 1.0,
    top_p: float = 0.95,
    top_k: int = 64,
    base_url: str | None = None,
) -> str:
    """
    Generate a naturalised rewrite via the configured local Ollama model.
    Automatically uses raw completion format for jialinyyzz/humanizer and exact chat format
    for Smaug-Humanizer / general Ollama models.
    """
    n_pred = max(320, min(2048, int(len(draft.split()) * 3.0)))
    is_jialin = "jialinyyzz" in (model or "").lower()

    if is_jialin:
        prompt = build_jialin_prompt(draft)
        opts: dict[str, Any] = {
            "temperature": temperature,
            "top_p": top_p,
            "top_k": 0,
            "min_p": 0.0,
            "repeat_penalty": 1.0,
            "num_ctx": 4096,
            "num_predict": n_pred,
        }
        if seed is not None:
            opts["seed"] = seed
        out = ""
        for attempt in range(max_retries + 1):
            if attempt > 0 and seed is not None:
                opts["seed"] = seed + 1000 * attempt
            res = _post_json(
                "/api/generate",
                {
                    "model": model,
                    "raw": True,
                    "stream": False,
                    "prompt": prompt,
                    "keep_alive": keep_alive,
                    "options": opts,
                },
                timeout=360,
                base_url=base_url,
            )
            out = _strip_artifacts(res.get("response", ""))
            if _is_clean_english(out):
                return out
        return out

    opts = {
        "temperature": temperature,
        "top_p": top_p,
        "top_k": top_k,
        "stop": ["<end_of_turn>"],
        "num_ctx": 4096,
        "num_predict": n_pred,
    }
    if seed is not None:
        opts["seed"] = seed

    out = ""
    for attempt in range(max_retries + 1):
        if attempt > 0 and seed is not None:
            opts["seed"] = seed + 1000 * attempt
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": SMAUG_PROMPT.format(text=draft.strip())}],
            "stream": False,
            "keep_alive": keep_alive,
            "options": opts,
        }
        if "qwen3" in (model or "").lower():
            payload["think"] = False
        res = _post_json("/api/chat", payload, timeout=360, base_url=base_url)
        out = _strip_artifacts(res.get("message", {}).get("content", ""))
        if _is_clean_english(out):
            return out
    return out


# Backward-compatible alias
generate_smaug = generate_humanized


def embed_texts(
    texts: list[str],
    model: str = DEFAULT_EMBED_MODEL,
    base_url: str | None = None,
) -> list[list[float]]:
    res = _post_json(
        "/api/embed",
        {"model": model, "input": texts, "keep_alive": 0},
        timeout=120,
        base_url=base_url,
    )
    return res["embeddings"]


def cosine_sim(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / max(na * nb, 1e-12)
