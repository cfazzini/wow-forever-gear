#!/usr/bin/env bash
# Build dist/GearFinder-x86_64.AppImage: the gear finder as a desktop window (Qt
# WebEngine via pywebview; no web server), with a standalone Python
# (python-build-standalone) and its dependencies. Never bundled: config.toml (your
# Blizzard keys) and data/ (characters, prices, WoWSims); the AppImage keeps those in
# ~/.config/gearfinder and ~/.local/share/gearfinder.
#
#   packaging/build-appimage.sh            build (downloads are cached in build/cache)
#   packaging/build-appimage.sh --clean    forget the cached downloads first
set -euo pipefail

PY_RELEASE=20261215              # https://github.com/astral-sh/python-build-standalone/releases
PY_VERSION=3.14.11
ARCH=x86_64

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="$ROOT/build"
CACHE="$BUILD/cache"
APPDIR="$BUILD/GearFinder.AppDir"
OUT="$ROOT/dist/GearFinder-$ARCH.AppImage"
PY_FILE="cpython-$PY_VERSION+$PY_RELEASE-$ARCH-unknown-linux-gnu-install_only_stripped.tar.gz"
PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/$PY_RELEASE/${PY_FILE//+/%2B}"
SUMS_URL="https://github.com/astral-sh/python-build-standalone/releases/download/$PY_RELEASE/SHA256SUMS"
TOOL_URL="https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-$ARCH.AppImage"

[ "${1:-}" = "--clean" ] && rm -rf "$CACHE"
mkdir -p "$CACHE" "$ROOT/dist"

fetch() {  # url file
  [ -s "$2" ] || { echo "Downloading $(basename "$2") ..."; curl -fL --retry 3 -o "$2.part" "$1" && mv "$2.part" "$2"; }
}

# -- 1. Python, checked against the release's published checksums
fetch "$PY_URL" "$CACHE/$PY_FILE"
fetch "$SUMS_URL" "$CACHE/SHA256SUMS-$PY_RELEASE"
want="$(grep " $PY_FILE\$" "$CACHE/SHA256SUMS-$PY_RELEASE" | cut -d' ' -f1)"
got="$(sha256sum "$CACHE/$PY_FILE" | cut -d' ' -f1)"
if [ -z "$want" ] || [ "$want" != "$got" ]; then
  echo "Checksum mismatch for $PY_FILE (want ${want:-nothing listed}, got $got)" >&2
  rm -f "$CACHE/$PY_FILE"; exit 1
fi

# -- 2. appimagetool
fetch "$TOOL_URL" "$CACHE/appimagetool"
chmod +x "$CACHE/appimagetool"

# -- 3. the AppDir
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/app"
tar -xzf "$CACHE/$PY_FILE" -C "$APPDIR/usr"            # -> usr/python
PY="$APPDIR/usr/python/bin/python3"
"$PY" -m pip install --quiet --no-cache-dir --no-compile --disable-pip-version-check \
  -r "$ROOT/requirements.txt" -r "$ROOT/requirements-desktop.txt"
PYLIB="$(echo "$APPDIR"/usr/python/lib/python3.*)"
# Qt: only what the window uses (follows the library links; see trim_qt.py)
"$PY" "$ROOT/packaging/trim_qt.py" "$PYLIB/site-packages"
# not needed to run: pip itself, the test suite, Tk / IDLE, headers, docs
rm -rf "$PYLIB"/site-packages/pip "$PYLIB"/site-packages/pip-* "$PYLIB"/ensurepip \
       "$PYLIB"/test "$PYLIB"/idlelib "$PYLIB"/tkinter "$PYLIB"/turtledemo \
       "$APPDIR"/usr/python/include "$APPDIR"/usr/python/share
rm -f "$APPDIR"/usr/python/lib/libtcl* "$APPDIR"/usr/python/lib/libtk* "$PYLIB"/lib-dynload/_tkinter*
rm -rf "$APPDIR"/usr/python/lib/tcl* "$APPDIR"/usr/python/lib/tk* "$APPDIR"/usr/python/lib/itcl* "$APPDIR"/usr/python/lib/thread*

# the app: code, page, sim templates and the in-game addon; nothing from data/ or config.toml
cp -r "$ROOT/gearfinder" "$ROOT/addon" "$ROOT/config.example.toml" "$ROOT/README.md" "$APPDIR/usr/app/"
# which build this is (the AppImage has no git to ask)
if commit=$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null); then
  dirty=$(git -C "$ROOT" status --porcelain -- gearfinder | head -1)
  printf '{"commit": "%s%s", "date": "%s"}' "$commit" "${dirty:+-dirty}" \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$APPDIR/usr/app/gearfinder/_build.json"
fi
find "$APPDIR/usr/app" -name __pycache__ -prune -exec rm -rf {} +
# compiled once here, since the AppImage can't write .pyc files when it runs
"$PY" -m compileall -q -j 0 "$APPDIR/usr/app" "$PYLIB" >/dev/null || true

install -m 755 "$ROOT/packaging/appimage/AppRun" "$APPDIR/AppRun"
cp "$ROOT/packaging/appimage/gearfinder.desktop" "$APPDIR/"
cp "$ROOT/packaging/appimage/gearfinder.svg" "$APPDIR/gearfinder.svg"
ln -sf gearfinder.svg "$APPDIR/.DirIcon"

# a last look: no secrets or personal data in the bundle
if find "$APPDIR" \( -name config.toml -o -name 'hidden_items.json' -o -name '*.sqlite' -o -path '*/data/characters*' \) | grep -q .; then
  echo "Refusing to build: personal data found in the AppDir" >&2; exit 1
fi

# -- 4. pack (extract-and-run: works without FUSE on the build machine)
rm -f "$OUT"
ARCH=$ARCH "$CACHE/appimagetool" --appimage-extract-and-run --no-appstream "$APPDIR" "$OUT"
echo "Built $OUT ($(du -h "$OUT" | cut -f1))"
