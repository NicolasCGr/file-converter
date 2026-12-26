#!/bin/bash
# ============================================================================
#  File Converter - installer for macOS
#
#  Usage (in Terminal):   bash install.sh          (asks before optional extras)
#                         bash install.sh --yes    (installs everything, no questions)
#
#  What it does:
#    1. Makes sure Homebrew and Python 3.12 are installed
#    2. Optionally installs ffmpeg (audio/video) and LibreOffice (Office files)
#    3. Creates a private Python environment with the converter's libraries in
#       ~/Library/Application Support/FileConverter
#    4. Builds "File Converter.app" in /Applications (or ~/Applications)
#  Running it again updates everything. Remove it all with uninstall.sh.
# ============================================================================
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
APP_NAME="File Converter"
YES=0
[[ "${1:-}" == "--yes" || "${1:-}" == "-y" ]] && YES=1

SUPPORT="${FC_SUPPORT_DIR:-$HOME/Library/Application Support/FileConverter}"
VENV="$SUPPORT/venv"

bold()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()    { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn()  { printf '  \033[33m!\033[0m %s\n' "$*"; }
fail()  { printf '\n\033[31m✗ %s\033[0m\n' "$*"; exit 1; }
ask() {  # ask "Question" default(Y/N)
  local prompt="$1" def="${2:-Y}" reply
  if [[ $YES == 1 ]]; then return 0; fi
  if [[ $def == Y ]]; then prompt="$prompt [Y/n] "; else prompt="$prompt [y/N] "; fi
  read -r -p "  $prompt" reply </dev/tty || reply=""
  reply="${reply:-$def}"
  [[ "$reply" =~ ^[Yy] ]]
}

if [[ "$(uname)" != "Darwin" && -z "${FC_ALLOW_NON_MAC:-}" ]]; then
  fail "This installer is for macOS."
fi

bold "Installing $APP_NAME"
[[ -f "$HERE/app/file_converter.py" ]] || fail "Run this from the FileConverter folder (app/ is missing)."

# ---------------------------------------------------------------- Homebrew --
BREW=""
for b in /opt/homebrew/bin/brew /usr/local/bin/brew "$(command -v brew 2>/dev/null || true)"; do
  [[ -n "$b" && -x "$b" ]] && { BREW="$b"; break; }
done

if [[ -z "${FC_SKIP_BREW:-}" ]]; then
  if [[ -z "$BREW" ]]; then
    warn "Homebrew (the standard Mac package manager) isn't installed."
    if ask "Install Homebrew now? (it will ask for your Mac password)" Y; then
      /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
      for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [[ -x "$b" ]] && BREW="$b"; done
      [[ -n "$BREW" ]] || fail "Homebrew didn't install. See https://brew.sh and try again."
    fi
  fi
  if [[ -n "$BREW" ]]; then
    eval "$("$BREW" shellenv)"
    ok "Homebrew: $BREW"
  fi
fi

# ------------------------------------------------------------------ Python --
find_python() {
  local c
  for c in "${FC_PYTHON:-}" \
           "${BREW:+$("$BREW" --prefix 2>/dev/null)/opt/python@3.12/bin/python3.12}" \
           /opt/homebrew/opt/python@3.12/bin/python3.12 /usr/local/opt/python@3.12/bin/python3.12 \
           /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 \
           /opt/homebrew/opt/python@3.13/bin/python3.13 /usr/local/opt/python@3.13/bin/python3.13 \
           /Library/Frameworks/Python.framework/Versions/3.13/bin/python3.13; do
    [[ -n "$c" && -x "$c" ]] && { echo "$c"; return 0; }
  done
  return 1
}

PY="$(find_python || true)"
if [[ -z "$PY" ]]; then
  [[ -n "$BREW" ]] || fail "Python 3.12 is needed. Install Homebrew (https://brew.sh) or Python 3.12 from python.org, then run this again."
  bold "Installing Python 3.12 (Homebrew)…"
  "$BREW" install python@3.12
  PY="$(find_python || true)"
  [[ -n "$PY" ]] || fail "Couldn't find Python 3.12 after installing it."
fi
ok "Python: $PY ($("$PY" -c 'import sys; print(sys.version.split()[0])'))"

# --------------------------------------------------- optional helper tools --
if [[ -n "$BREW" ]]; then
  if command -v ffmpeg >/dev/null 2>&1; then
    ok "ffmpeg already installed (audio & video)"
  elif ask "Install ffmpeg for audio & video conversion? (recommended, a few minutes)" Y; then
    "$BREW" install ffmpeg && ok "ffmpeg installed"
  else
    warn "Skipping ffmpeg - a bundled copy will be used for audio/video instead."
  fi

  if [[ -d "/Applications/LibreOffice.app" || -d "$HOME/Applications/LibreOffice.app" ]]; then
    ok "LibreOffice already installed (Word / PowerPoint / Excel → PDF)"
  elif ask "Install LibreOffice for the best Word/PowerPoint/Excel → PDF results? (~1 GB, free)" Y; then
    "$BREW" install --cask libreoffice && ok "LibreOffice installed"
  else
    warn "Skipping LibreOffice - Word→PDF still works, but PowerPoint/Keynote/Pages files won't."
  fi
fi

# ------------------------------------------------------ Python environment --
bold "Setting up the converter's Python libraries (first time takes a few minutes)…"
mkdir -p "$SUPPORT"
if [[ -x "$VENV/bin/python" ]] && ! "$VENV/bin/python" -c 'import sys' >/dev/null 2>&1; then
  rm -rf "$VENV"   # broken venv (e.g. Python was upgraded) - rebuild it
fi
if [[ ! -x "$VENV/bin/python" ]]; then
  "$PY" -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install --quiet --upgrade pip
"$VENV/bin/python" -m pip install --upgrade --progress-bar on -r "$HERE/requirements.txt"
"$VENV/bin/python" -c "import PySide6.QtWidgets, PIL, pillow_heif, pymupdf, docx, mammoth, openpyxl" \
  || fail "Some libraries didn't install correctly - scroll up for the error."
ok "Libraries installed in $SUPPORT"

# ------------------------------------------------------------ Build the app --
APPS_DIR="${FC_APP_DIR:-/Applications}"
[[ -d "$APPS_DIR" ]] || mkdir -p "$APPS_DIR" 2>/dev/null || true
if [[ ! -w "$APPS_DIR" ]]; then
  APPS_DIR="$HOME/Applications"
fi
mkdir -p "$APPS_DIR"
APP="$APPS_DIR/$APP_NAME.app"
bold "Building ${APP}…"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/app"
cp "$HERE/app/converter_core.py" "$HERE/app/file_converter.py" "$HERE/app/icon.png" \
   "$APP/Contents/Resources/app/"
cp "$HERE/app/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"

cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>File Converter</string>
  <key>CFBundleDisplayName</key><string>File Converter</string>
  <key>CFBundleIdentifier</key><string>local.fileconverter.app</string>
  <key>CFBundleExecutable</key><string>FileConverter</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.utilities</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSDesktopFolderUsageDescription</key><string>File Converter saves converted files next to the originals.</string>
  <key>NSDocumentsFolderUsageDescription</key><string>File Converter saves converted files next to the originals.</string>
  <key>NSDownloadsFolderUsageDescription</key><string>File Converter saves converted files next to the originals.</string>
  <key>CFBundleDocumentTypes</key>
  <array>
    <dict>
      <key>CFBundleTypeName</key><string>Any file</string>
      <key>CFBundleTypeRole</key><string>Viewer</string>
      <key>LSHandlerRank</key><string>Alternate</string>
      <key>LSItemContentTypes</key>
      <array><string>public.data</string><string>public.content</string></array>
    </dict>
  </array>
</dict>
</plist>
PLIST

cat > "$APP/Contents/MacOS/FileConverter" <<'LAUNCHER'
#!/bin/bash
# Launcher for File Converter: runs the app with its private Python environment.
SUPPORT="$HOME/Library/Application Support/FileConverter"
PY="$SUPPORT/venv/bin/python3"
CONTENTS="$(cd "$(dirname "$0")/.." && pwd)"
LOG="$HOME/Library/Logs/FileConverter.log"
mkdir -p "$HOME/Library/Logs"
if [[ -f "$LOG" && $(stat -f%z "$LOG" 2>/dev/null || echo 0) -gt 2000000 ]]; then : > "$LOG"; fi
if [[ ! -x "$PY" ]]; then
  osascript -e 'display alert "File Converter isn'"'"'t set up yet" message "Open Terminal, go to the FileConverter folder you downloaded and run:  bash install.sh"' >/dev/null 2>&1
  exit 1
fi
echo "--- $(date) ---" >> "$LOG"
exec "$PY" "$CONTENTS/Resources/app/file_converter.py" "$@" >> "$LOG" 2>&1
LAUNCHER
chmod +x "$APP/Contents/MacOS/FileConverter"
if [[ "$SUPPORT" != "$HOME/Library/Application Support/FileConverter" ]]; then
  # custom location (FC_SUPPORT_DIR): point the launcher at it
  sed -i.bak "s|^SUPPORT=.*|SUPPORT=\"$SUPPORT\"|" "$APP/Contents/MacOS/FileConverter"
  rm -f "$APP/Contents/MacOS/FileConverter.bak"
fi

# Files made by this script aren't "downloaded", but clear the flag just in case,
# then tell macOS about the new app so it shows up in Launchpad/Spotlight right away.
if command -v xattr >/dev/null 2>&1; then xattr -cr "$APP" 2>/dev/null || true; fi
LSREG="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
[[ -x "$LSREG" ]] && "$LSREG" -f "$APP" >/dev/null 2>&1 || true
touch "$APP"
ok "App created: $APP"

# --------------------------------------------------------------- Self-test --
bold "Quick self-test…"
TMP="$(mktemp -d)"
"$VENV/bin/python" "$APP/Contents/Resources/app/converter_core.py" --tools
if [[ -f "$HERE/Sample Files/Sample Photo (iPhone).heic" ]]; then
  if "$VENV/bin/python" "$APP/Contents/Resources/app/converter_core.py" --to jpg -o "$TMP" \
       "$HERE/Sample Files/Sample Photo (iPhone).heic" >/dev/null && [[ -s "$TMP/Sample Photo (iPhone).jpg" ]]; then
    ok "HEIC → JPG test conversion worked"
  else
    warn "Test conversion failed - see the message above."
  fi
fi
rm -rf "$TMP"

bold "Done! 🎉"
echo "  Open \"$APP_NAME\" from your Applications folder, Launchpad or Spotlight (⌘-Space)."
echo "  Tip: drag it to your Dock to keep it handy."
echo "  Try it on the files in: $HERE/Sample Files"
if [[ -z "${FC_NO_OPEN:-}" ]] && command -v open >/dev/null 2>&1; then open "$APP" || true; fi
