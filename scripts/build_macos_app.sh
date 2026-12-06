#!/usr/bin/env bash
set -euo pipefail

# Build a native macOS .app bundle for HumanProse Studio with zero hardcoded user paths.
# Usage: ./scripts/build_macos_app.sh [--out "/Applications/HumanProse Studio.app"]

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_PATH="/Applications/HumanProse Studio.app"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out) APP_PATH="$2"; shift 2 ;;
    *) echo "Unknown arg: $1"; exit 1 ;;
  esac
done

if ! command -v swiftc >/dev/null 2>&1; then
  echo "[ERROR] swiftc not found. Install Xcode Command Line Tools first: xcode-select --install"
  exit 1
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "[1/4] Generating Retina AppIcon.icns..."
swift "$REPO_ROOT/macos/make_icon.swift" "$TMP_DIR/icon_1024.png"
ICONSET="$TMP_DIR/AppIcon.iconset"
mkdir -p "$ICONSET"
for sz in 16 32 64 128 256 512; do
  sips -z "$sz" "$sz" "$TMP_DIR/icon_1024.png" --out "$ICONSET/icon_${sz}x${sz}.png" >/dev/null
  dbl=$((sz * 2))
  sips -z "$dbl" "$dbl" "$TMP_DIR/icon_1024.png" --out "$ICONSET/icon_${sz}x${sz}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$TMP_DIR/AppIcon.icns"

echo "[2/4] Compiling native Swift WKWebView launcher..."
mkdir -p "$APP_PATH/Contents/MacOS" "$APP_PATH/Contents/Resources"
swiftc -O "$REPO_ROOT/macos/HumanProseApp.swift" \
  -framework Cocoa -framework WebKit \
  -o "$APP_PATH/Contents/MacOS/HumanProseStudio"
cp "$TMP_DIR/AppIcon.icns" "$APP_PATH/Contents/Resources/AppIcon.icns"

echo "[3/4] Writing Info.plist (pointing to $REPO_ROOT)..."
cat > "$APP_PATH/Contents/Info.plist" << PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>en</string>
  <key>CFBundleDisplayName</key>
  <string>HumanProse Studio</string>
  <key>CFBundleExecutable</key>
  <string>HumanProseStudio</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundleIdentifier</key>
  <string>io.github.humanprose.studio</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>HumanProse Studio</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>1.0.0</string>
  <key>CFBundleVersion</key>
  <string>1</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>HumanProseRepoPath</key>
  <string>${REPO_ROOT}</string>
</dict>
</plist>
PLIST

echo "[4/4] Applying ad-hoc codesign..."
codesign --force --deep --sign - "$APP_PATH"

echo "[OK] Built native macOS app: $APP_PATH"
echo "     Launch with: open \"$APP_PATH\""
