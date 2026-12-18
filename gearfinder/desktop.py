"""The gear finder as a desktop window: the same page, shown in an embedded
browser engine (Qt WebEngine via pywebview), talking to Python directly through
pywebview's JavaScript bridge. No web server and no network port: the page is
handed to the window as a string, and every request it makes is a function call.
"""
from __future__ import annotations

import fcntl
import json
import os
import threading
import webbrowser
from pathlib import Path

from .config import Config
from .web import App, _finite, _Quit, page_html, route

TITLE = "Gear Finder · WoW Forever"


class UiStore:
    """What the page keeps between runs (its own settings, plans, picks): a small
    JSON file in the data folder, in place of the browser's localStorage."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        try:
            self.data = {str(k): str(v) for k, v in json.loads(path.read_text()).items()}
        except (OSError, ValueError, AttributeError):
            self.data = {}

    def set(self, key: str, value: str) -> None:
        with self.lock:
            self.data[str(key)[:200]] = str(value)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data))
            tmp.replace(self.path)


class Bridge:
    """What the page can call, as window.pywebview.api.<name>(...). Only these three
    public methods are exposed; everything else stays in underscored attributes,
    which pywebview doesn't hand to JavaScript."""

    def __init__(self, app: App, store: UiStore):
        self._app, self._store, self._window = app, store, None

    def call(self, method: str, url: str, body: str = "") -> dict:
        try:
            data = json.loads(body) if body else None
        except ValueError:
            data = None
        try:
            status, payload = route(self._app, str(method).upper(), str(url), data)
        except _Quit:
            if self._window is not None:
                threading.Timer(0.2, self._window.destroy).start()
            return {"status": 200, "body": {"ok": True}}
        return {"status": status, "body": _finite(payload)}

    def store_set(self, key: str, value: str) -> bool:
        self._store.set(key, value)
        return True

    def open_url(self, url: str) -> bool:
        """Links open in your normal browser, never inside the app window."""
        url = str(url)
        if url.startswith(("https://", "http://")):
            webbrowser.open(url)
            return True
        return False


def _boot_script(store: UiStore) -> str:
    """Put in front of the page: says it's in the desktop window and hands it its
    saved state (so it can start without waiting for the bridge)."""
    saved = json.dumps(store.data).replace("</", "<\\/")
    return f"<script>window.GF_DESKTOP = true; window.GF_STORE = {saved};</script>"


def _single_instance(data_dir: Path):
    """Hold a lock for as long as the window is open; None if another one has it."""
    data_dir.mkdir(parents=True, exist_ok=True)
    f = open(data_dir / ".desktop.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def run(cfg: Config, debug: bool = False) -> None:
    import webview      # Qt + WebEngine: only needed for the window

    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    port = os.getenv("GEARFINDER_DEVTOOLS_PORT")       # for automated UI tests only
    if port and port.isdigit():
        webview.settings["REMOTE_DEBUGGING_PORT"] = int(port)

    data_dir = Path(cfg.data_dir)
    lock = _single_instance(data_dir)
    if lock is None:
        webview.create_window(TITLE, html=(
            "<body style='background:#111317;color:#e6e8eb;font:15px sans-serif;"
            "display:flex;align-items:center;justify-content:center;height:90vh'>"
            "<div>Gear Finder is already open in another window.</div></body>"),
            width=440, height=160, resizable=False)
        webview.start(gui="qt", private_mode=True)
        return

    store = UiStore(data_dir / "ui_state.json")
    bridge = Bridge(App(cfg), store)
    html = page_html().replace("<head>", "<head>" + _boot_script(store), 1)
    win = webview.create_window(TITLE, html=html, js_api=bridge, width=1440, height=960,
                                min_size=(960, 640), background_color="#111317",
                                text_select=True)
    bridge._window = win
    try:
        # private_mode: the engine keeps nothing on disk; the page's own state is in UiStore
        webview.start(gui="qt", private_mode=True, debug=debug)
    finally:
        lock.close()
