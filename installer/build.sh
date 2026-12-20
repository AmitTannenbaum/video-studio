#!/usr/bin/env bash
# Build dist/VideoStudio-Setup.exe with NSIS (runs on Linux or Windows):
#   apt-get install nsis   then   bash installer/build.sh [version]
# The installer holds only the app's own files (~0.5 MB); Python, libraries and
# models are downloaded on the user's machine by install.bat during setup.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$(dirname "$HERE")"
VERSION="${1:-$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$APP/studio/__init__.py")}"
OUTDIR="${OUTDIR:-$(dirname "$APP")/dist}"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cd "$APP"
# tracked + new (not ignored) files, minus the installer itself
git ls-files -co --exclude-standard . | grep -v '^installer/' | while IFS= read -r f; do
  mkdir -p "$STAGE/$(dirname "$f")"; cp -p "$f" "$STAGE/$f"
done
mkdir -p "$OUTDIR"
makensis -V2 -INPUTCHARSET UTF8 -DSRC="$STAGE" -DVERSION="$VERSION" \
  -DOUT="$OUTDIR/VideoStudio-Setup.exe" "$HERE/VideoStudio.nsi"
ls -la "$OUTDIR/VideoStudio-Setup.exe"
