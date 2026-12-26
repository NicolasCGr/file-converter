#!/bin/bash
# Removes File Converter and everything it installed for itself.
# (Homebrew, Python, ffmpeg and LibreOffice are left alone - see the note at the end.)
set -uo pipefail

echo "Removing File Converter…"
for app in "/Applications/File Converter.app" "$HOME/Applications/File Converter.app"; do
  if [[ -d "$app" ]]; then rm -rf "$app" && echo "  removed $app"; fi
done
for p in "$HOME/Library/Application Support/FileConverter" \
         "$HOME/Library/Caches/FileConverter" \
         "$HOME/Library/Logs/FileConverter.log"; do
  if [[ -e "$p" ]]; then rm -rf "$p" && echo "  removed $p"; fi
done
defaults delete com.fileconverter.FileConverter >/dev/null 2>&1 || true
rm -f "$HOME/Library/Preferences/com.fileconverter.FileConverter.plist"

echo
echo "Done. Homebrew, Python 3.12, ffmpeg and LibreOffice were left installed because"
echo "other apps may use them. To remove those too:"
echo "  brew uninstall ffmpeg python@3.12"
echo "  brew uninstall --cask libreoffice"
