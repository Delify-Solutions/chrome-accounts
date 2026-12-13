#!/bin/bash
# build_app.sh -- wrap the control panel into a double-clickable macOS .app.
#
#   ./build_app.sh                 -> dist/ChromeAccounts.app + zip
#   ./build_app.sh --no-zip
#
# The bundle carries the whole toolkit in Contents/Resources/app and starts
# ui.py with the system python3. First launch of an unsigned bundle needs
# right-click -> Open (Gatekeeper), after that it is a normal app.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIST="$HERE/dist"
APP="$DIST/ChromeAccounts.app"
NAME="ChromeAccounts"
BUNDLE_ID="com.delify-solutions.chromeaccounts"
VERSION="1.0.0"
ZIP=1
[ "${1:-}" = "--no-zip" ] && ZIP=0

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/app"

# --- payload ---------------------------------------------------------------
cp -R "$HERE/chrome_ctl" "$APP/Contents/Resources/app/"
for item in ui.py ui.html run.py demo_site.py README.md HUONG-DAN.md; do
  [ -e "$HERE/$item" ] && cp "$HERE/$item" "$APP/Contents/Resources/app/"
done
mkdir -p "$APP/Contents/Resources/app/flows" "$APP/Contents/Resources/app/out"
[ -d "$HERE/flows" ] && cp "$HERE"/flows/*.json "$APP/Contents/Resources/app/flows/" 2>/dev/null || true
cp "$HERE/accounts.sample.txt" "$APP/Contents/Resources/app/" 2>/dev/null || true
cp "$HERE/accounts.sample.csv" "$APP/Contents/Resources/app/" 2>/dev/null || true
find "$APP/Contents/Resources/app" -name '__pycache__' -type d -prune -exec rm -rf {} +

# --- executable ------------------------------------------------------------
cat > "$APP/Contents/MacOS/$NAME" <<'LAUNCHER'
#!/bin/bash
# Resolve the payload next to this executable and start the panel.
set -e
SELF_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$SELF_DIR/../Resources/app"
cd "$APP_DIR" || exit 1

PYTHON=""
for cand in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if [ -x "$cand" ]; then PYTHON="$cand"; break; fi
done
if [ -z "$PYTHON" ]; then
  PYTHON="$(command -v python3 || true)"
fi
if [ -z "$PYTHON" ]; then
  osascript -e 'display alert "python3 not found" message "Install the Xcode Command Line Tools (xcode-select --install) or Homebrew python3, then reopen ChromeAccounts."' >/dev/null 2>&1 || true
  exit 1
fi

# Keep data out of the bundle when it cannot be written.
if [ ! -w "$APP_DIR" ]; then
  export CHROME_ACCOUNTS_DATA="$HOME/Library/Application Support/ChromeAccounts"
  mkdir -p "$CHROME_ACCOUNTS_DATA"
fi

exec "$PYTHON" ui.py "$@"
LAUNCHER
chmod +x "$APP/Contents/MacOS/$NAME"

# --- plist ----------------------------------------------------------------
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$NAME</string>
  <key>CFBundleDisplayName</key><string>Chrome Accounts</string>
  <key>CFBundleIdentifier</key><string>$BUNDLE_ID</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>$NAME</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>LSUIElement</key><false/>
</dict>
</plist>
PLIST

# --- zip ------------------------------------------------------------------
if [ "$ZIP" = "1" ]; then
  rm -f "$DIST/$NAME-macos.zip"
  (cd "$DIST" && /usr/bin/zip -qry "$NAME-macos.zip" "$NAME.app")
  echo "built: $APP"
  echo "zip:   $DIST/$NAME-macos.zip ($(du -h "$DIST/$NAME-macos.zip" | cut -f1))"
else
  echo "built: $APP"
fi
echo
echo "Run it:  open \"$APP\"      (or double-click in Finder)"
echo "Panel:   http://127.0.0.1:8788"
