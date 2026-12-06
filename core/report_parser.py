#!/usr/bin/env python3
"""
Highlighted AI-Detection Report PDF Parser & Paragraph Freeze Slicer.

Parses highlighted PDF diagnostic reports cleanly along section headings and vertical
paragraph gaps, separating clean (unhighlighted) paragraphs from cyan-flagged and
purple-flagged spans so clean blocks can be automatically locked (frozen).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pymupdf as fitz


def _classify_fill(fill: tuple[float, ...] | None) -> str | None:
    if not fill or len(fill) < 3:
        return None
    r, g, b = fill[0], fill[1], fill[2]
    if b > 0.78 and g > 0.72 and r < 0.82 and (b - r) > 0.08:
        return "cyan"
    if r > 0.62 and b > 0.72 and g < 0.76 and (b - g) > 0.08 and (r - g) > 0.04:
        return "purple"
    return None


def _parse_headline(doc: fitz.Document) -> dict[str, Any]:
    p1 = doc[0].get_text("text") if len(doc) > 0 else ""
    pct_m = re.search(r"(\*|\d{1,3})%\s*detected as AI", p1, flags=re.I)
    ai_gen_m = re.search(r"(\d+)\s+AI-generated\s+(\d{1,3})%", p1, flags=re.I)
    ai_para_m = re.search(r"AI-generated text that was AI-paraphrased\s*(\d{1,3})%", p1, flags=re.I)
    return {
        "headline_ai_pct": pct_m.group(1) if pct_m else None,
        "ai_generated_segments": int(ai_gen_m.group(1)) if ai_gen_m else None,
        "ai_generated_pct": int(ai_gen_m.group(2)) if ai_gen_m else None,
        "ai_paraphrased_pct": int(ai_para_m.group(1)) if ai_para_m else 0,
        "total_pages": len(doc),
    }


def _block_kind(text: str) -> str:
    t = text.strip()
    if re.match(r"^(Figure|Fig\.|Table)\s+\d+", t):
        return "caption"
    if re.match(r"^\d+(\.\d+)*\.?\s+[A-Z]", t) and len(t.split()) <= 16:
        return "heading"
    if t.count("×") >= 3 or re.search(r"\b(pts|S/m|Ω·m)\s+\d", t):
        return "table_or_eq"
    return "prose"


def _is_heading_line(line_text: str) -> bool:
    t = line_text.strip()
    return bool(re.match(r"^\d+(\.\d+)*\.?\s+[A-Z]", t) and len(t.split()) <= 16 and not t.endswith("."))


def _group_page_paragraphs(page: fitz.Page, cyan_rects: list[fitz.Rect], purple_rects: list[fitz.Rect]) -> list[dict[str, Any]]:
    page_h = page.rect.height
    words = [w for w in page.get_text("words") if 52 < w[1] < page_h - 42]
    if not words:
        return []

    words.sort(key=lambda w: (round(((w[1] + w[3]) / 2.0) / 5.0), w[0]))
    lines: list[dict[str, Any]] = []
    for w in words:
        cy = (w[1] + w[3]) / 2.0
        if not lines or abs(cy - lines[-1]["cy"]) > 6.5:
            lines.append({"cy": cy, "y0": w[1], "y1": w[3], "words": [w]})
        else:
            lines[-1]["words"].append(w)
            lines[-1]["y0"] = min(lines[-1]["y0"], w[1])
            lines[-1]["y1"] = max(lines[-1]["y1"], w[3])

    for ln in lines:
        ln["words"].sort(key=lambda w: w[0])
        ln["text"] = " ".join(w[4] for w in ln["words"]).strip()
        c_cnt = sum(
            1 for w in ln["words"]
            if any(r.contains(fitz.Point((w[0] + w[2]) / 2.0, (w[1] + w[3]) / 2.0)) for r in cyan_rects)
        )
        p_cnt = sum(
            1 for w in ln["words"]
            if any(r.contains(fitz.Point((w[0] + w[2]) / 2.0, (w[1] + w[3]) / 2.0)) for r in purple_rects)
        )
        ln["c_cnt"] = c_cnt
        ln["p_cnt"] = p_cnt
        ln["is_heading"] = _is_heading_line(ln["text"])

    gaps = [lines[i]["y0"] - lines[i - 1]["y1"] for i in range(1, len(lines)) if lines[i]["y0"] > lines[i - 1]["y1"]]
    med_gap = sorted(gaps)[len(gaps) // 2] if gaps else 4.0
    para_gap_thresh = max(med_gap * 1.85, 8.5)

    paras: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for ln in lines:
        if ln["is_heading"]:
            if cur:
                paras.append(cur)
                cur = []
            paras.append([ln])
            continue
        if not cur:
            cur = [ln]
            continue
        prev = cur[-1]
        v_gap = ln["y0"] - prev["y1"]
        is_bullet = bool(re.match(r"^[•\-]\s", ln["text"]))
        if v_gap > para_gap_thresh or is_bullet:
            paras.append(cur)
            cur = [ln]
        else:
            cur.append(ln)
    if cur:
        paras.append(cur)

    out = []
    for plines in paras:
        all_w = [w for ln in plines for w in ln["words"]]
        raw_txt = " ".join(ln["text"] for ln in plines).strip()
        clean_txt = re.sub(r"^[•\-]\s*", "", raw_txt).strip()
        out.append({
            "words_list": all_w,
            "text": clean_txt,
            "c_cnt": sum(ln["c_cnt"] for ln in plines),
            "p_cnt": sum(ln["p_cnt"] for ln in plines),
        })
    return out


def parse_report_pdf(pdf_path: str | Path, target_pct: float = 15.0) -> dict[str, Any]:
    path = Path(pdf_path).expanduser().resolve()
    doc = fitz.open(str(path))
    meta = _parse_headline(doc)

    start_page = 0
    for i in range(min(3, len(doc))):
        txt = doc[i].get_text("text")
        if "detected as AI" in txt and "Disclaimer" in txt:
            start_page = i + 1
            break
    if start_page == 0 and len(doc) > 1:
        start_page = 1

    blocks: list[dict[str, Any]] = []
    block_uid = 0

    for pno in range(start_page, len(doc)):
        page = doc[pno]
        cyan_rects: list[fitz.Rect] = []
        purple_rects: list[fitz.Rect] = []
        for d in page.get_drawings():
            kind = _classify_fill(d.get("fill"))
            if not kind:
                continue
            rect = d["rect"]
            if rect.width < 5 or rect.height < 4 or rect.height > 42:
                continue
            if kind == "cyan":
                cyan_rects.append(rect)
            elif kind == "purple":
                purple_rects.append(rect)

        for p in _group_page_paragraphs(page, cyan_rects, purple_rects):
            clean_txt = p["text"]
            wc = len(clean_txt.split())
            kind = _block_kind(clean_txt)
            if wc < 8 or kind == "heading":
                continue

            total_w = max(len(p["words_list"]), 1)
            c_ratio = p["c_cnt"] / total_w
            p_ratio = p["p_cnt"] / total_w
            if p_ratio >= 0.05:
                status = "PURPLE_PARAPHRASED"
            elif c_ratio >= 0.50:
                status = "CYAN_FULL"
            elif c_ratio >= 0.08:
                status = "CYAN_PARTIAL"
            else:
                status = "CLEAN_FROZEN"

            block_uid += 1
            blocks.append({
                "id": block_uid,
                "page": pno + 1,
                "kind": kind,
                "status": status,
                "words": wc,
                "cyan_words": p["c_cnt"],
                "purple_words": p["p_cnt"],
                "cyan_ratio": round(c_ratio, 3),
                "purple_ratio": round(p_ratio, 3),
                "text": clean_txt,
            })

    stitched: list[dict[str, Any]] = []
    for b in blocks:
        if (
            stitched
            and b["kind"] == "prose"
            and stitched[-1]["kind"] == "prose"
            and b["page"] == stitched[-1]["page"] + 1
            and not re.search(r"[.!?\"'\)]$", stitched[-1]["text"].strip())
            and re.match(r"^[a-z(\+−\-]", b["text"].strip())
        ):
            prev = stitched[-1]
            prev["text"] = prev["text"].rstrip() + " " + b["text"].lstrip()
            prev["words"] += b["words"]
            prev["cyan_words"] += b["cyan_words"]
            prev["purple_words"] += b["purple_words"]
            tot_w = max(prev["words"], 1)
            prev["cyan_ratio"] = round(min(1.0, prev["cyan_words"] / tot_w), 3)
            prev["purple_ratio"] = round(min(1.0, prev["purple_words"] / tot_w), 3)
            if prev["purple_ratio"] >= 0.05:
                prev["status"] = "PURPLE_PARAPHRASED"
            elif prev["cyan_ratio"] >= 0.50:
                prev["status"] = "CYAN_FULL"
            elif prev["cyan_ratio"] >= 0.08:
                prev["status"] = "CYAN_PARTIAL"
        else:
            stitched.append(b)

    for new_id, b in enumerate(stitched, 1):
        b["id"] = new_id
    blocks = stitched

    prose_blocks = [b for b in blocks if b["kind"] == "prose"]
    frozen_cnt = sum(1 for b in prose_blocks if b["status"] == "CLEAN_FROZEN")
    flagged_cnt = sum(1 for b in prose_blocks if b["status"] != "CLEAN_FROZEN")

    return {
        "meta": meta,
        "stats": {
            "total_blocks": len(blocks),
            "prose_blocks": len(prose_blocks),
            "frozen_clean_blocks": frozen_cnt,
            "flagged_blocks": flagged_cnt,
            "target_pct": target_pct,
        },
        "blocks": blocks,
    }
