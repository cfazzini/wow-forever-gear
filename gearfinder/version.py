"""The app's version and what changed, from CHANGELOG.md, plus which build is running.

The version is the newest `## VERSION — DATE` heading in CHANGELOG.md. A build (the
Docker image, the AppImage) writes _build.json next to this file with the git commit
and when it was built; from a git checkout the commit comes from git itself.
"""
from __future__ import annotations

import json
import re
import subprocess
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
_HEAD = re.compile(r"^##\s+(\S+)\s+[—–-]+\s+(\S+)\s*$")


@lru_cache(maxsize=1)
def changes() -> list[dict]:
    """[{"version", "date", "items": [{"text", "admin"}]}], newest first."""
    out: list[dict] = []
    try:
        lines = (HERE / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for ln in lines:
        m = _HEAD.match(ln)
        if m:
            out.append({"version": m[1], "date": m[2], "items": []})
        elif out and ln.startswith("- "):
            text = ln[2:].strip()
            admin = text.startswith("Admins:")
            if admin:
                text = text[7:].strip()
                text = text[:1].upper() + text[1:]
            out[-1]["items"].append({"text": text, "admin": admin})
    return out


@lru_cache(maxsize=1)
def build() -> dict:
    """{"commit", "date"} of this build (either may be None)."""
    try:
        b = json.loads((HERE / "_build.json").read_text())
        if isinstance(b, dict) and b.get("commit"):
            sha, _, extra = str(b["commit"]).partition("-")
            return {"commit": sha[:7] + (f"-{extra}" if extra else ""), "date": b.get("date")}
    except (OSError, ValueError):
        pass
    try:
        out = subprocess.run(["git", "-C", str(HERE), "log", "-1", "--format=%h %cI"],
                             capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            commit, date = out.stdout.split()
            return {"commit": commit, "date": date}
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return {"commit": None, "date": None}


def info(admin: bool = True) -> dict:
    ch = changes()
    if not admin:
        ch = [{**c, "items": [i for i in c["items"] if not i["admin"]]} for c in ch]
        ch = [c for c in ch if c["items"]]
    return {"version": changes()[0]["version"] if changes() else "dev", **build(),
            "changes": ch}
