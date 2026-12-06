#!/usr/bin/env python3
"""
HumanProse Studio CLI — Hardware inspection, offline dual-architecture evaluation,
deterministic STEM Entity Lock verification, OOXML Word sync, and local server launcher.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core import __version__
from core.docx_sync import apply_paragraph_edits, file_fingerprint
from core.entity_lock import verify_fidelity
from core.hardware import (
    MODEL_TIERS,
    detect_hardware,
    find_ollama_binary,
    is_verified_humanizer,
    load_config,
    save_config,
)
from core.humanizer_engine import list_ollama_models, pull_ollama_model
from core.report_parser import parse_report_pdf
from core.shortcuts import install_shortcut


def cmd_hardware(args: argparse.Namespace) -> int:
    hw = detect_hardware()
    cfg = load_config()
    out = {
        "version": __version__,
        "hardware": hw,
        "recommended_tier": MODEL_TIERS[hw["recommended_tier"]],
        "active_config": cfg,
        "ollama_binary": find_ollama_binary(),
    }
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        print(f"HumanProse Studio v{__version__}")
        print(f"  OS / Arch       : {hw['os']} ({hw['arch']})")
        print(f"  CPU             : {hw['cpu']}")
        print(f"  Accelerator     : {hw['accelerator_summary']}")
        print(f"  Recommended Tier: {hw['recommended_tier']} -> {MODEL_TIERS[hw['recommended_tier']]['name']}")
        print(f"  Active Humanizer: {cfg['humanizer_model']} (verified={is_verified_humanizer(cfg['humanizer_model'])})")
        print(f"  Active Reorder  : {cfg['reorder_model']}")
        print(f"  Active Embedding: {cfg['embed_model']}")
        print(f"  Judge Device    : {cfg['judge_device']} (recommended={hw['recommended_judge_device']})")
        print(f"  Ollama Binary   : {out['ollama_binary'] or 'NOT FOUND'}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    hw = detect_hardware()
    ollama_bin = find_ollama_binary()
    installed = []
    ollama_ok = False
    try:
        installed = [m.get("name", "") for m in list_ollama_models()]
        ollama_ok = True
    except Exception:
        ollama_ok = False

    cfg = load_config(installed)
    has_hum = any(cfg["humanizer_model"] in m or m in cfg["humanizer_model"] for m in installed)
    has_re = any(cfg["reorder_model"] in m or m.startswith(cfg["reorder_model"].split(":")[0]) for m in installed)
    has_emb = any(cfg["embed_model"] in m or "embedding" in m for m in installed)

    # Quick offline check of Entity Lock
    lock_ok = verify_fidelity("Read ten pages and keep 25% accuracy.", "Read 10 pages and keep 25% accuracy.")["error_count"] == 0
    fab_ok = verify_fidelity("AI helps learning.", "In 2024, 18 million students spent $45 billion.")["error_count"] >= 3

    report = {
        "ok": bool(ollama_ok and has_hum and lock_ok and fab_ok),
        "version": __version__,
        "hardware": hw,
        "ollama_binary": ollama_bin,
        "ollama_running": ollama_ok,
        "installed_models": installed,
        "active_config": cfg,
        "checks": {
            "humanizer_ready": has_hum,
            "reorder_ready": has_re,
            "embed_ready": has_emb,
            "entity_lock_self_test": bool(lock_ok and fab_ok),
        },
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["ok"] else 1


def cmd_set_tier(args: argparse.Namespace) -> int:
    updates = {"tier": args.tier}
    if args.humanizer:
        updates["humanizer_model"] = args.humanizer
        updates["keep_custom_models"] = True
    if args.reorder:
        updates["reorder_model"] = args.reorder
    if args.embed:
        updates["embed_model"] = args.embed
    if args.judge_device:
        updates["judge_device"] = args.judge_device
    cfg = save_config(updates)
    print(json.dumps(cfg, indent=2, ensure_ascii=False))
    if args.pull:
        for m in [cfg["humanizer_model"], cfg["reorder_model"], cfg["embed_model"]]:
            print(f"Pulling {m}...", flush=True)
            pull_ollama_model(m)
    return 0


def cmd_judge(args: argparse.Namespace) -> int:
    from core.local_judge import LocalDetectorJudge

    txt = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
    cfg = load_config()
    judge = LocalDetectorJudge(use_binoculars=args.binoculars, device=args.device or cfg["judge_device"])
    try:
        res = judge.score(txt.strip())
    finally:
        judge.close()
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def cmd_verify_lock(args: argparse.Namespace) -> int:
    before = Path(args.before).read_text(encoding="utf-8")
    after = Path(args.after).read_text(encoding="utf-8")
    res = verify_fidelity(before, after, uk_spelling=not args.us)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["passed"] else 1


def cmd_parse_pdf(args: argparse.Namespace) -> int:
    res = parse_report_pdf(args.pdf)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def cmd_apply_docx(args: argparse.Namespace) -> int:
    edits = json.loads(Path(args.edits).read_text(encoding="utf-8"))
    res = apply_paragraph_edits(
        args.docx,
        edits=edits,
        output_path=args.out,
        uk_spelling=not args.us,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("status") == "OK" else 1


def cmd_install_shortcut(args: argparse.Namespace) -> int:
    res = install_shortcut(
        desktop=not args.no_desktop,
        app_dir=args.app_dir,
        prefer_native_macos=not args.lite_bundle,
    )
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print(f"[HumanProse Studio] Shortcut installation ({res['platform']}):")
        for p in res.get("created", []):
            print(f"  + {p}")
        for n in res.get("notes", []):
            print(f"  * {n}")
    return 0 if res.get("ok") else 1


def cmd_serve(args: argparse.Namespace) -> int:
    from app.server import serve

    serve(host=args.host, port=args.port)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="humanprose", description="HumanProse Studio CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_hw = sub.add_parser("hardware", help="Detect local RAM/GPU and recommended model tier")
    p_hw.add_argument("--json", action="store_true")
    p_hw.set_defaults(func=cmd_hardware)

    p_doc = sub.add_parser("doctor", help="Run full deployment health & self-test diagnostics (JSON)")
    p_doc.set_defaults(func=cmd_doctor)

    p_tier = sub.add_parser("set-tier", help="Set hardware tier (lite/balanced/pro) or custom Ollama models")
    p_tier.add_argument("tier", choices=["lite", "balanced", "pro"])
    p_tier.add_argument("--humanizer", help="Custom Ollama humanizer model tag")
    p_tier.add_argument("--reorder", help="Custom Stage-1 reorder model tag")
    p_tier.add_argument("--embed", help="Custom embedding model tag")
    p_tier.add_argument("--judge-device", choices=["auto", "cpu", "cuda", "mps"])
    p_tier.add_argument("--pull", action="store_true", help="Pull configured Ollama models immediately")
    p_tier.set_defaults(func=cmd_set_tier)

    p_j = sub.add_parser("judge", help="Score a text file (or stdin) with local Vanguard + Tropa-Mini")
    p_j.add_argument("--file", help="Path to text file (reads stdin if omitted)")
    p_j.add_argument("--binoculars", action="store_true")
    p_j.add_argument("--device", choices=["auto", "cpu", "cuda", "mps"])
    p_j.set_defaults(func=cmd_judge)

    p_vl = sub.add_parser("verify-lock", help="Run deterministic STEM Entity Lock between before/after files")
    p_vl.add_argument("before")
    p_vl.add_argument("after")
    p_vl.add_argument("--us", action="store_true")
    p_vl.set_defaults(func=cmd_verify_lock)

    p_pdf = sub.add_parser("parse-pdf", help="Parse highlighted AI-report PDF into clean/flagged blocks")
    p_pdf.add_argument("pdf")
    p_pdf.set_defaults(func=cmd_parse_pdf)

    p_dx = sub.add_parser("apply-docx", help="Safely apply Entity-Lock-verified edits to a .docx file")
    p_dx.add_argument("docx")
    p_dx.add_argument("edits", help="JSON file containing [{match, replacement}, ...]")
    p_dx.add_argument("--out", help="Output .docx path (default: in-place with timestamped backup)")
    p_dx.add_argument("--us", action="store_true")
    p_dx.set_defaults(func=cmd_apply_docx)

    p_sv = sub.add_parser("serve", help="Start the local HumanProse Studio HTTP backend")
    p_sv.add_argument("--host", default="127.0.0.1")
    p_sv.add_argument("--port", type=int, default=18421)
    p_sv.set_defaults(func=cmd_serve)

    p_sc = sub.add_parser("install-shortcut", help="Create desktop and app-menu / Applications shortcuts")
    p_sc.add_argument("--no-desktop", action="store_true", help="Only install in Applications / Start Menu / App Menu")
    p_sc.add_argument("--app-dir", help="Custom destination directory for macOS .app bundle")
    p_sc.add_argument("--lite-bundle", action="store_true", help="On macOS, create zero-Xcode .app launcher without compiling Swift")
    p_sc.add_argument("--json", action="store_true")
    p_sc.set_defaults(func=cmd_install_shortcut)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
