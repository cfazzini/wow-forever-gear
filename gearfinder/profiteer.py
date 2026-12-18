"""Auction prices from Forever Profiteer (https://foreverprofiteer.com/).

Forever Profiteer reads every WoW Forever auction house hourly from Blizzard's
API and serves per-item prices on its public web API. We ask only about the
items we need (upgrades that can be traded, and crafting materials), a few at a
time, and keep the answers for an hour, so we never copy its data in bulk.
"""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

BASE = "https://foreverprofiteer.com/v1/web/"
SITE = "https://foreverprofiteer.com/prices/"
UA = "gearfinder (personal WoW Forever upgrade finder)"
ITEM_TTL = 3600            # their data changes hourly
REALM_TTL = 900
FACTION = {"H": "Horde", "A": "Alliance"}


class ProfiteerError(Exception):
    pass


class Profiteer:
    def __init__(self, folder: str | Path, region: str = "us", workers: int = 4,
                 timeout: int = 15, session=None):
        self.folder = Path(folder)
        self.region = region.lower()
        self.workers = workers
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = UA
        self.lock = threading.Lock()
        self.errors = 0
        self._cache = None

    # -- disk cache
    @property
    def cache(self) -> dict:
        if self._cache is None:
            try:
                self._cache = json.loads((self.folder / "cache.json").read_text())
            except (OSError, ValueError):
                self._cache = {}
            self._cache.setdefault("items", {})
            now = time.time()
            self._cache["items"] = {k: v for k, v in self._cache["items"].items()
                                    if now - v.get("at", 0) < ITEM_TTL and "avg" in v}
        return self._cache

    def save(self) -> None:
        with self.lock:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                (self.folder / "cache.json").write_text(json.dumps(self.cache))
            except OSError:
                pass

    def _get(self, path: str, **params) -> dict:
        try:
            r = self.session.get(BASE + path, params=params, timeout=self.timeout)
        except requests.RequestException as e:
            raise ProfiteerError(f"Forever Profiteer unreachable: {e}") from None
        if r.status_code != 200:
            raise ProfiteerError(f"Forever Profiteer {path}: HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError:
            raise ProfiteerError(f"Forever Profiteer {path}: not JSON") from None

    # -- auction houses
    def houses(self) -> list[dict]:
        c = self.cache.get("realms")
        if not c or time.time() - c.get("at", 0) > REALM_TTL:
            d = self._get("realms")
            c = {"at": time.time(), "houses": d.get("houses") or []}
            self.cache["realms"] = c
            self.save()
        return c["houses"]

    def markets(self, faction: str, ruleset: str = "") -> dict[str, dict]:
        """{label: house} for the houses a character can buy from: its faction's
        and Blackwater (neutral), on its realm type (PvP, Normal, RP, RP PvP)."""
        hs = [h for h in self.houses() if h.get("region") == self.region]
        if ruleset:
            want = f"{ruleset.lower()} realms"
            hs = [h for h in hs if (h.get("realm") or "").lower() == want]
        out = {}
        for h in hs:
            if h.get("faction") == FACTION.get(faction):
                out.setdefault(FACTION[faction].lower(), h)
            elif h.get("faction") == "Neutral":
                out.setdefault("blackwater", h)
        return out

    # -- prices
    def item(self, market: dict, item_id: int) -> dict | None:
        key = f"{market['id']}:{item_id}"
        hit = self.cache["items"].get(key)
        if hit is not None:
            return hit
        try:
            d = self._get("item", market=market["id"], item=item_id)
        except ProfiteerError:
            with self.lock:
                self.errors += 1
            return None
        p = d.get("price") or {}
        row = {"at": time.time(), "ts": d.get("snapshot_at") or market.get("snapshot_at"),
               "min": p.get("min_buyout") or 0, "qty": p.get("quantity") or 0,
               "value": p.get("market_value") or p.get("market_avg_14d") or 0,
               "avg": p.get("market_avg_14d") or 0,          # average price, 14 days
               "normal": p.get("normal_7d") or 0,            # usual price, 7 days
               "sold_day": p.get("sold_per_day_7d") or 0}
        with self.lock:
            self.cache["items"][key] = row
        return row

    def prices(self, markets: dict[str, dict], item_ids, progress=None) -> dict[int, dict]:
        """{item: {label: row}} for these items on these houses."""
        jobs = [(label, m, int(i)) for i in dict.fromkeys(item_ids) for label, m in markets.items()]
        out: dict[int, dict] = {}
        if not jobs:
            return out
        todo = sum(1 for _, m, i in jobs if f"{m['id']}:{i}" not in self.cache["items"])
        done = 0
        with ThreadPoolExecutor(self.workers) as ex:
            for (label, _, iid), row in zip(jobs, ex.map(lambda j: self.item(j[1], j[2]), jobs)):
                if row is not None:
                    out.setdefault(iid, {})[label] = row
                done += 1
                if progress and todo:
                    progress(min(done, todo), todo)
        if todo:
            self.save()
        return out
