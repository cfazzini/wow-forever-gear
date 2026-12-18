"""Hosted mode: the web server shared with a few friends (GEARFINDER_HOSTED=1).

Each friend gets an invite link (python -m gearfinder invite add NAME). Opening it
sets a cookie that signs them in; everything else asks for it. Only a hash of each
invite is stored, in <data>/users.json. Friends keep their own hidden items and
picks (under <data>/users/<id>/); characters, sims and item data are shared.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

COOKIE = "gf_session"
INVITE_PATH = "/i/"


def enabled() -> bool:
    return os.getenv("GEARFINDER_HOSTED") == "1"


def public_url() -> str:
    """The address friends open, e.g. https://gear.example.com (no trailing /)."""
    return (os.getenv("GEARFINDER_PUBLIC_URL") or "").strip().rstrip("/")


def public_host() -> str | None:
    u = public_url()
    return urlparse(u).netloc or None if u else None


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Users:
    def __init__(self, data_dir: str | Path, filename: str = "users.json"):
        self.path = Path(data_dir) / filename
        self._lock = threading.Lock()
        self._seen: dict[str, int] = {}     # last request per friend, since this start

    def _read(self) -> dict:
        try:
            raw = json.loads(self.path.read_text())
            return raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, users: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(users, indent=1))
        tmp.chmod(0o600)
        tmp.replace(self.path)

    def add(self, name: str, admin: bool = False) -> str:
        """A new invite for `name` (a new link replaces their old one). Returns the
        invite token: it is shown once and only its hash is kept."""
        name = " ".join(name.split())[:40]
        if not name:
            raise ValueError("Give the friend a name.")
        token = secrets.token_urlsafe(24)
        with self._lock:
            users = self._read()
            uid = next((k for k, u in users.items() if u["name"].lower() == name.lower()),
                       None) or secrets.token_hex(6)
            users[uid] = {"name": name, "admin": bool(admin), "sha": _sha(token),
                          "created": int(time.time())}
            self._write(users)
        return token

    def renew(self, uid: str) -> str:
        """A new invite link for this friend; the old one stops working."""
        token = secrets.token_urlsafe(24)
        with self._lock:
            users = self._read()
            if uid not in users:
                raise ValueError("No such friend.")
            users[uid]["sha"] = _sha(token)
            self._write(users)
        return token

    def set_admin(self, uid: str, admin: bool) -> None:
        with self._lock:
            users = self._read()
            if uid not in users:
                raise ValueError("No such friend.")
            users[uid]["admin"] = bool(admin)
            self._write(users)

    def remove_id(self, uid: str) -> bool:
        with self._lock:
            users = self._read()
            if users.pop(uid, None) is None:
                return False
            self._write(users)
        self._seen.pop(uid, None)
        return True

    def remove(self, name: str) -> bool:
        with self._lock:
            users = self._read()
            gone = [k for k, u in users.items() if u["name"].lower() == name.strip().lower()]
            for k in gone:
                del users[k]
            if gone:
                self._write(users)
        return bool(gone)

    def all(self) -> list[dict]:
        return [{"id": k, **{x: u[x] for x in ("name", "admin", "created")},
                 "last_seen": max(self._seen.get(k, 0), u.get("last_seen", 0)) or None}
                for k, u in sorted(self._read().items(), key=lambda kv: kv[1]["name"].lower())]

    def _touch(self, uid: str, stored: int) -> None:
        """Remember when a friend was last here: in memory every time, in the file at
        most every 10 minutes (so a busy page isn't a write per request)."""
        now = int(time.time())
        self._seen[uid] = now
        if now - stored < 600:
            return
        with self._lock:
            users = self._read()
            if uid in users:
                users[uid]["last_seen"] = now
                self._write(users)

    def check(self, token: str | None) -> dict | None:
        """The friend this cookie or invite belongs to: {"id", "name", "admin"}."""
        if not token or len(token) > 200:
            return None
        want = _sha(token)
        for k, u in self._read().items():
            if secrets.compare_digest(u.get("sha", ""), want):
                self._touch(k, u.get("last_seen", 0))
                return {"id": k, "name": u["name"], "admin": bool(u.get("admin"))}
        return None


def link(token: str) -> str:
    base = public_url() or "http://localhost:8765"
    return f"{base}{INVITE_PATH}{token}"


SIGN_IN_PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Gear Finder</title>
<style>body{font:16px system-ui,sans-serif;background:#14161a;color:#e6e6e6;display:grid;
place-items:center;min-height:100vh;margin:0}main{max-width:420px;padding:24px;text-align:center}
h1{font-size:22px;color:#e0b44c}p{color:#9aa0a8}</style></head><body><main>
<h1>Gear Finder · WoW Forever</h1><p>%s</p></main></body></html>"""
