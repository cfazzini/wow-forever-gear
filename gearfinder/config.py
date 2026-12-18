"""Settings: config.toml in this folder (see config.example.toml).

Blizzard API keys come from [blizzard] or from BLIZZARD_CLIENT_ID /
BLIZZARD_CLIENT_SECRET. Auction prices come from Forever Profiteer ([prices]).

Run as an app (the AppImage sets GEARFINDER_APP=1) the program folder is read-only,
so the config is ~/.config/gearfinder/config.toml and data goes in
~/.local/share/gearfinder (or wherever XDG_CONFIG_HOME / XDG_DATA_HOME point).
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def app_mode() -> bool:
    return os.getenv("GEARFINDER_APP") == "1"


def _xdg(var: str, fallback: str) -> Path:
    v = os.getenv(var)
    return Path(v) if v and Path(v).is_absolute() else Path.home() / fallback


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / "gearfinder" if app_mode() else ROOT


def default_data_dir() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share") / "gearfinder" if app_mode() else ROOT / "data"


def default_config_path() -> Path:
    return config_dir() / "config.toml"


def ensure_config() -> Path:
    """App mode, first run: start the config from the example (no keys in it)."""
    path = default_config_path()
    if app_mode() and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        example = ROOT / "config.example.toml"
        path.write_text(example.read_text() if example.exists() else "")
        path.chmod(0o600)
    return path


@dataclass
class Config:
    region: str = "us"
    client_id: str = ""
    client_secret: str = ""
    data_dir: str = ""
    path: str = ""                          # the config file this came from
    saved_variables: str = ""               # GearFinderSync.lua, "" = look for it
    wow_path: str = ""                      # the game folder, to find the above
    keys_from: str = ""                     # where the Blizzard keys came from
    profiteer: bool = True                  # AH prices from foreverprofiteer.com
    extra: dict = field(default_factory=dict)   # [gear] settings


def _read(path: Path) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


def load(path: str | Path | None = None) -> Config:
    path = Path(path) if path else ensure_config()
    cfg = Config(path=str(path))
    raw = _read(path) if path.exists() else {}
    base = path.parent if path.exists() else ROOT
    b = raw.get("blizzard", {})
    cfg.region = b.get("region", cfg.region)
    cfg.client_id = b.get("client_id", "")
    cfg.client_secret = b.get("client_secret", "")
    if cfg.client_id:
        cfg.keys_from = str(path)
    a = raw.get("addon", {})
    cfg.saved_variables = a.get("saved_variables", "")
    cfg.wow_path = a.get("wow_path", "")
    data = raw.get("paths", {}).get("data")
    cfg.data_dir = str((base / data).resolve() if data else default_data_dir())
    cfg.profiteer = bool(raw.get("prices", {}).get("forever_profiteer", True))
    cfg.extra = dict(raw.get("gear", {}))
    if os.getenv("BLIZZARD_CLIENT_ID"):
        cfg.client_id = os.environ["BLIZZARD_CLIENT_ID"]
        cfg.client_secret = os.getenv("BLIZZARD_CLIENT_SECRET", cfg.client_secret)
        cfg.keys_from = "environment"
    if os.getenv("BLIZZARD_REGION"):
        cfg.region = os.environ["BLIZZARD_REGION"].strip().lower()
    return cfg


def save_keys(cfg: Config, client_id: str, client_secret: str, region: str) -> None:
    """Write the Blizzard keys into the config file, keeping everything else in it."""
    import re
    path = Path(cfg.path or default_config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text() if path.exists() else ""
    q = lambda v: '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    want = {"region": q(region), "client_id": q(client_id), "client_secret": q(client_secret)}
    m = re.search(r"(?ms)^\[blizzard\][^\n]*\n(.*?)(?=^\[|\Z)", text)
    if m:
        body = m.group(1)
        for k, v in want.items():
            line = f"{k} = {v}"
            if re.search(rf"(?m)^\s*{k}\s*=", body):
                body = re.sub(rf"(?m)^\s*{k}\s*=.*$", lambda _m, line=line: line, body, count=1)
            else:
                body = line + "\n" + body
        text = text[:m.start(1)] + body + text[m.end(1):]
    else:
        text = "[blizzard]\n" + "".join(f"{k} = {v}\n" for k, v in want.items()) + "\n" + text
    tomllib.loads(text)                     # never write a file we can't read back
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.chmod(0o600)
    tmp.replace(path)
    cfg.client_id, cfg.client_secret, cfg.region = client_id, client_secret, region
    cfg.keys_from = str(path)
