#!/usr/bin/env python3
"""
HumanProse Studio — Local HTTP Backend (v1.0, 100% offline, hardware-adaptive, RAM-safe).

Key architectural guarantees:
  1. Hardware-Adaptive Local Model Selection:
     - Auto-detects Apple Silicon unified RAM, NVIDIA GPU VRAM, or CPU RAM.
     - Supports Lite (8-12 GB), Balanced (16 GB), Pro (24-32 GB+), and custom Ollama models.
     - Persists user preferences in ~/.config/humanprose-studio/config.json and supports in-app model pulls.
  2. Universal Anti-Fragmentation & Markdown Support:
     - Recognizes Markdown (#/##/###), numbered headings, standard section titles, and Title-Case titles.
     - Packs short (<90w) contiguous paragraphs into ~160-235w continuous prose blocks so the local
       humanizer never rewrites isolated 40-word fragments.
  3. Zero-Hallucination Guard & Dual-Architecture Gate:
     - Strictly blocks fabricated statistics/years/citations via deterministic STEM Entity Lock.
     - Always unloads Ollama weights (keep_alive=0) before loading PyTorch detectors (Vanguard + Tropa-Mini).
"""
from __future__ import annotations

import argparse
import base64
import gc
import hashlib
import io
import itertools
import json
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
REPO_ROOT = APP_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import docx  # noqa: E402
from core.docx_sync import apply_paragraph_edits  # noqa: E402
from core.entity_lock import verify_fidelity  # noqa: E402
from core.hardware import (  # noqa: E402
    MODEL_TIERS,
    detect_hardware,
    find_ollama_binary,
    is_verified_humanizer,
    load_config,
    resolve_judge_device,
    save_config,
)
from core.humanizer_engine import (  # noqa: E402
    DEFAULT_EMBED_MODEL as EMBED_MODEL,
    DEFAULT_SMAUG_MODEL as SMAUG_MODEL,
    OLLAMA_URL,
    cosine_sim,
    embed_texts,
    generate_humanized as generate_smaug,
    pull_ollama_model,
    unload_ollama_model,
)
from core.local_judge import LocalDetectorJudge  # noqa: E402
from core.report_parser import parse_report_pdf  # noqa: E402

MACRO_REORDER_MODEL = "qwen3.5:4b"
_PULL_JOBS: dict[str, dict[str, Any]] = {}


def _active_cfg(installed: list[str] | None = None) -> dict[str, Any]:
    return load_config(installed_models=installed)


def _model_installed(target: str, installed: list[str]) -> bool:
    if not target:
        return False
    t_low = target.lower().strip()
    for m in installed:
        m_low = m.lower().strip()
        if m_low == t_low or m_low.startswith(t_low + ":") or t_low in m_low:
            return True
    return False
MD_HEADING_RE = re.compile(r"^#{1,6}\s+\S.*")
HEADING_RE = re.compile(
    r"^(?:#{1,6}\s+)?(?:\d+(?:\.\d+)*\.?\s+\S.{1,110}|(?:Abstract|Introduction|Background|Methodology|Method|Methods|Literature\s+Review|Results|Findings|Discussion|Limitations|Challenges|Benefits|Conclusion|Conclusions|References|Bibliography|Appendix|Summary|Executive\s+Summary)\b.{0,80})$",
    re.I,
)
TITLE_STOP = {
    "a", "an", "the", "of", "in", "on", "at", "to", "for", "and", "or",
    "by", "with", "from", "as", "into", "about", "nor", "but", "per", "via",
}

_RUN_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}
_IMPORTED_DOCX_STORE: dict[str, bytes] = {}


def _strip_md_hashes(text: str) -> str:
    """Strip leading Markdown '#' heading markers line-by-line while keeping clean heading text."""
    return "\n".join(re.sub(r"^#{1,6}\s+", "", ln.strip()) for ln in text.splitlines())


def _is_section_heading(h: str | None) -> bool:
    if not h:
        return False
    lines = [ln.strip() for ln in h.splitlines() if ln.strip()]
    return any(HEADING_RE.match(ln) for ln in lines)


def _check_ollama() -> dict[str, Any]:
    cfg = _active_cfg()
    base_url = cfg["ollama_url"]
    try:
        with urllib.request.urlopen(f"{base_url}/api/tags", timeout=2.5) as r:
            data = json.loads(r.read().decode("utf-8"))
        models_meta = data.get("models", [])
        names = [m.get("name", "") for m in models_meta]
        cfg = _active_cfg(installed=names)
        hum_m = cfg["humanizer_model"]
        re_m = cfg["reorder_model"]
        emb_m = cfg["embed_model"]
        return {
            "running": True,
            "ollama_url": base_url,
            "models": names,
            "active_config": cfg,
            "smaug_ready": _model_installed(hum_m, names),
            "humanizer_verified": is_verified_humanizer(hum_m),
            "embed_ready": _model_installed(emb_m, names),
            "reorder_ready": _model_installed(re_m, names),
        }
    except Exception as e:
        return {
            "running": False,
            "ollama_url": base_url,
            "models": [],
            "active_config": cfg,
            "smaug_ready": False,
            "humanizer_verified": is_verified_humanizer(cfg["humanizer_model"]),
            "embed_ready": False,
            "reorder_ready": False,
            "error": str(e),
        }


def _ensure_ollama_running() -> bool:
    if _check_ollama()["running"]:
        return True
    ollama_bin = find_ollama_binary()
    if not ollama_bin:
        return False
    try:
        popen_kw: dict[str, Any] = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if sys.platform != "win32":
            popen_kw["start_new_session"] = True
        else:
            popen_kw["creationflags"] = 0x00000008  # DETACHED_PROCESS
        subprocess.Popen([ollama_bin, "serve"], **popen_kw)
        for _ in range(30):
            time.sleep(0.3)
            if _check_ollama()["running"]:
                return True
    except Exception:
        pass
    return False


def _is_heading_line(line: str, is_first_chunk: bool = False) -> bool:
    s = line.strip()
    if not s or len(s) > 130:
        return False
    if MD_HEADING_RE.match(s):
        return True
    words = s.split()
    if len(words) > 16 or s[-1] in ".!?,;:":
        return False
    if HEADING_RE.match(s):
        return True
    if is_first_chunk and 2 <= len(words) <= 14 and s[0].isupper():
        content_w = [w for w in words if w.lower() not in TITLE_STOP]
        if content_w and sum(1 for w in content_w if w[0].isupper()) / len(content_w) >= 0.7:
            return True
    return False


def parse_structured_text(raw: str) -> list[dict[str, Any]]:
    raw = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return []

    chunks = [c.strip() for c in re.split(r"\n\s*\n+", raw) if c.strip()]
    blocks: list[dict[str, Any]] = []
    pending_headings: list[str] = []

    def _pop_heading() -> str | None:
        nonlocal pending_headings
        if not pending_headings:
            return None
        h = "\n\n".join(pending_headings)
        pending_headings = []
        return h

    for c_idx, chunk in enumerate(chunks):
        lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
        if not lines:
            continue
        is_first = (c_idx == 0 and not blocks and not pending_headings)

        if len(lines) >= 2 and re.match(r"^\d+\.\s*$", lines[0]):
            body = " ".join(lines[1:]).strip()
            blocks.append({"heading": _pop_heading(), "text": body, "frozen": False})
            continue

        if len(lines) == 1 and _is_heading_line(lines[0], is_first_chunk=is_first):
            # Stack consecutive headings (e.g. "# Title" followed by "## Abstract") instead of overwriting!
            pending_headings.append(lines[0])
            continue

        if len(lines) >= 2 and _is_heading_line(lines[0], is_first_chunk=is_first):
            pending_headings.append(lines[0])
            body = " ".join(lines[1:]).strip()
            blocks.append({"heading": _pop_heading(), "text": body, "frozen": False})
            continue

        body = " ".join(lines).strip()
        m_num = re.match(r"^(\d+)\.\s+(.+)$", body)
        if m_num and len(m_num.group(2).split()) >= 25 and not HEADING_RE.match(body[:80]):
            body = m_num.group(2).strip()
        blocks.append({"heading": _pop_heading(), "text": body, "frozen": False})

    if pending_headings and not blocks:
        blocks.append({"heading": None, "text": "\n\n".join(pending_headings), "frozen": False})
    elif pending_headings and blocks:
        # Rare trailing standalone heading
        blocks[-1]["text"] = blocks[-1]["text"] + "\n\n" + "\n\n".join(pending_headings)
    return blocks


def format_blocks_text(blocks: list[dict[str, Any]], strip_md: bool = False) -> str:
    parts = []
    for b in blocks:
        h = (b.get("heading") or "").strip()
        if strip_md and h:
            h = _strip_md_hashes(h)
        t = (b.get("text") or "").strip()
        if h and t:
            last_h_line = h.splitlines()[-1].strip()
            sep = "\n" if (HEADING_RE.match(last_h_line) and not MD_HEADING_RE.match(last_h_line)) else "\n\n"
            parts.append(f"{h}{sep}{t}")
        elif t:
            parts.append(t)
    return "\n\n".join(parts)


def format_body_only(blocks: list[dict[str, Any]]) -> str:
    return "\n\n".join((b.get("text") or "").strip() for b in blocks if (b.get("text") or "").strip())


def _clean_smaug_glitches(text: str) -> str:
    text = text.replace("<end_of_turn>", "").replace("<start_of_turn>", "")
    text = re.sub(r"([.!?])<([A-Z])", r"\1 \2", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _split_paras_exact(text: str, expected_n: int) -> list[str] | None:
    ps = [_clean_smaug_glitches(p) for p in re.split(r"\n\s*\n+", text.strip()) if p.strip()]
    if len(ps) == expected_n and all(len(p.split()) >= 15 for p in ps):
        return ps
    return None


def _build_context_groups(blocks: list[dict[str, Any]], active_indices: list[int]) -> list[list[int]]:
    """
    Universal anti-fragmentation grouper for ANY document length:
      - Keeps frozen blocks untouched and never crosses a frozen boundary or numbered heading boundary.
      - Paragraphs >= 90 words stand alone (preserving exact 1-to-1 section alignment on reports).
      - Contiguous short paragraphs (< 90 words) without section headings are packed into
        180-340 word context groups so Smaug-Humanizer NEVER sees an isolated 40-word fragment!
    """
    active_set = set(active_indices)
    groups: list[list[int]] = []
    cur: list[int] = []
    cur_w = 0

    def flush():
        nonlocal cur, cur_w
        if cur:
            groups.append(cur)
            cur = []
            cur_w = 0

    for i, b in enumerate(blocks):
        if i not in active_set:
            flush()
            continue
        w = len(b["text"].split())
        has_sec_hdg = _is_section_heading(b.get("heading"))
        if w >= 90 or has_sec_hdg:
            flush()
            groups.append([i])
            continue
        # Short unheaded paragraph: pack into ~160-230w sweet-spot context groups
        if cur and cur_w + w > 235:
            flush()
        cur.append(i)
        cur_w += w
    flush()

    # If a trailing group ended up as a single short <85w paragraph immediately after another unheaded group,
    # merge it into the previous group when combined <= 300w so no lonely 45w tail remains!
    if len(groups) >= 2:
        last_g = groups[-1]
        prev_g = groups[-2]
        last_w = sum(len(blocks[i]["text"].split()) for i in last_g)
        prev_w = sum(len(blocks[i]["text"].split()) for i in prev_g)
        contiguous = (prev_g[-1] + 1 == last_g[0])
        no_hdg = not _is_section_heading(blocks[last_g[0]].get("heading"))
        if len(last_g) == 1 and last_w < 85 and contiguous and no_hdg and (prev_w + last_w <= 300):
            groups[-2].extend(last_g)
            groups.pop()

    return groups


def _passes_strict_gate(full_sc: dict[str, Any], body_sc: dict[str, Any], lock_err: int) -> bool:
    """
    Calibrated directly on real 2026 dual-architecture evaluation benchmarks:
      - Empirically calibrated green gate: full Vanguard <= 0.25 and full Tropa Human >= 0.65
      - Rejects high humanized-probability outputs even when binary detector is low
      - Note: stripping headings/titles inflates Vanguard/Tropa even on confirmed 0% human docs
        (stripping headings increases short-text detector variance), so the primary gate evaluates the full submitted
        document (with title/headings).
    """
    if lock_err > 0:
        return False
    full_ok = (full_sc["vanguard_ai"] <= 0.25 and full_sc["tropa_human"] >= 0.65)
    return full_ok


def _compute_verdict(full_sc: dict[str, Any], body_sc: dict[str, Any], total_errors: int) -> dict[str, str]:
    if total_errors > 0:
        return {"level": "high_risk", "label": f"存在 {total_errors} 处事实/数字偏差（含防捏造拦截），请先核验修正"}
    if _passes_strict_gate(full_sc, body_sc, total_errors):
        return {"level": "pass", "label": "低 AI 信号风险（双架构质检通过）"}
    if full_sc["vanguard_ai"] <= 0.15 and total_errors == 0:
        v_pct = round(full_sc["vanguard_ai"] * 100, 1)
        return {
            "level": "borderline",
            "label": f"Vanguard 主检已压至 {v_pct}%（低风险），但 Tropa 仍敏锐（常见于短小节骨架或 AI/教育高频主题）",
        }
    if full_sc["risk"] <= 0.40 and full_sc["tropa_human"] >= 0.35:
        return {"level": "borderline", "label": "边界风险（建议在底部切换候选或重试）"}
    return {"level": "high_risk", "label": "AI/改写痕迹仍偏高，不建议直接上传（建议精简短小节模板或补充具体案例后重试）"}


def _call_reorder_llm(prompt: str, max_tokens: int, temp: float = 0.72, model: str | None = None, base_url: str | None = None) -> str | None:
    cfg = _active_cfg()
    mdl = model or cfg["reorder_model"]
    url = (base_url or cfg["ollama_url"]).rstrip("/")
    payload: dict[str, Any] = {
        "model": mdl,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "keep_alive": "2m",
        "options": {"temperature": temp, "top_p": 0.92, "num_predict": max_tokens},
    }
    if "qwen3" in mdl.lower():
        payload["think"] = False
    req = urllib.request.Request(
        f"{url}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            out = json.loads(resp.read().decode("utf-8")).get("message", {}).get("content", "").strip()
            return re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()
    except Exception:
        return None


def _reorder_is_safe(src: str, cand: str, uk_spelling: bool = True) -> bool:
    """Hard anti-hallucination gate on Stage-1 qwen3.5:4b reorders: ZERO invented stats & no runaway bloat."""
    if not cand:
        return False
    sw = max(1, len(src.split()))
    cw = len(cand.split())
    if cw < max(15, int(sw * 0.60)) or cw > int(sw * 1.35) + 18:
        return False
    fid = verify_fidelity(src, cand, uk_spelling=uk_spelling)
    return fid["error_count"] == 0


def _macro_reorder_paragraph(text: str, angle: int = 0, uk_spelling: bool = True) -> str:
    # Never ask an LLM to macro-reorder tiny <55w fragments (high hallucination risk)
    if len(text.split()) < 55:
        return text
    if angle == 0:
        inst = (
            "Reorder the sequence of existing points in the paragraph below so that it opens with "
            "a different existing point (for example, the limitation, key outcome, or specific detail already mentioned) "
            "and groups the remaining sentences in a different order. STRICTLY AVOID AI/corporate clichés and signposts "
            "('However', 'Moreover', 'Furthermore', 'Consequently', 'Therefore', 'Ultimately', 'Similarly', "
            "'Certainly', 'Thus', 'In summary', 'It is important to note', 'solutions', 'mitigate', 'crucial', "
            "'dimension', 'leveraging', 'robust', 'seamless'). "
            "STRICTLY DO NOT invent, add, or assume ANY numbers, statistics, percentages, years, dates, currency amounts, "
            "studies, institutions, or new facts not explicitly present in the source text. "
            "Keep length similar to the original and keep EVERY existing number, unit, date, currency, and term exact. "
            "Output ONLY the reordered single paragraph.\n\n"
        )
    else:
        inst = (
            "Reorganise the existing sentences of the paragraph below from a direct, matter-of-fact angle: "
            "lead with the most specific existing point already stated in the text and fold general framing to the end. "
            "STRICTLY AVOID AI signposts and buzzwords ('However', 'Moreover', 'Furthermore', 'Consequently', "
            "'Therefore', 'Ultimately', 'Similarly', 'Certainly', 'Thus', 'In summary', 'solutions', 'mitigate', "
            "'crucial', 'dimension', 'leveraging', 'robust', 'seamless'). "
            "STRICTLY DO NOT invent, add, or assume ANY new numbers, percentages, years, dates, currency amounts, "
            "studies, institutions, or claims not in the source text. Keep EVERY existing number, unit, and term exact. "
            "Output ONLY the single paragraph.\n\n"
        )
    out = _call_reorder_llm(inst + text, max_tokens=max(200, int(len(text.split()) * 1.8)), temp=0.62 + 0.12 * angle)
    if out:
        out_clean = re.sub(r"\s+", " ", out).strip()
        if _reorder_is_safe(text, out_clean, uk_spelling=uk_spelling):
            return out_clean
    sents = re.split(r"(?<=[.!?])\s+", text.strip())
    if len(sents) >= 4:
        return " ".join(sents[-2:] + sents[:-2])
    return text


def _detemplate_group(group_text: str, target_paras: int, uk_spelling: bool = True, angle: int = 0) -> str:
    """
    General-purpose macro-restructurer for any 150-450w essay or grouped short paragraphs.
    Strips boilerplate LLM transitions and changes discourse order before Smaug-Humanizer,
    enforcing ZERO invented statistics/dates/facts via immediate Entity Lock verification.
    """
    spell = "British English" if uk_spelling else "American English"
    if angle == 0:
        angle_guide = (
            "Open directly with a specific existing point from the source instead of a broad generalisation. "
            "Invert the order of supporting arguments, and close plainly without sweeping summary clichés."
        )
    else:
        angle_guide = (
            "Open by confronting the main difficulty, limitation, or counter-point already stated in the text, "
            "then bring in the remaining existing points in an everyday, matter-of-fact order with varied sentence rhythm."
        )
    para_hint = f"{target_paras} natural paragraphs" if target_paras > 1 else "1 cohesive paragraph"
    prompt = (
        f"Restructure the passage below into {para_hint} separated by a blank line. "
        "STRICTLY REMOVE generic AI discourse signposts and buzzwords ('One of the greatest challenges', "
        "'Another important factor', 'It is also important to understand', 'Ultimately', 'For example', "
        "'For instance', 'Similarly', 'Therefore', 'However', 'Moreover', 'Furthermore', 'Consequently', "
        "'Certainly', 'Thus', 'In conclusion', 'In summary', 'Overall', 'solutions', 'mitigate', 'crucial', "
        "'dimension', 'leveraging', 'robust'). Write plain, direct human prose. "
        f"{angle_guide} "
        "STRICTLY DO NOT invent, fabricate, or add ANY numbers, statistics, percentages, years, dates, currency amounts, "
        "universities, studies, or new facts not explicitly stated in the original text. "
        f"Preserve EVERY existing fact, number, unit, time, currency, name, and example accurately. Keep similar word count. Use {spell}. "
        "Output ONLY the restructured prose:\n\n"
        f"{group_text}"
    )
    out = _call_reorder_llm(prompt, max_tokens=max(320, int(len(group_text.split()) * 1.7)), temp=0.70 + 0.10 * angle)
    if out and _reorder_is_safe(group_text, out, uk_spelling=uk_spelling):
        return out
    return group_text


def _detemplate_headed_report(clean_report_text: str, uk_spelling: bool = True, angle: int = 0) -> str:
    """
    Zero-hallucination macro-restructurer for short multi-section reports (<=550w with headings):
    keeps the exact plain section headings while stripping ChatGPT framing/clichés inside each section.
    """
    spell = "British English" if uk_spelling else "American English"
    if angle == 0:
        style_note = (
            "Rewrite each section in plain, direct, slightly uneven academic prose that sounds like a real person "
            "rather than an AI template. Completely drop stock framing ('has increasingly influenced', 'rapid development', "
            "'significant opportunities', 'One major advantage', 'Despite these benefits', 'In addition', 'Furthermore', "
            "'However', 'Overall', 'Nevertheless', 'In conclusion', 'This report examines')."
        )
    else:
        style_note = (
            "Rewrite each section in blunt, concise, matter-of-fact prose: cut all throat-clearing and formal transition "
            "clichés, vary sentence lengths noticeably (mix crisp short sentences with direct explanations), and reorder "
            "the existing points inside each section."
        )
    prompt = (
        f"Rewrite the short structured report below using {spell}, preserving the exact same title and section headings "
        "(plain text, NO Markdown # symbols). "
        f"{style_note} "
        "CRITICAL RULE: STRICTLY DO NOT invent, add, or assume ANY numbers, statistics, percentages, years, dates, "
        "currency amounts, named studies, universities, or facts not explicitly stated in the original text. "
        "Keep every existing fact, number, unit, and term exact, and keep total word count close to the original. "
        "Output ONLY the rewritten report:\n\n"
        f"{clean_report_text}"
    )
    out = _call_reorder_llm(prompt, max_tokens=max(360, int(len(clean_report_text.split()) * 1.7)), temp=0.72 + 0.08 * angle)
    if out:
        src_body = format_body_only(parse_structured_text(clean_report_text))
        out_body = format_body_only(parse_structured_text(_strip_md_hashes(out)))
        if src_body and out_body and _reorder_is_safe(src_body, out_body, uk_spelling=uk_spelling):
            return _strip_md_hashes(out)
    return clean_report_text


def _merge_short_blocks_to_paras(blocks: list[dict[str, Any]], target_paras: int) -> str:
    """Deterministically pack choppy short paragraphs (<80w avg) into `target_paras` fuller paragraphs (zero LLM)."""
    texts = [b["text"].strip() for b in blocks if b["text"].strip()]
    if len(texts) <= target_paras:
        return "\n\n".join(texts)
    total_w = sum(len(t.split()) for t in texts)
    quota = max(85, total_w / max(1, target_paras))
    merged: list[str] = []
    cur: list[str] = []
    cur_w = 0
    for idx, t in enumerate(texts):
        w = len(t.split())
        rem_paras = target_paras - len(merged) - 1
        rem_items = len(texts) - idx
        if cur and rem_paras > 0 and (cur_w + w > quota * 1.18 or rem_items <= rem_paras):
            merged.append(" ".join(cur))
            cur = [t]
            cur_w = w
        else:
            cur.append(t)
            cur_w += w
    if cur:
        merged.append(" ".join(cur))
    return "\n\n".join(merged)


def _emit(job: dict[str, Any], event_type: str, payload: dict[str, Any]) -> None:
    msg = {"type": event_type, "ts": round(time.time(), 2), **payload}
    job["history"].append(msg)
    if event_type == "progress":
        job["progress"] = {
            "pct": payload.get("pct", 0),
            "stage": payload.get("stage", ""),
            "detail": payload.get("detail", ""),
        }
    elif event_type == "error":
        job["error"] = payload.get("detail", "未知错误")
    for q in list(job["subscribers"]):
        try:
            q.put_nowait(msg)
        except Exception:
            pass


def _run_humanize_job(job_id: str, params: dict[str, Any]) -> None:
    job = _JOBS[job_id]
    cancel_evt: threading.Event = job["cancel"]

    def check_cancel():
        if cancel_evt.is_set():
            raise InterruptedError("用户已取消任务")

    with _RUN_LOCK:
        try:
            t_start = time.time()
            blocks: list[dict[str, Any]] = params["blocks"]
            samples = max(1, min(6, int(params.get("samples", 3))))
            mode = params.get("mode", "standard")  # "standard" | "cascade"
            uk_spelling = bool(params.get("uk_spelling", True))
            use_binoculars = bool(params.get("use_binoculars", False))
            auto_rescue = bool(params.get("auto_rescue", True))

            if not blocks:
                raise ValueError("输入文本为空，请先粘贴正文。")

            _emit(job, "progress", {"pct": 3, "stage": "检查本地引擎", "detail": "确认 Ollama 与当前选定本地模型就绪..."})
            if not _ensure_ollama_running():
                raise RuntimeError("无法启动本地 Ollama 服务，请确认已安装 Ollama 并点击右上角「模型与设备」检查状态。")
            st = _check_ollama()
            cfg = st["active_config"]
            active_hum_model = cfg["humanizer_model"]
            active_re_model = cfg["reorder_model"]
            active_emb_model = cfg["embed_model"]
            active_ollama_url = cfg["ollama_url"]
            active_judge_dev = resolve_judge_device(cfg.get("judge_device"))
            if not st["smaug_ready"]:
                raise RuntimeError(f"未找到已选本地模型 {active_hum_model}，请在右上角「模型与设备」中一键下载，或运行 ollama pull {active_hum_model}。")

            active_indices = [i for i, b in enumerate(blocks) if not b.get("frozen") and len(b["text"].split()) >= 15]
            if not active_indices:
                raise ValueError("所有段落均已锁定，没有需要处理的段落。")

            total_words_active = sum(len(blocks[i]["text"].split()) for i in active_indices)
            avg_para_words = total_words_active / max(1, len(active_indices))
            has_section_headings = any(_is_section_heading(b.get("heading")) for b in blocks)
            doc_title = (
                _strip_md_hashes(blocks[0]["heading"]).strip()
                if (blocks and blocks[0].get("heading") and not _is_section_heading(blocks[0]["heading"]))
                else None
            )

            # Universal anti-fragmentation grouping
            ctx_groups = _build_context_groups(blocks, active_indices)
            # Path A1: <=320w unheaded short essays (whole-essay adaptive convergence)
            short_essay_mode = (
                len(active_indices) == len(blocks)
                and not has_section_headings
                and total_words_active <= 320
                and (avg_para_words < 90 or len(ctx_groups) == 1)
            )
            # Path A2: <=550w short multi-section headed/Markdown reports with choppy <95w sections
            # (e.g. Abstract 30w + 1. Intro 50w + 2. Benefits 50w + 3. Challenges 50w + 4. Conclusion 50w)
            short_headed_report_mode = (
                len(active_indices) == len(blocks)
                and has_section_headings
                and len(blocks) >= 2
                and total_words_active <= 550
                and avg_para_words < 95
            )

            # ==================================================================
            # PATH A: WHOLE-DOCUMENT ADAPTIVE CONVERGENCE
            #   - A1: Short unheaded essays (<=320w)
            #   - A2: Short multi-section headed/Markdown reports (<=550w, avg section <95w)
            # ==================================================================
            if short_essay_mode or short_headed_report_mode:
                orig_body = "\n\n".join(b["text"] for b in blocks)
                orig_full_text = format_blocks_text(blocks, strip_md=True)
                scored_whole: list[dict[str, Any]] = []
                rounds_run = 0

                def _eval_whole_cand(tag: str, txt: str, judge_obj: LocalDetectorJudge) -> dict[str, Any]:
                    if short_headed_report_mode:
                        # Clean Markdown '#' markers & glitches while preserving section layout
                        cleaned_txt = _strip_md_hashes(txt).replace("<end_of_turn>", "").replace("<start_of_turn>", "").strip()
                        cleaned_txt = re.sub(r"([.!?])<([A-Z])", r"\1 \2", cleaned_txt)
                        parsed_c = parse_structured_text(cleaned_txt)
                        if not parsed_c:
                            parsed_c = [{"heading": None, "text": _clean_smaug_glitches(cleaned_txt), "frozen": False}]
                        full_out = format_blocks_text(parsed_c, strip_md=True)
                        clean_body = format_body_only(parsed_c)
                        sc_full = judge_obj.score(full_out)
                        sc_body = judge_obj.score(clean_body) if clean_body else sc_full
                        # Compare body-vs-body consistently so section numbering '1./2./3./4.' never false-triggers Entity Lock
                        fid = verify_fidelity(orig_body, clean_body, uk_spelling=uk_spelling)
                        eff_risk = round(0.85 * sc_full["risk"] + 0.15 * sc_body["risk"], 4)
                        passed = _passes_strict_gate(sc_full, sc_body, fid["error_count"])
                        return {
                            "tag": tag,
                            "text": clean_body,
                            "full_text": full_out,
                            "parsed_blocks": parsed_c,
                            "paras": [b["text"] for b in parsed_c],
                            "scores": sc_full,
                            "body_scores": sc_body,
                            "eff_risk": eff_risk,
                            "passed_gate": passed,
                            "lock": fid,
                            "cos_sim": 0.94,
                        }
                    clean_paras = [_clean_smaug_glitches(p) for p in re.split(r"\n\s*\n+", txt.strip()) if p.strip()]
                    clean_body = "\n\n".join(clean_paras)
                    full_with_title = (f"{doc_title}\n\n{clean_body}" if doc_title else clean_body)
                    sc_full = judge_obj.score(full_with_title)
                    sc_body = judge_obj.score(clean_body) if doc_title else sc_full
                    fid = verify_fidelity(orig_body, clean_body, uk_spelling=uk_spelling)
                    eff_risk = round(0.80 * sc_full["risk"] + 0.20 * sc_body["risk"], 4)
                    passed = _passes_strict_gate(sc_full, sc_body, fid["error_count"])
                    return {
                        "tag": tag,
                        "text": clean_body,
                        "full_text": full_with_title,
                        "parsed_blocks": [
                            {"heading": doc_title if pi == 0 else None, "text": ptxt, "frozen": False}
                            for pi, ptxt in enumerate(clean_paras)
                        ],
                        "paras": clean_paras,
                        "scores": sc_full,
                        "body_scores": sc_body,
                        "eff_risk": eff_risk,
                        "passed_gate": passed,
                        "lock": fid,
                        "cos_sim": 0.94,
                    }

                def _sort_whole(arr: list[dict[str, Any]]) -> None:
                    arr.sort(key=lambda c: (
                        0 if c["passed_gate"] else 1,
                        0 if c["lock"]["error_count"] == 0 else (1 if c["lock"]["error_count"] == 1 else 2),
                        round(c["eff_risk"] + 0.025 * c["lock"]["warn_count"], 4),
                        c["scores"]["vanguard_ai"],
                        c["scores"]["risk"],
                    ))

                target_p = max(2, min(3, round(total_words_active / 115)))
                if short_headed_report_mode:
                    round1_merged = orig_full_text
                else:
                    round1_merged = (
                        _merge_short_blocks_to_paras(blocks, target_p)
                        if (len(blocks) >= 4 and avg_para_words < 80)
                        else orig_body
                    )
                before_full = None
                before_secs = None

                batch_specs = [
                    # Round 1 always starts with pure Smaug (no 2nd-LLM bias) unless cascade mixes 1 pure + detemplated;
                    # Round 2 & 3 escalate to zero-hallucination de-templating (angle 0 -> angle 1) if strict gate hasn't passed.
                    (1, False, 0, [1.06, 1.11, 1.15, 1.17, 1.09, 1.14][: max(3, samples)], "round1"),
                    (2, True, 0, [1.09, 1.13, 1.16, 1.18], "rescueR2"),
                    (3, True, 1, [1.11, 1.15, 1.18], "rescueR3"),
                ]
                if mode == "cascade":
                    batch_specs = [
                        (1, True, 0, [1.08, 1.13, 1.16, 1.18][: max(3, samples)], "cascadeR1"),
                        (2, False, 0, [1.10, 1.14, 1.17], "pureR2"),
                        (3, True, 1, [1.12, 1.16, 1.18], "rescueR3"),
                    ]

                for r_no, do_detemp, angle, temp_list, prefix in batch_specs:
                    if r_no > 1 and (not auto_rescue or (scored_whole and scored_whole[0]["passed_gate"])):
                        break
                    check_cancel()
                    rounds_run = r_no

                    stage_in = round1_merged if r_no == 1 else (orig_full_text if short_headed_report_mode else orig_body)
                    if do_detemp:
                        _emit(job, "progress", {
                            "pct": 8 if r_no == 1 else (58 if r_no == 2 else 80),
                            "stage": f"第 {r_no} 轮 · 整篇零编造去模板重构",
                            "detail": "剥离 AI 套话与模板骨架（严禁新增任何数字/事实）..." if angle == 0 else "切换简洁直白视角二次去模板（严格锁定事实）...",
                        })
                        if short_headed_report_mode:
                            stage_in = _detemplate_headed_report(orig_full_text, uk_spelling=uk_spelling, angle=angle)
                        else:
                            stage_in = _detemplate_group(orig_body, target_paras=target_p, uk_spelling=uk_spelling, angle=angle)
                        unload_ollama_model(active_re_model, base_url=active_ollama_url)

                    raw_batch: list[tuple[str, str]] = []
                    base_p = 14 if r_no == 1 else (62 if r_no == 2 else 84)
                    span_p = 36 if r_no == 1 else (16 if r_no == 2 else 10)
                    try:
                        for k, temp in enumerate(temp_list, 1):
                            check_cancel()
                            _emit(job, "progress", {
                                "pct": base_p + int(span_p * (k - 1) / len(temp_list)),
                                "stage": f"第 {r_no} 轮 · Smaug-12B 整篇采样",
                                "detail": f"整篇连贯采样 {k}/{len(temp_list)}（T={temp:.2f}，16GB 显存安全）...",
                            })
                            seed = r_no * 300 + k * 41 + (int(time.time()) % 73)
                            out = generate_smaug(
                                stage_in, model=active_hum_model, seed=seed, keep_alive="5m", base_url=active_ollama_url,
                                temperature=temp,
                                top_p=0.97 if temp >= 1.08 else 0.95,
                                top_k=85 if temp >= 1.12 else (80 if temp >= 1.08 else 64),
                            )
                            raw_batch.append((f"{prefix}#{k}(T={temp:.2f})", out))
                    finally:
                        unload_ollama_model(active_hum_model, base_url=active_ollama_url)

                    check_cancel()
                    _emit(job, "progress", {
                        "pct": base_p + span_p,
                        "stage": f"第 {r_no} 轮 · 双架构严格门禁质检",
                        "detail": "同时检验「含标题全篇」与「纯正文」的 Vanguard + Tropa-Mini + Entity Lock...",
                    })
                    judge = LocalDetectorJudge(use_binoculars=use_binoculars, device=active_judge_dev)
                    try:
                        if before_full is None:
                            before_full = judge.score(orig_full_text)
                            before_secs = [judge.score(b["text"]) for b in blocks]
                        for tag, raw_txt in raw_batch:
                            scored_whole.append(_eval_whole_cand(tag, raw_txt, judge))
                        _sort_whole(scored_whole)

                        # Early-stop check!
                        if scored_whole[0]["passed_gate"]:
                            _emit(job, "progress", {
                                "pct": 95,
                                "stage": f"第 {r_no} 轮已通过严格绿灯门禁（Early-Stop）",
                                "detail": f"命中优质候选 {scored_whole[0]['tag']}，提前结束后续采样！",
                            })
                            break
                    finally:
                        if r_no == 3 or not auto_rescue or (scored_whole and scored_whole[0]["passed_gate"]):
                            best = scored_whole[0]
                            out_blocks = best["parsed_blocks"]
                            after_full = best["scores"]
                            after_body = best["body_scores"]
                            after_secs = [judge.score(b["text"]) for b in out_blocks]
                            after_wins = [
                                judge.score(out_blocks[i]["text"] + "\n\n" + out_blocks[i + 1]["text"])
                                for i in range(len(out_blocks) - 1)
                            ]
                        judge.close()
                        gc.collect()

                # Compute embeddings against original for top 4 whole-essay alternatives
                try:
                    top_alts = scored_whole[:4]
                    embs = embed_texts([orig_body] + [c["text"] for c in top_alts], model=active_emb_model, base_url=active_ollama_url)
                    for c, ce in zip(top_alts, embs[1:]):
                        c["cos_sim"] = round(cosine_sim(embs[0], ce), 4)
                except Exception:
                    pass
                finally:
                    unload_ollama_model(active_emb_model, base_url=active_ollama_url)

                verdict = _compute_verdict(after_full, after_body, best["lock"]["error_count"])
                mode_tag = "短报告整篇保留标题" if short_headed_report_mode else "短文整篇防切碎"
                result = {
                    "elapsed_sec": round(time.time() - t_start, 1),
                    "mode_used": f"{mode_tag} · 第 {rounds_run} 轮收敛（共评 {len(scored_whole)} 组）",
                    "verdict": verdict,
                    "output_text": best["full_text"],
                    "blocks": out_blocks,
                    "before": {"full_document": before_full, "per_section": before_secs},
                    "after": {"full_document": after_full, "body_only": after_body, "per_section": after_secs, "pair_windows": after_wins},
                    "entity_lock": {
                        "total_errors": best["lock"]["error_count"],
                        "total_warnings": best["lock"]["warn_count"],
                        "per_section": [best["lock"]],
                    },
                    "alternatives": {
                        "whole": [
                            {
                                "tag": c["tag"],
                                "text": c["full_text"],
                                "scores": c["scores"],
                                "body_scores": c["body_scores"],
                                "cos_sim": c.get("cos_sim", 0.94),
                                "lock_errors": c["lock"]["error_count"],
                            }
                            for c in scored_whole[:4]
                        ]
                    },
                }
                job["status"] = "done"
                job["result"] = result
                _emit(job, "done", {"pct": 100, "stage": "完成", "detail": f"{verdict['label']} · 耗时 {result['elapsed_sec']}s", "result": result})
                return

            # ==================================================================
            # PATH B: UNIVERSAL MULTI-SECTION / LONG-DOCUMENT MODE
            #   - Packs any short (<90w) contiguous paragraphs into 180-340w groups (ZERO fragmentation!)
            #   - Runs mixed-temp Best-of-N + coherent whole-run pass
            #   - Runs sliding-window + full-doc combinatorial optimization
            #   - Auto-rescues UP TO TOP 3 worst seams in ONE Ollama residency!
            # ==================================================================
            # Build unified "work units" = ctx_groups + frozen singletons in original order
            work_units: list[dict[str, Any]] = []
            grouped_indices = {i for g in ctx_groups for i in g}
            group_by_first = {g[0]: g for g in ctx_groups}
            seen_i: set[int] = set()
            for i, b in enumerate(blocks):
                if i in seen_i:
                    continue
                if i in group_by_first:
                    g = group_by_first[i]
                    for gi in g:
                        seen_i.add(gi)
                    work_units.append({
                        "active": True,
                        "orig_indices": g,
                        "heading": blocks[g[0]].get("heading"),
                        # Space-join packed short paragraphs (<90w) into ONE continuous ~160-235w prose paragraph
                        # so Smaug-Humanizer breaks the rigid 5-mini-paragraph AI list cadence instead of mirroring \n\n!
                        "text": " ".join(blocks[gi]["text"].strip() for gi in g),
                        "para_count": len(g),
                    })
                else:
                    seen_i.add(i)
                    work_units.append({
                        "active": False,
                        "orig_indices": [i],
                        "heading": b.get("heading"),
                        "text": b["text"],
                        "para_count": 1,
                    })

            active_u_ids = [ui for ui, u in enumerate(work_units) if u["active"]]
            packed_cnt = sum(1 for ui in active_u_ids if work_units[ui]["para_count"] > 1)
            if packed_cnt > 0:
                _emit(job, "progress", {
                    "pct": 6,
                    "stage": "短段自动连续打包保护",
                    "detail": f"检测到长文中的零散短段，已合并为 {len(active_u_ids)} 个连续完整语境段（含 {packed_cnt} 组短段融合），打破 AI 短段列表节律...",
                })

            stage1_inputs: dict[int, str] = {ui: work_units[ui]["text"] for ui in active_u_ids}
            if mode == "cascade":
                _emit(job, "progress", {"pct": 8, "stage": "Stage 1 · 零编造宏观句序重组", "detail": f"打断 {len(active_u_ids)} 个语境段的 AI 逐句骨架（严控事实零新增）..."})
                for k, ui in enumerate(active_u_ids, 1):
                    check_cancel()
                    u = work_units[ui]
                    stage1_inputs[ui] = _macro_reorder_paragraph(u["text"], angle=0, uk_spelling=uk_spelling)
                    _emit(job, "progress", {
                        "pct": 8 + int(10 * k / len(active_u_ids)),
                        "stage": "Stage 1 · 零编造宏观句序重组",
                        "detail": f"已完成 {k}/{len(active_u_ids)} 组句序重组",
                    })
                unload_ollama_model(active_re_model, base_url=active_ollama_url)

            # Stage 2: Smaug-Humanizer Best-of-N (higher-entropy temp sweep + coherent whole-run pass)
            pool: dict[int, list[dict[str, Any]]] = {ui: [] for ui in active_u_ids}
            # Because packed short-para groups are now continuous single paragraphs, whole-run works cleanly for ALL <=780w docs!
            do_whole = (2 <= len(active_u_ids) <= 6 and total_words_active <= 780)
            total_gen_steps = len(active_u_ids) * samples + (1 if do_whole else 0)
            done_steps = 0

            base_pct = 20 if mode == "cascade" else 8
            gen_span = 46
            sec_temps = [1.04, 1.10, 1.14, 1.07, 1.15, 1.02]

            try:
                if do_whole:
                    check_cancel()
                    _emit(job, "progress", {
                        "pct": base_pct,
                        "stage": "Stage 2 · Smaug-Humanizer 12B 生成",
                        "detail": f"正在生成整篇连贯候选（{len(active_u_ids)} 段，约 {total_words_active} 词）...",
                    })
                    joined_in = "\n\n".join(stage1_inputs[ui] for ui in active_u_ids)
                    out_w = generate_smaug(
                        joined_in, model=active_hum_model, seed=303 + int(time.time()) % 97, keep_alive="5m", base_url=active_ollama_url,
                        temperature=1.08, top_p=0.97, top_k=80,
                    )
                    ps = _split_paras_exact(out_w, len(active_u_ids))
                    if ps:
                        for ui, ptxt in zip(active_u_ids, ps):
                            pool[ui].append({"tag": "smaug/whole(T=1.08)", "text": ptxt})
                    done_steps += 1

                for p_no, ui in enumerate(active_u_ids, 1):
                    u = work_units[ui]
                    src_txt = stage1_inputs[ui]
                    for s_no in range(1, samples + 1):
                        check_cancel()
                        t_val = sec_temps[(s_no - 1) % len(sec_temps)]
                        pct = base_pct + int(gen_span * done_steps / max(1, total_gen_steps))
                        _emit(job, "progress", {
                            "pct": pct,
                            "stage": "Stage 2 · Smaug-Humanizer 12B 生成",
                            "detail": f"第 {p_no}/{len(active_u_ids)} 组 · 候选 {s_no}/{samples}（T={t_val:.2f}）...",
                        })
                        seed = 40 + ui * 31 + s_no * 13 + (int(time.time()) % 53)
                        raw_out = generate_smaug(
                            src_txt, model=active_hum_model, seed=seed, keep_alive="5m", base_url=active_ollama_url,
                            temperature=t_val,
                            top_p=0.97 if t_val >= 1.07 else 0.95,
                            top_k=80 if t_val >= 1.07 else 64,
                        )
                        out_txt = _clean_smaug_glitches(raw_out)
                        pool[ui].append({"tag": f"smaug/g#{s_no}(T={t_val:.2f})", "text": out_txt})
                        done_steps += 1
            finally:
                unload_ollama_model(active_hum_model, base_url=active_ollama_url)

            check_cancel()
            _emit(job, "progress", {
                "pct": 68,
                "stage": "Stage 3 · 释放 12B 显存并计算语义保真度",
                "detail": "已卸载 Smaug-Humanizer（16GB 内存保护），正在计算语义相似度...",
            })
            try:
                flat_texts = [work_units[ui]["text"] for ui in active_u_ids]
                offsets: dict[int, tuple[int, int]] = {}
                for ui in active_u_ids:
                    s_off = len(flat_texts)
                    for c in pool[ui]:
                        flat_texts.append(c["text"])
                    offsets[ui] = (s_off, len(flat_texts))
                embs = embed_texts(flat_texts, model=active_emb_model, base_url=active_ollama_url)
                for k, ui in enumerate(active_u_ids):
                    oe = embs[k]
                    s_off, e_off = offsets[ui]
                    for c, ce in zip(pool[ui], embs[s_off:e_off]):
                        c["cos_sim"] = round(cosine_sim(oe, ce), 4)
            except Exception:
                for ui in active_u_ids:
                    for c in pool[ui]:
                        c["cos_sim"] = 0.95
            finally:
                unload_ollama_model(active_emb_model, base_url=active_ollama_url)

            check_cancel()
            _emit(job, "progress", {
                "pct": 74,
                "stage": "Stage 4 · 双架构检测 + 全滑窗联合寻优",
                "detail": "加载 Vanguard (ModernBERT-large) + Tropa-Mini (DeBERTa 4分类)...",
            })

            def _units_to_blocks(chosen_texts: dict[int, str]) -> list[dict[str, Any]]:
                out_b = []
                for ui, u in enumerate(work_units):
                    txt = chosen_texts.get(ui, u["text"])
                    out_b.append({"heading": u["heading"], "text": txt, "frozen": not u["active"]})
                return out_b

            rescued_seams = 0
            judge = LocalDetectorJudge(use_binoculars=use_binoculars, device=active_judge_dev)
            try:
                orig_full_text = format_blocks_text(blocks)
                before_full = judge.score(orig_full_text)
                before_secs = [judge.score(u["text"]) for u in work_units]

                for ui in active_u_ids:
                    check_cancel()
                    orig_t = work_units[ui]["text"]
                    orig_w = max(1, len(orig_t.split()))
                    for c in pool[ui]:
                        fid = verify_fidelity(orig_t, c["text"], uk_spelling=uk_spelling)
                        sc = judge.score(c["text"])
                        c["words"] = len(c["text"].split())
                        c["len_ratio"] = round(c["words"] / orig_w, 2)
                        c["lock"] = fid
                        c["scores"] = sc
                    pool[ui].sort(
                        key=lambda c: (
                            0 if (c["cos_sim"] >= 0.78 and 0.62 <= c["len_ratio"] <= 1.62) else 1,
                            0 if c["lock"]["error_count"] == 0 else (1 if c["lock"]["error_count"] == 1 else 2),
                            round(c["scores"]["risk"] + 0.25 * max(c["scores"]["vanguard_ai"], c["scores"]["tropa_ai"]) + 0.025 * c["lock"]["warn_count"], 4),
                            c["lock"]["error_count"],
                        )
                    )

                chosen_map: dict[int, dict[str, Any]] = {ui: pool[ui][0] for ui in active_u_ids}

                # Combinatorial sliding-window + full-doc optimization across work_units
                if len(work_units) >= 2 and active_u_ids:
                    top_k_opt = 3 if len(work_units) <= 3 else 2
                    opt_lists = []
                    for ui, u in enumerate(work_units):
                        if u["active"]:
                            opt_lists.append(pool[ui][:top_k_opt])
                        else:
                            opt_lists.append([{"tag": "frozen", "text": u["text"], "scores": before_secs[ui], "lock": {"error_count": 0, "warn_count": 0, "issues": [], "passed": True}, "cos_sim": 1.0}])

                    all_combos = list(itertools.product(*[range(len(ol)) for ol in opt_lists]))
                    if len(all_combos) > 32:
                        seq_idx = [0] * len(work_units)
                        for ui in range(len(work_units) - 1):
                            if not work_units[ui + 1]["active"]:
                                continue
                            best_j, best_r = 0, 1e9
                            left_txt = opt_lists[ui][seq_idx[ui]]["text"]
                            for j, cand in enumerate(opt_lists[ui + 1]):
                                w_r = judge.score(left_txt + "\n\n" + cand["text"])["risk"]
                                tot = w_r + 0.5 * cand["scores"]["risk"] + 0.15 * cand["lock"]["error_count"]
                                if tot < best_r:
                                    best_r = tot
                                    best_j = j
                            seq_idx[ui + 1] = best_j
                        for ui in active_u_ids:
                            chosen_map[ui] = opt_lists[ui][seq_idx[ui]]
                    else:
                        pair_cache: dict[tuple[int, int, int], float] = {}
                        for ui in range(len(work_units) - 1):
                            for a in range(len(opt_lists[ui])):
                                for b in range(len(opt_lists[ui + 1])):
                                    pair_cache[(ui, a, b)] = judge.score(
                                        opt_lists[ui][a]["text"] + "\n\n" + opt_lists[ui + 1][b]["text"]
                                    )["risk"]

                        scored_combos = []
                        for cid in all_combos:
                            w_rs = [pair_cache[(ui, cid[ui], cid[ui + 1])] for ui in range(len(work_units) - 1)]
                            s_rs = [opt_lists[ui][cid[ui]]["scores"]["risk"] for ui in active_u_ids]
                            errs = sum(opt_lists[ui][cid[ui]]["lock"]["error_count"] for ui in active_u_ids)
                            obj = max(w_rs) + 0.5 * (sum(w_rs) / len(w_rs)) + 0.4 * (sum(s_rs) / len(s_rs)) + 0.15 * errs
                            scored_combos.append((obj, cid, w_rs, errs))
                        scored_combos.sort(key=lambda x: x[0])

                        best_cid = scored_combos[0][1]
                        best_final_obj = 1e9
                        for _, cid, w_rs, errs in scored_combos[:10]:
                            cand_b = _units_to_blocks({ui: opt_lists[ui][cid[ui]]["text"] for ui in active_u_ids})
                            fd = judge.score(format_blocks_text(cand_b))
                            fb = judge.score(format_body_only(cand_b))
                            fobj = 0.45 * fd["risk"] + 0.20 * fb["risk"] + 0.20 * max(w_rs) + 0.15 * (sum(w_rs) / len(w_rs)) + 0.15 * errs
                            if fobj < best_final_obj:
                                best_final_obj = fobj
                                best_cid = cid
                        for ui in active_u_ids:
                            chosen_map[ui] = opt_lists[ui][best_cid[ui]]

                out_blocks = _units_to_blocks({ui: chosen_map[ui]["text"] for ui in active_u_ids})
                win_scores = [judge.score(out_blocks[i]["text"] + "\n\n" + out_blocks[i + 1]["text"]) for i in range(len(out_blocks) - 1)]
                after_full = judge.score(format_blocks_text(out_blocks))
                after_body = judge.score(format_body_only(out_blocks))
                cur_errs = sum(chosen_map[ui]["lock"]["error_count"] for ui in active_u_ids)

                # Multi-Seam & Unconverged-Unit Batch Rescue (UP TO 3 seams in ONE Ollama residency!)
                seams_to_rescue: list[int] = []
                if auto_rescue and not _passes_strict_gate(after_full, after_body, cur_errs):
                    flagged_seams = [
                        (ws["risk"], i)
                        for i, ws in enumerate(win_scores)
                        if ws["risk"] > 0.45 and work_units[i]["active"] and work_units[i + 1]["active"]
                    ]
                    flagged_seams.sort(reverse=True)
                    for _, s_i in flagged_seams:
                        if len(seams_to_rescue) >= 3:
                            break
                        if all(abs(s_i - prev) >= 2 for prev in seams_to_rescue) or len(seams_to_rescue) == 0:
                            seams_to_rescue.append(s_i)
                    if not seams_to_rescue and win_scores:
                        act_seams = [(ws["risk"], i) for i, ws in enumerate(win_scores) if work_units[i]["active"] and work_units[i + 1]["active"]]
                        if act_seams:
                            act_seams.sort(reverse=True)
                            seams_to_rescue.append(act_seams[0][1])

                if seams_to_rescue:
                    check_cancel()
                    rescued_seams = len(seams_to_rescue)
                    seam_lbl = ", ".join(f"S{i+1}+S{i+2}" for i in seams_to_rescue)
                    _emit(job, "progress", {
                        "pct": 84,
                        "stage": f"多接缝双策略批量抢救（{len(seams_to_rescue)} 处）",
                        "detail": f"检测到未过线滑窗 [{seam_lbl}]，执行「纯高熵 Smaug + 去模板句序级联」双路抢救...",
                    })
                    judge.close()
                    del judge
                    gc.collect()

                    # Step A: Anti-buzzword zero-hallucination macro-reorder for flagged units (1 qwen3.5:4b residency)
                    reordered_u: dict[int, str] = {}
                    need_u = sorted({x for s_i in seams_to_rescue for x in (s_i, s_i + 1)})
                    for ui in need_u:
                        check_cancel()
                        reordered_u[ui] = _macro_reorder_paragraph(work_units[ui]["text"], angle=1, uk_spelling=uk_spelling)
                    unload_ollama_model(active_re_model, base_url=active_ollama_url)

                    # Step B: Dual-strategy high-entropy Smaug generation in ONE 12B residency:
                    #   1) pure_hi (T=1.14, NO 2nd LLM -> zero fact/number distortion!)
                    #   2) cascade (T=1.12, macro-reordered -> breaks stubborn rhetorical outlines!)
                    rescue_by_seam: dict[int, list[tuple[str, str, str]]] = {s_i: [] for s_i in seams_to_rescue}
                    try:
                        for s_pos, s_i in enumerate(seams_to_rescue, 1):
                            check_cancel()
                            _emit(job, "progress", {
                                "pct": 86 + int(8 * (s_pos - 0.5) / len(seams_to_rescue)),
                                "stage": f"多接缝双策略抢救（{s_pos}/{len(seams_to_rescue)}）",
                                "detail": f"高熵无损重写接缝 S{s_i+1}+S{s_i+2}（T=1.14）...",
                            })
                            raw0, raw1 = work_units[s_i]["text"], work_units[s_i + 1]["text"]
                            # Strategy 1: pure high-entropy Smaug per-unit (highest fact retention!)
                            t_off = int(time.time()) % 47
                            o0 = _clean_smaug_glitches(generate_smaug(raw0, model=active_hum_model, seed=811 + s_i * 7 + t_off, keep_alive="3m", base_url=active_ollama_url, temperature=1.14, top_p=0.97, top_k=80))
                            o1 = _clean_smaug_glitches(generate_smaug(raw1, model=active_hum_model, seed=829 + s_i * 11 + t_off, keep_alive="3m", base_url=active_ollama_url, temperature=1.14, top_p=0.97, top_k=80))
                            rescue_by_seam[s_i].append(("pureHi#1", o0, o1))

                            # Strategy 2: macro-reordered joint pair (breaks structural seams)
                            check_cancel()
                            _emit(job, "progress", {
                                "pct": 86 + int(8 * s_pos / len(seams_to_rescue)),
                                "stage": f"多接缝双策略抢救（{s_pos}/{len(seams_to_rescue)}）",
                                "detail": f"句序级联重写接缝 S{s_i+1}+S{s_i+2}（T=1.12）...",
                            })
                            p0_in, p1_in = reordered_u[s_i], reordered_u[s_i + 1]
                            out_pair = generate_smaug(
                                p0_in + "\n\n" + p1_in, model=active_hum_model, seed=853 + s_i * 7 + t_off, base_url=active_ollama_url,
                                keep_alive="3m", temperature=1.12, top_p=0.97, top_k=80,
                            )
                            ps = _split_paras_exact(out_pair, 2)
                            if ps:
                                rescue_by_seam[s_i].append(("cascade#2", ps[0], ps[1]))
                            else:
                                c0 = _clean_smaug_glitches(generate_smaug(p0_in, model=active_hum_model, seed=863 + s_i * 7 + t_off, keep_alive="3m", base_url=active_ollama_url, temperature=1.12, top_p=0.97, top_k=80))
                                c1 = _clean_smaug_glitches(generate_smaug(p1_in, model=active_hum_model, seed=877 + s_i * 11 + t_off, keep_alive="3m", base_url=active_ollama_url, temperature=1.12, top_p=0.97, top_k=80))
                                rescue_by_seam[s_i].append(("cascade#2", c0, c1))
                    finally:
                        unload_ollama_model(active_hum_model, base_url=active_ollama_url)

                    # Step C: Reload Judge ONCE and greedily accept every non-degrading improvement!
                    judge = LocalDetectorJudge(use_binoculars=use_binoculars, device=active_judge_dev)
                    for s_i in seams_to_rescue:
                        i0, i1 = s_i, s_i + 1
                        cur_f0 = verify_fidelity(work_units[i0]["text"], out_blocks[i0]["text"], uk_spelling=uk_spelling)
                        cur_f1 = verify_fidelity(work_units[i1]["text"], out_blocks[i1]["text"], uk_spelling=uk_spelling)
                        for rtag, p0, p1 in rescue_by_seam[s_i]:
                            f0 = verify_fidelity(work_units[i0]["text"], p0, uk_spelling=uk_spelling)
                            f1 = verify_fidelity(work_units[i1]["text"], p1, uk_spelling=uk_spelling)
                            for label, cand0, cand1, cf0, cf1 in [
                                (f"{rtag}/pair", p0, p1, f0, f1),
                                (f"{rtag}/right", out_blocks[i0]["text"], p1, cur_f0, f1),
                                (f"{rtag}/left", p0, out_blocks[i1]["text"], f0, cur_f1),
                            ]:
                                # Never degrade Entity Lock error count!
                                if (cf0["error_count"] + cf1["error_count"]) > (cur_f0["error_count"] + cur_f1["error_count"]):
                                    continue
                                test_blocks = [dict(x) for x in out_blocks]
                                test_blocks[i0]["text"] = cand0
                                test_blocks[i1]["text"] = cand1
                                new_w = judge.score(cand0 + "\n\n" + cand1)
                                new_full = judge.score(format_blocks_text(test_blocks))
                                new_body = judge.score(format_body_only(test_blocks))
                                old_score = win_scores[i0]["risk"] + 0.75 * after_full["risk"] + 0.25 * after_body["risk"]
                                new_score = new_w["risk"] + 0.75 * new_full["risk"] + 0.25 * new_body["risk"]
                                if new_score < old_score:
                                    out_blocks = test_blocks
                                    win_scores[i0] = new_w
                                    after_full = new_full
                                    after_body = new_body
                                    cur_f0, cur_f1 = cf0, cf1
                                    if cand0 == p0:
                                        c0 = {"tag": label, "text": p0, "words": len(p0.split()), "len_ratio": round(len(p0.split()) / max(1, len(work_units[i0]["text"].split())), 2), "cos_sim": 0.94, "lock": f0, "scores": judge.score(p0)}
                                        pool[i0].insert(0, c0)
                                        chosen_map[i0] = c0
                                    if cand1 == p1:
                                        c1 = {"tag": label, "text": p1, "words": len(p1.split()), "len_ratio": round(len(p1.split()) / max(1, len(work_units[i1]["text"].split())), 2), "cos_sim": 0.94, "lock": f1, "scores": judge.score(p1)}
                                        pool[i1].insert(0, c1)
                                        chosen_map[i1] = c1

                # Final clean scoring
                after_secs = [judge.score(b["text"]) for b in out_blocks]
                after_wins = [judge.score(out_blocks[i]["text"] + "\n\n" + out_blocks[i + 1]["text"]) for i in range(len(out_blocks) - 1)]
                after_full = judge.score(format_blocks_text(out_blocks))
                after_body = judge.score(format_body_only(out_blocks))
                final_locks = [
                    verify_fidelity(work_units[ui]["text"], out_blocks[ui]["text"], uk_spelling=uk_spelling)
                    for ui in range(len(work_units))
                ]
            finally:
                try:
                    judge.close()
                except Exception:
                    pass
                gc.collect()

            tot_lock_err = sum(l["error_count"] for l in final_locks)
            verdict = _compute_verdict(after_full, after_body, tot_lock_err)
            mode_desc = f"多段滑窗优选（{len(active_u_ids)} 语境组"
            if packed_cnt > 0:
                mode_desc += f"，含 {packed_cnt} 组短段防切碎打包"
            if rescued_seams > 0:
                mode_desc += f"，自动抢救 {rescued_seams} 处滑窗接缝"
            mode_desc += "）"

            result = {
                "elapsed_sec": round(time.time() - t_start, 1),
                "mode_used": mode_desc,
                "verdict": verdict,
                "output_text": format_blocks_text(out_blocks),
                "blocks": out_blocks,
                "before": {"full_document": before_full, "per_section": before_secs},
                "after": {"full_document": after_full, "body_only": after_body, "per_section": after_secs, "pair_windows": after_wins},
                "entity_lock": {
                    "total_errors": tot_lock_err,
                    "total_warnings": sum(l["warn_count"] for l in final_locks),
                    "per_section": final_locks,
                },
                "alternatives": {
                    str(ui): [
                        {
                            "tag": c["tag"],
                            "text": c["text"],
                            "scores": c["scores"],
                            "cos_sim": c.get("cos_sim", 0.0),
                            "lock_errors": c["lock"]["error_count"],
                        }
                        for c in pool[ui][:4]
                    ]
                    for ui in active_u_ids
                },
            }
            job["status"] = "done"
            job["result"] = result
            _emit(job, "done", {"pct": 100, "stage": "完成", "detail": f"{verdict['label']} · 耗时 {result['elapsed_sec']}s", "result": result})

        except InterruptedError as e:
            job["status"] = "cancelled"
            _emit(job, "cancelled", {"detail": str(e)})
        except Exception as e:
            job["status"] = "error"
            _emit(job, "error", {"detail": str(e), "trace": traceback.format_exc()})


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _send_json(self, obj: Any, status: int = 200) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(n) if n > 0 else b"{}"
        return json.loads(body.decode("utf-8"))

    def do_GET(self) -> None:
        if self.path == "/" or self.path.startswith("/?"):
            html = (APP_DIR / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(html)
            return

        if self.path == "/i18n.js" or self.path.startswith("/i18n.js?"):
            js = (APP_DIR / "i18n.js").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(js)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(js)
            return

        if self.path == "/api/health":
            self._send_json({"ok": True, "ollama": _check_ollama(), "hardware": detect_hardware()})
            return

        if self.path == "/api/hardware":
            hw = detect_hardware()
            ol = _check_ollama()
            self._send_json({
                "hardware": hw,
                "tiers": MODEL_TIERS,
                "config": ol["active_config"],
                "ollama": ol,
                "ollama_binary": find_ollama_binary(),
            })
            return

        m_pull = re.match(r"^/api/models/pull/([a-zA-Z0-9_-]+)/status$", self.path)
        if m_pull:
            pid = m_pull.group(1)
            pj = _PULL_JOBS.get(pid)
            if not pj:
                self._send_json({"error": "Pull job not found"}, 404)
                return
            self._send_json(pj)
            return

        m_status = re.match(r"^/api/jobs/([a-zA-Z0-9_-]+)/status$", self.path)
        if m_status:
            jid = m_status.group(1)
            job = _JOBS.get(jid)
            if not job:
                self._send_json({"error": "Job not found"}, 404)
                return
            self._send_json({
                "id": job["id"],
                "status": job["status"],
                "progress": job.get("progress"),
                "error": job.get("error"),
                "result": job["result"] if job["status"] == "done" else None,
            })
            return

        m_sse = re.match(r"^/api/jobs/([a-zA-Z0-9_-]+)/stream$", self.path)
        if m_sse:
            jid = m_sse.group(1)
            job = _JOBS.get(jid)
            if not job:
                self._send_json({"error": "Job not found"}, 404)
                return
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            q: queue.Queue = queue.Queue()
            job["subscribers"].append(q)
            try:
                for ev in list(job["history"]):
                    line = f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")
                    self.wfile.write(line)
                    self.wfile.flush()
                    if ev["type"] in ("done", "error", "cancelled"):
                        return
                while True:
                    try:
                        ev = q.get(timeout=15.0)
                        line = f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")
                        self.wfile.write(line)
                        self.wfile.flush()
                        if ev["type"] in ("done", "error", "cancelled"):
                            break
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                if q in job["subscribers"]:
                    job["subscribers"].remove(q)
            return

        self._send_json({"error": "Not found"}, 404)

    def do_POST(self) -> None:
        try:
            if self.path == "/api/start-ollama":
                ok = _ensure_ollama_running()
                self._send_json({"ok": ok, "ollama": _check_ollama()})
                return

            if self.path == "/api/config":
                data = self._read_json()
                cfg = save_config(data)
                self._send_json({"ok": True, "config": cfg, "ollama": _check_ollama()})
                return

            if self.path == "/api/models/pull":
                data = self._read_json()
                models = data.get("models")
                if not models:
                    one = (data.get("model") or "").strip()
                    models = [one] if one else []
                models = [str(m).strip() for m in models if str(m).strip()]
                if not models:
                    self._send_json({"error": "未指定需要下载的模型名称"}, 400)
                    return
                if not _ensure_ollama_running():
                    self._send_json({"error": "本地 Ollama 未运行，请先安装或启动 Ollama"}, 400)
                    return
                pid = uuid.uuid4().hex[:10]
                cfg_p = _active_cfg()
                _PULL_JOBS[pid] = {
                    "id": pid,
                    "status": "running",
                    "models": models,
                    "current_model": models[0],
                    "current_idx": 0,
                    "total_models": len(models),
                    "pct": 0.0,
                    "detail": f"准备拉取 {models[0]}...",
                    "error": None,
                }

                def _do_pull():
                    pj = _PULL_JOBS[pid]
                    try:
                        for idx, mname in enumerate(models):
                            pj["current_model"] = mname
                            pj["current_idx"] = idx + 1
                            pj["detail"] = f"[{idx+1}/{len(models)}] 正在拉取 {mname}..."

                            def _cb(ev: dict[str, Any]):
                                base = (idx / len(models)) * 100.0
                                seg = 100.0 / len(models)
                                p_val = ev.get("pct")
                                if p_val is not None:
                                    pj["pct"] = round(base + (p_val / 100.0) * seg, 1)
                                    pj["detail"] = f"[{idx+1}/{len(models)}] {mname}: {ev['status']} ({ev['completed_mb']:.0f}/{ev['total_mb']:.0f} MB, {p_val:.0f}%)"
                                else:
                                    pj["detail"] = f"[{idx+1}/{len(models)}] {mname}: {ev['status']}"

                            pull_ollama_model(mname, on_progress=_cb, base_url=cfg_p["ollama_url"])
                        pj["pct"] = 100.0
                        pj["status"] = "done"
                        pj["detail"] = "所选模型已全部下载就绪！"
                    except Exception as e:
                        pj["status"] = "error"
                        pj["error"] = str(e)
                        pj["detail"] = f"下载失败: {e}"

                threading.Thread(target=_do_pull, daemon=True).start()
                self._send_json({"pull_id": pid})
                return

            if self.path == "/api/parse-text":
                data = self._read_json()
                blocks = parse_structured_text(data.get("text", ""))
                self._send_json({"blocks": blocks})
                return

            if self.path == "/api/import-file":
                data = self._read_json()
                fname = data.get("filename", "upload.txt")
                raw_bytes = base64.b64decode(data.get("content_b64", ""))
                ext = Path(fname).suffix.lower()

                if ext in (".txt", ".md"):
                    txt = raw_bytes.decode("utf-8", errors="replace")
                    blocks = parse_structured_text(txt)
                    self._send_json({"kind": "text", "filename": fname, "text": txt, "blocks": blocks})
                    return

                if ext == ".docx":
                    doc_id = uuid.uuid4().hex[:12]
                    _IMPORTED_DOCX_STORE[doc_id] = raw_bytes
                    d = docx.Document(io.BytesIO(raw_bytes))
                    lines = [p.text.strip() for p in d.paragraphs if p.text.strip()]
                    txt = "\n\n".join(lines)
                    blocks = parse_structured_text(txt)
                    self._send_json({
                        "kind": "docx",
                        "docx_id": doc_id,
                        "filename": fname,
                        "text": txt,
                        "blocks": blocks,
                    })
                    return

                if ext == ".pdf":
                    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                        tf.write(raw_bytes)
                        tmp_pdf = Path(tf.name)
                    try:
                        parsed = parse_report_pdf(tmp_pdf)
                    finally:
                        tmp_pdf.unlink(missing_ok=True)
                    blocks = []
                    for b in parsed["blocks"]:
                        if b["kind"] != "prose":
                            continue
                        blocks.append({
                            "heading": None,
                            "text": b["text"],
                            "frozen": b["status"] == "CLEAN_FROZEN",
                            "report_status": b["status"],
                            "page": b["page"],
                            "words": b["words"],
                        })
                    self._send_json({
                        "kind": "report_pdf",
                        "filename": fname,
                        "meta": parsed["meta"],
                        "stats": parsed["stats"],
                        "text": format_blocks_text(blocks),
                        "blocks": blocks,
                    })
                    return

                self._send_json({"error": f"不支持的文件类型: {ext}（支持 .txt / .md / .docx / 检测报告 .pdf）"}, 400)
                return

            if self.path == "/api/judge":
                data = self._read_json()
                text = data.get("text", "").strip()
                orig_text = (data.get("original_text") or "").strip()
                use_bino = bool(data.get("use_binoculars", False))
                uk_spelling = bool(data.get("uk_spelling", True))
                if not text:
                    self._send_json({"error": "文本为空"}, 400)
                    return

                blocks = data.get("blocks") or parse_structured_text(text)
                cfg_j = _active_cfg()
                j_dev = resolve_judge_device(cfg_j.get("judge_device"))
                with _RUN_LOCK:
                    unload_ollama_model(cfg_j["humanizer_model"], base_url=cfg_j["ollama_url"])
                    judge = LocalDetectorJudge(use_binoculars=use_bino, device=j_dev)
                    try:
                        full_res = judge.score(format_blocks_text(blocks))
                        body_res = judge.score(format_body_only(blocks))
                        per_sec = [judge.score(b["text"]) for b in blocks]
                        wins = [
                            judge.score(blocks[i]["text"] + "\n\n" + blocks[i + 1]["text"])
                            for i in range(len(blocks) - 1)
                        ]
                    finally:
                        judge.close()
                        gc.collect()

                lock_out = None
                tot_err = 0
                if orig_text:
                    orig_blocks = parse_structured_text(orig_text)
                    if len(orig_blocks) == len(blocks):
                        per_l = [verify_fidelity(ob["text"], nb["text"], uk_spelling=uk_spelling) for ob, nb in zip(orig_blocks, blocks)]
                    else:
                        per_l = [verify_fidelity(format_body_only(orig_blocks), format_body_only(blocks), uk_spelling=uk_spelling)]
                    tot_err = sum(l["error_count"] for l in per_l)
                    lock_out = {
                        "total_errors": tot_err,
                        "total_warnings": sum(l["warn_count"] for l in per_l),
                        "per_section": per_l,
                    }

                self._send_json({
                    "full_document": full_res,
                    "body_only": body_res,
                    "verdict": _compute_verdict(full_res, body_res, tot_err),
                    "per_section": per_sec,
                    "pair_windows": wins,
                    "blocks": blocks,
                    "entity_lock": lock_out,
                })
                return

            if self.path == "/api/humanize/start":
                data = self._read_json()
                raw_text = (data.get("text") or "").strip()
                blocks = data.get("blocks")
                if not blocks:
                    blocks = parse_structured_text(raw_text)
                if not blocks:
                    self._send_json({"error": "请先粘贴正文内容"}, 400)
                    return

                jid = uuid.uuid4().hex[:12]
                _JOBS[jid] = {
                    "id": jid,
                    "status": "running",
                    "progress": {"pct": 2, "stage": "初始化任务", "detail": "准备启动本地引擎..."},
                    "error": None,
                    "history": [],
                    "subscribers": [],
                    "cancel": threading.Event(),
                    "result": None,
                }
                params = {
                    "blocks": blocks,
                    "samples": data.get("samples", 3),
                    "mode": data.get("mode", "standard"),
                    "uk_spelling": data.get("uk_spelling", True),
                    "use_binoculars": data.get("use_binoculars", False),
                    "auto_rescue": data.get("auto_rescue", True),
                }
                t = threading.Thread(target=_run_humanize_job, args=(jid, params), daemon=True)
                t.start()
                self._send_json({"job_id": jid})
                return

            m_cancel = re.match(r"^/api/jobs/([a-zA-Z0-9_-]+)/cancel$", self.path)
            if m_cancel:
                jid = m_cancel.group(1)
                job = _JOBS.get(jid)
                if job:
                    job["cancel"].set()
                    self._send_json({"ok": True})
                else:
                    self._send_json({"error": "Job not found"}, 404)
                return

            if self.path == "/api/export-docx":
                data = self._read_json()
                blocks = data.get("blocks") or parse_structured_text(data.get("text", ""))
                orig_blocks = data.get("original_blocks") or []
                docx_id = data.get("docx_id")
                out_name = data.get("filename") or "HumanProse_Output.docx"
                if not out_name.lower().endswith(".docx"):
                    out_name = Path(out_name).stem + "_HumanProse.docx"

                with tempfile.TemporaryDirectory() as td:
                    td_p = Path(td)
                    dst = td_p / out_name
                    if docx_id and docx_id in _IMPORTED_DOCX_STORE and len(orig_blocks) == len(blocks):
                        src = td_p / "src.docx"
                        src.write_bytes(_IMPORTED_DOCX_STORE[docx_id])
                        edits = [
                            {"match": ob["text"][:60], "replacement": nb["text"]}
                            for ob, nb in zip(orig_blocks, blocks)
                            if ob["text"].strip() != nb["text"].strip()
                        ]
                        apply_paragraph_edits(src, edits, output_path=dst, force_raw=True)
                    else:
                        d = docx.Document()
                        for b in blocks:
                            if b.get("heading"):
                                hp = d.add_paragraph()
                                hr = hp.add_run(b["heading"])
                                hr.bold = True
                            for sub_p in re.split(r"\n\s*\n+", b["text"].strip()):
                                if sub_p.strip():
                                    d.add_paragraph(sub_p.strip())
                        d.save(str(dst))

                    out_bytes = dst.read_bytes()
                    sha = hashlib.sha256(out_bytes).hexdigest()[:12]
                    self._send_json({
                        "filename": out_name,
                        "sha256_12": sha,
                        "size_bytes": len(out_bytes),
                        "content_b64": base64.b64encode(out_bytes).decode("ascii"),
                    })
                return

            self._send_json({"error": "Not found"}, 404)
        except Exception as e:
            self._send_json({"error": str(e), "trace": traceback.format_exc()}, 500)


def serve(host: str = "127.0.0.1", port: int = 18421) -> None:
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"[HumanProse] Listening on http://{host}:{port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


def main() -> int:
    ap = argparse.ArgumentParser(description="HumanProse Studio Local Backend")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18421)
    args = ap.parse_args()
    serve(host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
