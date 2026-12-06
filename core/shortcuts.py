#!/usr/bin/env python3
"""
Cross-platform Desktop & Application Launcher Shortcut Installer for HumanProse Studio.

Creates native, double-clickable shortcuts with zero third-party dependencies:
  - macOS   : Builds native WKWebView /Applications/HumanProse Studio.app (if swiftc is available),
              or creates a zero-Xcode shell-backed .app bundle in /Applications (or ~/Applications),
              plus an optional Desktop alias.
  - Windows : Creates Start Menu + optional Desktop .lnk shortcuts pointing to pythonw.exe launch.py
              (no black console window) with a custom multi-resolution .ico icon.
  - Linux   : Installs a standard XDG ~/.local/share/applications/humanprose-studio.desktop entry
              plus an optional ~/Desktop/HumanProse Studio.desktop launcher with SVG icon.
"""
from __future__ import annotations

import os
import platform
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_NAME = "HumanProse Studio"


def _resolve_venv_python(windows_gui: bool = False) -> Path:
    if platform.system() == "Windows":
        cands = (
            [REPO_ROOT / ".venv" / "Scripts" / "pythonw.exe", REPO_ROOT / ".venv" / "Scripts" / "python.exe"]
            if windows_gui
            else [REPO_ROOT / ".venv" / "Scripts" / "python.exe"]
        )
        for p in cands:
            if p.exists():
                return p
        return Path(sys.executable)
    p = REPO_ROOT / ".venv" / "bin" / "python"
    return p if p.exists() else Path(sys.executable)


def _install_macos(desktop: bool = True, app_dir: str | None = None, prefer_native: bool = True) -> dict[str, Any]:
    created: list[str] = []
    notes: list[str] = []

    if app_dir:
        base_dir = Path(app_dir).expanduser().resolve()
    else:
        apps = Path("/Applications")
        base_dir = apps if os.access(apps, os.W_OK) else (Path.home() / "Applications")
    base_dir.mkdir(parents=True, exist_ok=True)
    app_path = base_dir / f"{APP_NAME}.app"

    build_script = REPO_ROOT / "scripts" / "build_macos_app.sh"
    used_native = False
    if prefer_native and shutil.which("swiftc") and build_script.exists():
        res = subprocess.run(
            ["bash", str(build_script), "--out", str(app_path)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if res.returncode == 0 and app_path.exists():
            used_native = True
            created.append(str(app_path))
            notes.append("Built native Swift WKWebView macOS app bundle.")
        else:
            notes.append(f"Native Swift build skipped ({res.stderr.strip()[:120]}); creating zero-Xcode launcher bundle.")

    if not used_native:
        # Zero-Xcode fallback: standard macOS .app bundle wrapping .venv/bin/python launch.py
        macos_dir = app_path / "Contents" / "MacOS"
        res_dir = app_path / "Contents" / "Resources"
        macos_dir.mkdir(parents=True, exist_ok=True)
        res_dir.mkdir(parents=True, exist_ok=True)

        py_bin = _resolve_venv_python()
        launcher = macos_dir / "HumanProseStudio"
        launcher.write_text(
            f"""#!/usr/bin/env bash
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
cd "{REPO_ROOT}"
exec "{py_bin}" "{REPO_ROOT / 'launch.py'}"
""",
            encoding="utf-8",
        )
        launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        plist = app_path / "Contents" / "Info.plist"
        plist.write_text(
            f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDisplayName</key>
  <string>{APP_NAME}</string>
  <key>CFBundleExecutable</key>
  <string>HumanProseStudio</string>
  <key>CFBundleIdentifier</key>
  <string>io.github.humanprose.studio</string>
  <key>CFBundleName</key>
  <string>{APP_NAME}</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>1.0.1</string>
  <key>LSUIElement</key>
  <true/>
  <key>HumanProseRepoPath</key>
  <string>{REPO_ROOT}</string>
</dict>
</plist>
""",
            encoding="utf-8",
        )
        created.append(str(app_path))
        notes.append("Created zero-Xcode macOS .app bundle (opens browser UI on double-click).")

    if desktop:
        desk_dir = Path.home() / "Desktop"
        if desk_dir.exists() and os.access(desk_dir, os.W_OK):
            desk_link = desk_dir / f"{APP_NAME}.app"
            desk_alias = desk_dir / APP_NAME
            # Prefer a clean symlink on Desktop (non-intrusive, no Finder AppleEvents prompt required)
            try:
                if desk_link.is_symlink() or desk_link.exists():
                    if desk_link.is_symlink():
                        desk_link.unlink()
                if not desk_link.exists() and not desk_alias.exists():
                    desk_link.symlink_to(app_path)
                    created.append(str(desk_link))
            except Exception as e:
                notes.append(f"Desktop shortcut skipped: {e}")

    return {"ok": True, "platform": "macOS", "native_app": used_native, "created": created, "notes": notes}


def _install_windows(desktop: bool = True) -> dict[str, Any]:
    created: list[str] = []
    notes: list[str] = []
    pyw = _resolve_venv_python(windows_gui=True)
    launch_py = REPO_ROOT / "launch.py"
    ico = REPO_ROOT / "assets" / "icon.ico"

    start_menu = Path(os.environ.get("APPDATA", str(Path.home()))) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{APP_NAME}.lnk"
    targets = [start_menu]
    if desktop:
        desk = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop" / f"{APP_NAME}.lnk"
        targets.append(desk)

    def _ps_esc(s: str) -> str:
        return s.replace("'", "''")

    ps_lines = ["$ws = New-Object -ComObject WScript.Shell"]
    for lnk in targets:
        lnk.parent.mkdir(parents=True, exist_ok=True)
        ps_lines.append(f"$s = $ws.CreateShortcut('{_ps_esc(str(lnk))}')")
        ps_lines.append(f"$s.TargetPath = '{_ps_esc(str(pyw))}'")
        ps_lines.append(f"$s.Arguments = '\"{_ps_esc(str(launch_py))}\"'")
        ps_lines.append(f"$s.WorkingDirectory = '{_ps_esc(str(REPO_ROOT))}'")
        ps_lines.append(f"$s.Description = 'HumanProse Studio — Local Academic Prose Workbench'")
        if ico.exists():
            ps_lines.append(f"$s.IconLocation = '{_ps_esc(str(ico))},0'")
        ps_lines.append("$s.WindowStyle = 7")
        ps_lines.append("$s.Save()")

    res = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "\n".join(ps_lines)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Failed creating Windows shortcut: {res.stderr.strip()}")
    for lnk in targets:
        if lnk.exists():
            created.append(str(lnk))
    notes.append("Created console-free Windows shortcuts via pythonw.exe.")
    return {"ok": True, "platform": "Windows", "created": created, "notes": notes}


def _install_linux(desktop: bool = True) -> dict[str, Any]:
    created: list[str] = []
    notes: list[str] = []
    py_bin = _resolve_venv_python()
    launch_py = REPO_ROOT / "launch.py"
    icon_svg = REPO_ROOT / "assets" / "icon.svg"

    desktop_entry = f"""[Desktop Entry]
Version=1.0
Type=Application
Name={APP_NAME}
Comment=100% local, hardware-adaptive academic prose workbench
Exec="{py_bin}" "{launch_py}"
Path={REPO_ROOT}
Icon={icon_svg}
Terminal=false
Categories=Office;Education;Utility;
StartupNotify=true
"""

    app_menu = Path.home() / ".local" / "share" / "applications" / "humanprose-studio.desktop"
    app_menu.parent.mkdir(parents=True, exist_ok=True)
    app_menu.write_text(desktop_entry, encoding="utf-8")
    app_menu.chmod(app_menu.stat().st_mode | stat.S_IXUSR)
    created.append(str(app_menu))

    if desktop:
        desk_dir = Path.home() / "Desktop"
        if desk_dir.exists() and os.access(desk_dir, os.W_OK):
            desk_file = desk_dir / f"{APP_NAME}.desktop"
            desk_file.write_text(desktop_entry, encoding="utf-8")
            desk_file.chmod(desk_file.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            if shutil.which("gio"):
                subprocess.run(
                    ["gio", "set", str(desk_file), "metadata::trusted", "true"],
                    capture_output=True,
                    timeout=5,
                )
            created.append(str(desk_file))

    notes.append("Installed XDG application menu launcher.")
    return {"ok": True, "platform": "Linux", "created": created, "notes": notes}


def install_shortcut(
    desktop: bool = True,
    app_dir: str | None = None,
    prefer_native_macos: bool = True,
) -> dict[str, Any]:
    sys_name = platform.system()
    if sys_name == "Darwin":
        return _install_macos(desktop=desktop, app_dir=app_dir, prefer_native=prefer_native_macos)
    if sys_name == "Windows":
        return _install_windows(desktop=desktop)
    return _install_linux(desktop=desktop)
