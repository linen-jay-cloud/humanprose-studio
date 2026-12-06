#!/usr/bin/env python3
"""
Safe OOXML-Preserving Word (.docx) Paragraph Updater & SHA256 Fingerprint Verifier.

- Uses native python-docx paragraph/run manipulation (never corrupts XML schema order).
- Preserves paragraph style, alignment, and base font.
- Automatically enforces the deterministic Entity Lock fidelity gate before writing.
"""
from __future__ import annotations

import hashlib
import shutil
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import docx

from core.entity_lock import verify_fidelity


def file_fingerprint(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()[:12]
    mtime = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    first_prose = ""
    total_words = 0
    if path.suffix.lower() == ".docx":
        d = docx.Document(str(path))
        for p in d.paragraphs:
            t = p.text.strip()
            total_words += len(t.split())
            if not first_prose and len(t.split()) >= 12:
                first_prose = t[:120]
    return {
        "path": str(path),
        "sha256_12": sha,
        "mtime": mtime,
        "size_bytes": len(data),
        "total_words": total_words,
        "first_prose": first_prose,
    }


def validate_ooxml_zip(docx_path: Path) -> tuple[bool, list[str]]:
    errors = []
    try:
        with zipfile.ZipFile(docx_path, "r") as zf:
            xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            for rpr in root.iter(f"{w_ns}rPr"):
                tags = [child.tag.replace(w_ns, "") for child in rpr]
                if "sz" in tags and "b" in tags and tags.index("b") > tags.index("sz"):
                    errors.append("Invalid rPr order: <w:b> after <w:sz>")
                    break
                if "sz" in tags and "i" in tags and tags.index("i") > tags.index("sz"):
                    errors.append("Invalid rPr order: <w:i> after <w:sz>")
                    break
    except Exception as e:
        errors.append(f"OOXML parse error: {e}")
    return len(errors) == 0, errors


def _replace_paragraph_text_safely(paragraph, new_text: str) -> None:
    runs = paragraph.runs
    if not runs:
        paragraph.add_run(new_text)
        return
    runs[0].text = new_text
    for r in runs[1:]:
        r.text = ""


def apply_paragraph_edits(
    docx_path: str | Path,
    edits: list[dict[str, str]],
    output_path: str | Path | None = None,
    sync_paths: list[str | Path] | None = None,
    uk_spelling: bool = True,
    allow_warn_only: bool = True,
    force_raw: bool = False,
) -> dict[str, Any]:
    src = Path(docx_path).expanduser().resolve()
    dst = Path(output_path).expanduser().resolve() if output_path else src

    backup = None
    if dst == src:
        backup = src.with_name(f"{src.stem}.before_edit_{datetime.now().strftime('%Y%m%d_%H%M%S')}{src.suffix}")
        shutil.copy2(src, backup)

    doc = docx.Document(str(src))
    applied = []
    skipped = []
    fidelity_failures = []

    for idx, ed in enumerate(edits, 1):
        needle = ed["match"].strip()
        repl = ed["replacement"].strip()
        matched_paras = [p for p in doc.paragraphs if needle in p.text]
        if len(matched_paras) == 0:
            skipped.append({"index": idx, "reason": "no_match", "needle": needle[:80]})
            continue
        if len(matched_paras) > 1:
            skipped.append({"index": idx, "reason": f"ambiguous_{len(matched_paras)}_matches", "needle": needle[:80]})
            continue

        para = matched_paras[0]
        old_text = para.text
        fid = verify_fidelity(old_text, repl, uk_spelling=uk_spelling)
        if not fid["passed"] and not force_raw:
            fidelity_failures.append({"index": idx, "issues": fid["issues"], "needle": needle[:60]})
            continue

        _replace_paragraph_text_safely(para, repl)
        applied.append({
            "index": idx,
            "old_words": len(old_text.split()),
            "new_words": len(repl.split()),
            "fidelity": fid,
        })

    if fidelity_failures and not force_raw:
        return {
            "status": "BLOCKED_BY_ENTITY_LOCK",
            "backup": str(backup) if backup else None,
            "applied_count": 0,
            "fidelity_failures": fidelity_failures,
            "skipped": skipped,
        }

    doc.save(str(dst))
    ok_xml, xml_errs = validate_ooxml_zip(dst)
    if not ok_xml:
        if backup and backup.exists():
            shutil.copy2(backup, dst)
        return {
            "status": "ABORTED_OOXML_INVALID",
            "xml_errors": xml_errs,
            "backup": str(backup) if backup else None,
        }

    synced_fps = [file_fingerprint(dst)]
    for sp in (sync_paths or []):
        sp_path = Path(sp).expanduser().resolve()
        if sp_path != dst:
            sp_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, sp_path)
            synced_fps.append(file_fingerprint(sp_path))

    return {
        "status": "OK",
        "backup": str(backup) if backup else None,
        "applied_count": len(applied),
        "skipped": skipped,
        "ooxml_valid": True,
        "fingerprints": synced_fps,
        "details": applied,
    }
