"""Shrink the PyQt6 install in the AppDir to what the desktop window uses.

Keeps the Python modules pywebview's Qt backend imports (and their own imports),
the window-system plugins (X11, Wayland), Qt WebEngine's helper process and data,
then follows the shared-library links (ldd) out from those and deletes every Qt
library nothing links to. Usage: python trim_qt.py <site-packages>
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

KEEP_MODULES = {"QtCore", "QtGui", "QtWidgets", "QtNetwork", "QtWebChannel",
                "QtWebEngineCore", "QtWebEngineWidgets", "QtPrintSupport", "QtPositioning",
                "QtQml", "QtQuick", "QtQuickWidgets", "QtOpenGL", "QtOpenGLWidgets",
                "QtDBus", "QtSvg"}
KEEP_PLUGINS = {"platforms", "platformthemes", "platforminputcontexts", "imageformats",
                "iconengines", "xcbglintegrations", "egldeviceintegrations", "generic", "tls",
                "networkinformation", "wayland-decoration-client",
                "wayland-graphics-integration-client", "wayland-shell-integration"}


def deps(path: Path, libdir: Path) -> set[Path]:
    """Qt libraries (in libdir) this file links to."""
    env = {**os.environ, "LD_LIBRARY_PATH": str(libdir)}
    out = subprocess.run(["ldd", str(path)], capture_output=True, text=True, env=env).stdout
    found = set()
    for line in out.splitlines():
        if "=>" in line:
            target = line.split("=>", 1)[1].strip().split(" (")[0].strip()
            if target and Path(target).resolve().parent == libdir.resolve():
                found.add(Path(target).resolve())
    return found


def main(site: Path) -> None:
    pyqt = site / "PyQt6"
    qt = pyqt / "Qt6"
    libdir = qt / "lib"
    before = sum(f.stat().st_size for f in pyqt.rglob("*") if f.is_file())

    for so in pyqt.glob("Qt*.abi3.so"):
        if so.name.split(".")[0] not in KEEP_MODULES:
            so.unlink()
            pyi = pyqt / (so.name.split(".")[0] + ".pyi")
            pyi.unlink(missing_ok=True)
    for d in (qt / "plugins").iterdir():
        if d.name not in KEEP_PLUGINS:
            shutil.rmtree(d)
    for d in ("qml", "qsci"):
        shutil.rmtree(qt / d, ignore_errors=True)
    tr = qt / "translations"
    for f in tr.glob("*.qm"):
        f.unlink()
    for f in (tr / "qtwebengine_locales").glob("*.pak"):
        if f.name != "en-US.pak":
            f.unlink()

    roots = list(pyqt.glob("Qt*.abi3.so")) + list((qt / "plugins").rglob("*.so"))
    roots += [p for p in (qt / "libexec").iterdir() if p.is_file()]
    needed: set[Path] = set()
    todo = list(roots)
    while todo:
        p = todo.pop()
        for d in deps(p, libdir):
            if d not in needed:
                needed.add(d)
                todo.append(d)
    removed = 0
    for f in libdir.iterdir():
        if f.is_file() and f.resolve() not in needed:
            f.unlink()
            removed += 1
    after = sum(f.stat().st_size for f in pyqt.rglob("*") if f.is_file())
    print(f"Qt trimmed: {before / 2**20:.0f} MB -> {after / 2**20:.0f} MB "
          f"({removed} unused libraries removed, {len(needed)} kept)")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
