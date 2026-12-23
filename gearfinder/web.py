"""Local web page for the gear finder:  python -m gearfinder web

Standard library only. Serves one page (gearfinder/static/upgrades.html) and a
small JSON API on 127.0.0.1. Nothing is exposed beyond your own machine
unless you pass --host.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import re
import math
from dataclasses import replace
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

log = logging.getLogger("gearfinder")

from . import gear as G
from . import version as V
from . import inventory as I
from . import upgrades as U
from . import bis as BIS
from . import profiteer as P
from . import wowsims as W
from . import enchants as E
from . import hosted as H
from .config import Config, app_mode, save_keys
from .foreverdb import FORMAT as FDB_FORMAT, RAID_NAMES, ForeverDB, update as update_fdb

STATIC = Path(__file__).parent / "static"
# hosted mode: who the request in this thread is from ({"id", "name", "admin"})
_ctx = threading.local()


def current_user() -> dict | None:
    return getattr(_ctx, "user", None)


def _who() -> str:
    u = current_user()
    return f"[{u['name']}]" if u else "[-]"


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        data = Path(cfg.data_dir)
        self.data = data
        self.users = H.Users(data) if H.enabled() else None
        # hosted: sim workers (a faster computer that runs the sims), by key
        self.workers = H.Users(data, "workers.json") if H.enabled() else None
        self.hub = None
        if self.users is not None:
            from .simhub import SimHub
            self.hub = SimHub()
            W.RUNNER = self.hub
        self.fdb_path = data / "foreverdb" / "slim.json.gz"
        self.cache = U.ItemCache(data / "gear_items.sqlite")
        self.chars = data / "characters"
        self.sim_path = data / "wowsims"
        self.inv = I.InventoryStore(data / "inventory", cfg.saved_variables, cfg.wow_path)
        self._fdb: ForeverDB | None = None
        self._sim: W.SimData | None = None
        self._api = None
        self._sim_base: dict[str, dict] = {}       # _key(slug, spec, metric) -> gear the sim chose
        self.wowhead = BIS.Wowhead(data / "bis")
        U.SIM_STATS = lambda iid: (W.base_stats(self.simdata, iid) if self.simdata else None)
        U.SIM_NAME = lambda iid: ((self.simdata.items.get(str(iid)) or {}).get("n")
                                  if self.simdata else None)
        self.icon_path = data / "item_icons.json"
        self.verdicts_path = data / "sim_verdicts.json"   # what WoWSims said about each upgrade
        self.weights_path = data / "sim_weights.json"     # stat weights measured in WoWSims
        self._verdict_lock = threading.Lock()
        self._owned: dict[str, list] = {}                # slug -> bag & bank gear, last read
        self._hidden_lock = threading.Lock()
        self._pins_lock = threading.Lock()
        self.profiteer = (P.Profiteer(data / "profiteer", cfg.region)
                          if cfg.profiteer else None)
        self._icons: dict[str, str] | None = None
        self.lock = threading.Lock()
        self._last_step = ""
        self.progress = {"busy": False, "message": "", "done": 0, "total": 0}
        self._sim_update_lock = threading.Lock()
        self.sim_refreshing = False
        if W.stale_version(self.sim_path):
            threading.Thread(target=self._refresh_stale_wowsims, daemon=True,
                             name="wowsims-refresh").start()
        self.fdb_refreshing = False
        if self._fdb_stale():
            self.fdb_refreshing = True
            threading.Thread(target=self._refresh_stale_fdb, daemon=True,
                             name="foreverdb-refresh").start()

    def _fdb_stale(self) -> bool:
        """ForeverDB saved by an older version of this app, which kept less of it."""
        if not self.fdb_path.exists():
            return False
        try:
            return self.fdb.format != FDB_FORMAT
        except Exception:  # noqa: BLE001 - unreadable: Download ForeverDB still works
            return False

    def _refresh_stale_fdb(self) -> None:
        """An update changed what's kept from ForeverDB: download it again, so nobody
        has to press Download ForeverDB after updating. The old data is used meanwhile."""
        try:
            log.info("ForeverDB was saved by an older version of this app: downloading it again ...")
            update_fdb(self.fdb_path, log=lambda m: log.info("  %s", m))
            self._fdb = None
            log.info("ForeverDB %s is ready.", self.fdb.build)
        except Exception as e:  # noqa: BLE001
            log.warning("Couldn't download ForeverDB again (%s); use Download ForeverDB on the page.", e)
        finally:
            self.fdb_refreshing = False

    def _refresh_stale_wowsims(self) -> None:
        """An update changed how WoWSims data is saved: download the same version
        again, so nobody has to press Download WoWSims after updating."""
        version = W.stale_version(self.sim_path)
        if not version:
            return
        with self._sim_update_lock:
            self.sim_refreshing = True
            try:
                log.info("WoWSims %s was saved by an older version of this app: downloading it again ...", version)
                W.update(self.sim_path, log=lambda m: log.info("  %s", m),
                         tag=None if version == "latest" else version)
                self._sim = None
                log.info("WoWSims %s is ready again.", version)
            except Exception as e:  # noqa: BLE001 - the Download WoWSims button still works
                log.warning("Couldn't download WoWSims again (%s); use Download WoWSims on the page.", e)
            finally:
                self.sim_refreshing = False

    # -- shared resources
    @property
    def has_keys(self) -> bool:
        return bool(self.cfg.client_id and self.cfg.client_secret)

    @property
    def api(self):
        if self._api is None:
            from .blizzard import Blizzard
            self._api = Blizzard(self.cfg.client_id, self.cfg.client_secret, self.cfg.region)
        return self._api

    @property
    def fdb(self) -> ForeverDB:
        if self._fdb is None:
            self._fdb = ForeverDB.load(self.fdb_path)
        return self._fdb

    @property
    def simdata(self) -> W.SimData | None:
        if self._sim is None and W.SimData.available(self.sim_path):
            self._sim = W.SimData(self.sim_path)
        return self._sim

    def _step(self, message, done=0, total=0):
        self.progress.update(message=message, done=done, total=total)
        # one line per kind of step ("3 of 40" and "4 of 40" are the same step)
        shape = re.sub(r"[\d,.]+", "#", message)
        if shape != self._last_step:
            self._last_step = shape
            log.info("  %s%s", message, f" ({total} to do)" if total else "")
        else:
            log.debug("  %s %s/%s", message, done, total)

    # -- API
    # hidden items and picks are each friend's own when hosted
    def _own(self, name: str) -> Path:
        u = current_user()
        return self.data / "users" / u["id"] / name if u else self.data / name

    @property
    def hidden_path(self) -> Path:
        return self._own("hidden_items.json")       # items you've marked as not in the game

    @property
    def pins_path(self) -> Path:
        return self._own("pinned_items.json")        # items you chose to look at, per character

    @property
    def raids_off_path(self) -> Path:
        return self._own("raids_off.json")           # raids you've turned off (not in the game yet)

    @property
    def spec_sets_path(self) -> Path:
        return self._own("spec_sets.json")           # equipment set to use for each character & spec

    @property
    def talents_path(self) -> Path:
        return self._own("talents.json")             # talent builds you saved, per character & spec

    def status(self) -> dict:
        chars = []
        if self.chars.exists():
            for p in sorted(self.chars.glob("*.json"), key=lambda p: -p.stat().st_mtime):
                try:
                    c = U.parse_character(json.loads(p.read_text()))
                    chars.append({"slug": c.slug, "name": c.name, "level": c.level,
                                  "class": c.cls, "fetched": c.fetched})
                except Exception:  # noqa: BLE001 - a broken file just isn't listed
                    continue
        fdb = None
        if self.fdb_path.exists():
            fdb = {"build": self.fdb.build, "age_days": self.fdb.age_days()}
        sd = self.simdata
        return {"foreverdb": fdb, "characters": chars, "hidden": self._hidden_list(),
                "raids": sorted(RAID_NAMES), "raids_off": self.raids_off(),
                "wowsims": ({"version": sd.version, "specs": sd.specs} if sd else None),
                "wowsims_updating": self.sim_refreshing,
                "foreverdb_updating": self.fdb_refreshing,
                "keys": self.has_keys, "keys_from": self.cfg.keys_from,
                "config_path": self.cfg.path, "data_dir": self.cfg.data_dir, "app": app_mode(),
                "prices": ({"source": "Forever Profiteer", "site": P.SITE}
                           if self.cfg.profiteer else None),
                "addon_files": [str(p) for p in self.inv.sv_files()],
                "roles": G.ROLE_LABELS, "metrics": {k: v[2] for k, v in W.METRICS.items()},
                "settings": vars(U.Settings.from_config(self.cfg)),
                "progress": self.progress, **self._hosted_status(),
                "app": V.info(admin=self._is_admin())}

    def _is_admin(self) -> bool:
        u = current_user()
        return self.users is None or bool(u and u["admin"])

    def _hosted_status(self) -> dict:
        u = current_user()
        if self.users is None:
            return {"hosted": None}
        out = {"hosted": {"user": u["name"] if u else None, "admin": bool(u and u["admin"])}}
        if not (u and u["admin"]):
            # where things live on the server is the admin's business
            out.update(config_path=None, data_dir=None, addon_files=[], keys_from=None)
        return out

    # -- hosted mode: the admin panel ------------------------------------------------
    def _admin_me(self) -> dict:
        u = current_user()
        if self.users is None or not (u and u["admin"]):
            raise ValueError("Only the site's admin can do that.")
        return u

    def admin_info(self) -> dict:
        me = self._admin_me()
        st = self.status()
        sd = self.simdata
        return {"me": me["id"], "users": self.users.all(), "public_url": H.public_url() or None,
                "workers": self._workers(), "sim_version": sd.version if sd else None,
                "local_sims": W.parallel_sims(),
                "characters": st["characters"], "foreverdb": st["foreverdb"],
                "wowsims": st["wowsims"], "keys": st["keys"], "prices": st["prices"]}

    def admin_invite(self, name: str, admin: bool) -> dict:
        self._admin_me()
        token = self.users.add(name, admin=admin)
        return {"link": H.link(token), "users": self.users.all()}

    def _other(self, uid: str) -> str:
        me = self._admin_me()
        if uid == me["id"]:
            raise ValueError("That's you: ask another admin, or use the command line.")
        return uid

    def admin_renew(self, uid: str) -> dict:
        self._admin_me()
        token = self.users.renew(uid)
        return {"link": H.link(token), "users": self.users.all()}

    def admin_set_admin(self, uid: str, admin: bool) -> dict:
        self.users.set_admin(self._other(uid), admin)
        return {"users": self.users.all()}

    def admin_remove(self, uid: str) -> dict:
        uid = self._other(uid)
        if not self.users.remove_id(uid):
            raise ValueError("No such friend.")
        own = self.data / "users" / uid
        if re.fullmatch(r"[0-9a-f]{1,32}", uid) and own.is_dir():
            shutil.rmtree(own, ignore_errors=True)     # their hidden items and picks
        return {"users": self.users.all()}

    def _workers(self) -> list[dict]:
        if self.workers is None or self.hub is None:
            return []
        sd = self.simdata
        live = {w["id"]: w for w in self.hub.status(sd.version if sd else None)}
        return [{**k, **{x: live.get(k["id"], {}).get(x) for x in
                         ("connected", "version", "matches", "slots", "host", "sims")}}
                for k in self.workers.all()]

    def admin_worker_key(self, name: str) -> dict:
        self._admin_me()
        key = self.workers.add(name or "Sim worker")
        base = H.public_url() or "http://localhost:8765"
        return {"key": key, "server": base, "workers": self._workers()}

    def admin_worker_remove(self, wid: str) -> dict:
        self._admin_me()
        if not self.workers.remove_id(wid):
            raise ValueError("No such worker.")
        self.hub.workers.pop(wid, None)
        return {"workers": self._workers()}

    def admin_forget_character(self, slug: str) -> dict:
        self._admin_me()
        slug = U.slugify(slug)
        f = self.chars / f"{slug}.json"
        if not slug or f.parent != self.chars or not f.exists():
            raise ValueError("No such character.")
        f.unlink()
        return {"characters": self.status()["characters"]}

    def import_character(self, name: str) -> dict:
        slug = U.slugify(name)
        if "-" not in slug:
            raise ValueError("WoW Forever characters need first name and surname, "
                             "e.g. 'Fuzz Dio'.")
        if not self.has_keys:
            raise ValueError("No Blizzard API keys: set them in config.toml [blizzard] "
                             "(free at https://develop.battle.net).")
        self._step(f"Importing {name} from Blizzard ...")
        try:
            raw = U.fetch_character(self.api, slug)
        except Exception as e:  # noqa: BLE001
            if getattr(e, "status", None) == 404:
                raise ValueError(
                    f"Blizzard doesn't know '{slug}'. Check the spelling (first name and "
                    "surname). Characters show up after level 10 and after logging out.")
            raise
        U.save_character(raw, self.chars)
        return U.parse_character(raw).summary()

    def _character(self, slug: str, refresh: bool):
        raw = U.load_character(slug, self.chars)
        if raw is None or refresh:
            self.import_character(slug)
            raw = U.load_character(slug, self.chars)
        return raw, U.parse_character(raw)

    def set_keys(self, client_id: str, client_secret: str, region: str) -> dict:
        """Save Blizzard API keys from the setup form into the config file."""
        client_id, client_secret = client_id.strip(), client_secret.strip()
        region = (region or "us").strip().lower()
        if not client_id or not client_secret:
            raise ValueError("Enter both the client ID and the client secret.")
        if len(client_id) > 200 or len(client_secret) > 200 or region not in ("us", "eu", "kr", "tw"):
            raise ValueError("Those don't look like Blizzard API keys.")
        save_keys(self.cfg, client_id, client_secret, region)
        self._api = None                         # log in again with the new keys
        return {"keys": True}

    # -- sim verdicts: what WoWSims said about upgrades, kept between runs ----------
    # Per character, spec and metric, and only while the gear they were simmed against
    # stays the same (equip something new, or change the sim settings, and they go).
    def _key(self, slug: str, spec: str, metric: str) -> str:
        """What sim results are kept under: the character, spec and metric, and the
        talents when you've saved your own build for that spec."""
        t = self.saved_talents(slug).get(spec)
        return f"{slug}|{spec}|{metric}" + (f"|t={t}" if t else "")

    @staticmethod
    def _gear_sig(items: dict) -> str:
        return ",".join(f"{sl}:{it.id}:{it.enchant or 0}" for sl, it in sorted(items.items())
                        if it is not None)

    def _verdicts(self) -> dict:
        try:
            return json.loads(self.verdicts_path.read_text())
        except (OSError, ValueError):
            return {}

    def _write_verdicts(self, allv: dict) -> None:
        tmp = self.verdicts_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(allv))
        tmp.replace(self.verdicts_path)

    def _save_verdicts(self, slug: str, spec: str, metric: str, base: dict, results: dict,
                       best: bool = False) -> None:
        """Keep sim results ({item id: result}). best: base is the set the full sim
        chose from your bags and bank, remembered so later runs measure against it."""
        key, sig = self._key(slug, spec, metric), self._gear_sig(base)
        with self._verdict_lock:
            allv = self._verdicts()
            entry = allv.get(key) or {}
            if entry.get("sig") != sig:
                entry = {"sig": sig, "items": {}}
            if best:
                entry["best"] = {sl: it.id for sl, it in base.items() if it is not None}
            for iid, r in results.items():
                if (r or {}).get("status") == "ok":
                    entry["items"][str(iid)] = {**r, "at": int(time.time())}
            allv[key] = entry
            self._write_verdicts(allv)

    def _forget_verdicts(self, spec: str) -> None:
        with self._verdict_lock:
            allv = self._verdicts()
            self._write_verdicts({k: v for k, v in allv.items() if k.split("|")[1:2] != [spec]})

    def _base_for(self, slug: str, spec: str, metric: str, char) -> dict | None:
        """The set the full sim chose, this run or an earlier one (rebuilt from what you
        own now; None if a piece of it is gone or no full sim has run)."""
        if self._key(slug, spec, metric) in self._sim_base:
            return self._sim_base[self._key(slug, spec, metric)]
        ids = (self._verdicts().get(self._key(slug, spec, metric)) or {}).get("best")
        if not ids:
            return None
        have = {}
        for it in list(char.gear.values()) + list(self._owned.get(slug) or []):
            if it is not None:
                have.setdefault(it.id, it)
        if not all(int(i) in have for i in ids.values()):
            return None
        base = {sl: have[int(i)] for sl, i in ids.items()}
        self._sim_base[self._key(slug, spec, metric)] = base
        return base

    def _attach_verdicts(self, slug: str, char, res: dict) -> None:
        """Put saved sim results on the upgrade rows they're about."""
        info = res.get("sim_info") or {}
        spec = info.get("spec")
        if not spec or not info.get("available") or info.get("reason"):
            return
        metric = W.default_metric(spec, self.cfg.extra.get("tank_metric"))
        base = self._base_for(slug, spec, metric, char) or \
            {sl: it for sl, it in char.gear.items() if it is not None}
        entry = self._verdicts().get(self._key(slug, spec, metric)) or {}
        if entry.get("sig") != self._gear_sig(base):
            return
        items, n = entry.get("items") or {}, 0
        for r in U.all_rows(res):
            v = items.get(str(r["item"]["id"]))
            if v is not None and not r.get("sim"):
                r["sim"] = v
                n += 1
        owned = res.get("owned") or {}
        for sw in owned.get("swaps") or []:
            v = (sw.get("item") or {}).get("id") and items.get(str(sw["item"]["id"]))
            if v:
                sw["sim"] = v
                n += 1
        if n:
            res["sim_saved"] = {"metric": metric, "metric_label": W.METRICS[metric][2],
                                "higher_is_better": W.METRICS[metric][1] > 0, "count": n}

    # -- hidden items: in the data, but not actually obtainable in game --------------
    def hidden_items(self) -> dict[int, str]:
        try:
            raw = json.loads(self.hidden_path.read_text())
        except (OSError, ValueError):
            return {}
        return {int(k): str(v) for k, v in raw.items() if str(k).isdigit()}

    def set_hidden(self, item_id: int, name: str, hide: bool) -> dict:
        if item_id <= 0:
            raise ValueError("no item given")
        with self._hidden_lock:
            items = self.hidden_items()
            if hide:
                items[item_id] = (name or "").strip()[:120] or self.fdb.item_name(item_id)
            else:
                items.pop(item_id, None)
            self.hidden_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.hidden_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({str(k): v for k, v in sorted(items.items())}, indent=1))
            tmp.replace(self.hidden_path)
        return {"hidden": self._hidden_list(items)}

    # -- raids that aren't in the game yet: nothing from them is suggested -------------
    def raids_off(self) -> list[str]:
        try:
            raw = json.loads(self.raids_off_path.read_text())
        except (OSError, ValueError):
            return []
        return sorted(x for x in raw if isinstance(x, str) and x in RAID_NAMES) \
            if isinstance(raw, list) else []

    def set_raid_off(self, name: str, off: bool) -> dict:
        if name not in RAID_NAMES:
            raise ValueError(f"{name or 'That'} isn't a raid the gear finder knows")
        with self._hidden_lock:
            have = set(self.raids_off())
            (have.add if off else have.discard)(name)
            self.raids_off_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.raids_off_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(sorted(have), indent=1))
            tmp.replace(self.raids_off_path)
        return {"raids_off": sorted(have)}

    def spec_sets(self) -> dict[str, str]:
        try:
            raw = json.loads(self.spec_sets_path.read_text())
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in raw.items() if isinstance(v, str)} if isinstance(raw, dict) else {}

    def set_spec_set(self, slug: str, role: str, name: str) -> dict:
        """Measure this spec against an Equipment Manager set ("" = what you wear)."""
        if not slug or not role:
            raise ValueError("Import a character first.")
        if role not in G.ROLE_LABELS:
            raise ValueError(f"{role} isn't a spec the gear finder knows")
        with self._hidden_lock:
            have = self.spec_sets()
            key = f"{slug}|{role}"
            if name:
                have[key] = name[:80]
            else:
                have.pop(key, None)
            self.spec_sets_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.spec_sets_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(have, indent=1))
            tmp.replace(self.spec_sets_path)
        return {"spec_set": name}

    def _settings(self, over: dict) -> U.Settings:
        """The search settings: the filters asked for, and the raids you've turned off."""
        return U.Settings.from_config(self.cfg, **{**over, "raids_off": "|".join(self.raids_off())})

    def _hidden_list(self, items=None) -> list[dict]:
        items = self.hidden_items() if items is None else items
        return sorted(({"id": k, "name": v} for k, v in items.items()), key=lambda x: x["name"].lower())

    # -- pinned items: ones you picked to look at, whether or not they're upgrades ------
    def pins(self, slug: str) -> list[int]:
        try:
            raw = json.loads(self.pins_path.read_text())
        except (OSError, ValueError):
            return []
        ids = raw.get(slug) if isinstance(raw, dict) else None
        return [int(i) for i in ids if str(i).isdigit()] if isinstance(ids, list) else []

    def set_pin(self, slug: str, item_id: int, pin: bool) -> dict:
        if not slug:
            raise ValueError("Import a character first.")
        if item_id <= 0 or (pin and not self.fdb.item(item_id)):
            raise ValueError("That item isn't in the item data.")
        with self._pins_lock:
            try:
                raw = json.loads(self.pins_path.read_text())
                raw = raw if isinstance(raw, dict) else {}
            except (OSError, ValueError):
                raw = {}
            ids = [i for i in self.pins(slug) if i != item_id]
            if pin:
                if len(ids) >= U.PIN_MAX:
                    raise ValueError(f"You can pin up to {U.PIN_MAX} items; remove one first.")
                ids.insert(0, item_id)
            raw[slug] = ids
            self.pins_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.pins_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(raw, indent=1))
            tmp.replace(self.pins_path)
        return {"pinned": ids}

    def search_items(self, slug: str, q: str, limit: int = 25, slot: str = "") -> dict:
        """Gear in the item data whose name has `q` in it (or an item id, or a
        Wowhead link), for picking an item that isn't in the suggestions. With
        slot, only gear the character could wear there (either ring or trinket
        slot counts)."""
        q = (q or "").strip()
        raw = U.load_character(slug, self.chars) if slug else None
        char = U.parse_character(raw) if raw else None
        m = re.search(r"item=(\d+)", q) or re.fullmatch(r"#?(\d+)", q)
        items = self.fdb.t("item")
        hits = []
        if m:
            if m.group(1) in items:
                hits = [int(m.group(1))]
        elif len(q) >= 2:
            ql = q.lower()
            for k, row in items.items():
                name = row[0] if row else None
                if name and ql in name.lower() and len(row) > 6 and row[6] in G.INV \
                        and not _TEST_ITEM.search(name):
                    hits.append(int(k))
        hidden, pinned = self.hidden_items(), set(self.pins(slug)) if slug else set()
        pair = {"FINGER_1": "FINGER_2", "FINGER_2": "FINGER_1",
                "TRINKET_1": "TRINKET_2", "TRINKET_2": "TRINKET_1"}
        out = []
        for iid in hits:
            row = items[str(iid)]
            kind = G.INV.get(row[6]) if len(row) > 6 else None
            slots = G.target_slots(kind, char.cls_id) if char and kind else []
            if slot and char and slot not in slots and pair.get(slot) not in slots:
                continue
            out.append({
                "id": iid, "name": row[0] or f"Item {iid}",
                "quality": U.QUALITY.get(row[1], "") if len(row) > 1 else "",
                "req_level": (row[2] or 0) if len(row) > 2 else 0,
                "ilvl": (row[3] or 0) if len(row) > 3 else 0,
                "slot_name": G.SLOT_NAMES.get(slots[0], kind) if slots else
                             (kind or "").replace("_", " ").title(),
                "usable": bool(char) and U.usable(self.fdb, char, iid, min_quality=0),
                "never": self.fdb.never_implemented(iid),
                "hidden": iid in hidden, "pinned": iid in pinned, "slots": slots})
        ql = q.lower()
        out.sort(key=lambda x: (not x["usable"], x["never"], not x["name"].lower().startswith(ql),
                                -x["ilvl"], x["name"]))
        total = len(out)
        out = out[:limit]
        U.tag_reps(out, self.fdb, char)
        return {"items": out, "total": total}

    # -- talents: builds you try out on the talents page, saved per character & spec ----
    def saved_talents(self, slug: str) -> dict:
        try:
            raw = json.loads(self.talents_path.read_text())
        except (OSError, ValueError):
            return {}
        got = raw.get(slug) if isinstance(raw, dict) else None
        return {k: v for k, v in got.items() if isinstance(v, str)} if isinstance(got, dict) else {}

    def _with_talents(self, slug: str, raw: dict) -> dict:
        saved = self.saved_talents(slug)
        return {**raw, "_talents": saved} if saved else raw

    def _talent_ctx(self, slug: str, role: str | None):
        raw, char = self._character(slug, False)
        sd = self.simdata
        if sd is None:
            raise ValueError("Download WoWSims first: the talent trees come with it.")
        role_ = role or G.role_for(char.cls, char.spec)
        spec = W.spec_for(char.cls, role_)
        trees = W.talent_trees(sd, char.cls)
        points = max(0, (char.level or 60) - 9)
        return raw, char, sd, role_, spec, trees, points

    def talents(self, slug: str, role: str | None) -> dict:
        """The class's talent trees, the talents you play, WoWSims' preset for the spec,
        and the build you saved for it (used by every sim)."""
        raw, char, sd, role_, spec, trees, points = self._talent_ctx(slug, role)
        ids = sd.talents.get(char.cls.lower(), [])
        info = self._sim_info(char, role_)
        return {"class": char.cls, "level": char.level, "points": points, "trees": trees,
                "role": role_, "role_label": G.ROLE_LABELS.get(role_, role_),
                "spec": spec, "spec_label": info.get("spec_label"),
                "can_sim": bool(spec and info["available"] and not info["reason"]),
                "reason": info["reason"],
                "active": W.talents_string(raw, ids, None),
                "for_spec": W.talents_string(raw, ids, spec) if spec else None,
                "preset": W.preset_talents(sd, spec) if spec and spec in sd.specs else None,
                "saved": self.saved_talents(slug).get(spec) if spec else None}

    def save_talents(self, slug: str, role: str | None, text: str | None) -> dict:
        """Use this build in every sim for the character and spec (None: go back to
        the talents you play)."""
        raw, char, sd, role_, spec, trees, points = self._talent_ctx(slug, role)
        if not spec:
            raise ValueError(f"WoWSims doesn't sim {G.ROLE_LABELS.get(role_, role_).lower()} "
                             f"for {char.cls}s.")
        text = W.check_talents(trees, text, points) if text else None
        with self._pins_lock:
            try:
                allt = json.loads(self.talents_path.read_text())
                allt = allt if isinstance(allt, dict) else {}
            except (OSError, ValueError):
                allt = {}
            mine = {k: v for k, v in (allt.get(slug) or {}).items() if k != spec}
            if text:
                mine[spec] = text
            if mine:
                allt[slug] = mine
            else:
                allt.pop(slug, None)
            self.talents_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.talents_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(allt, indent=1))
            tmp.replace(self.talents_path)
        log.info("  talents for %s (%s): %s", slug, spec, text or "the ones played")
        return self.talents(slug, role)

    def sim_talents(self, slug: str, role: str | None, over: dict, metric: str | None,
                    builds: list) -> dict:
        """Sim talent builds on what you wear, next to the talents you play."""
        raw, char, sd, role_, spec, trees, points = self._talent_ctx(slug, role)
        info = self._sim_info(char, role_)
        if not spec or info["reason"]:
            raise ValueError(info["reason"] or "WoWSims can't sim this.")
        builds = [W.check_talents(trees, str(b), points) for b in builds if str(b or "").strip() != ""]
        if not builds:
            raise ValueError("Pick some talents to sim.")
        if len(builds) > 6:
            raise ValueError("Sim at most 6 builds at once.")
        # what you wear, as the addon saw it when that's newer (same as the gear sheet)
        _, char, res = self._find(slug, role, over, False)
        res.pop("_gear", None)
        res.pop("_pool", None)
        metric = W.default_metric(spec, metric or self.cfg.extra.get("tank_metric"))
        iters = int(self.cfg.extra.get("sim_iterations") or 5000)
        gear = {sl: it for sl, it in char.gear.items() if it is not None}
        played = {k: v for k, v in raw.items() if k != "_talents"}
        simmers = [W.Simmer(sd, spec, played, iters, gear, metric)]
        simmers += [W.Simmer(sd, spec, {**played, "_talents": {spec: b}}, iters, gear, metric)
                    for b in builds]
        msg = f"Simming {len(builds)} talent build{'s' if len(builds) != 1 else ''} in WoWSims ..."
        self._step(msg)
        jobs = W.run_batch(sd, [W._with_gear(sm.settings, sm.gear, iters) for sm in simmers],
                           progress=lambda d, n: self._step(msg, d, n))
        out = [sm._absorb(sm._key(sm.gear), j) for sm, j in zip(simmers, jobs)]
        sign = W.METRICS[metric][1]
        base = out[0]
        ts = lambda sm: sm.settings["player"].get("talentsString")
        rows = []
        for sm, r in zip(simmers[1:], out[1:]):
            d = (r["value"] - base["value"]) * sign
            rows.append({"talents": ts(sm), "value": round(r["value"], 2), "se": r["se"],
                         "delta": round(d, 2),
                         "delta_pct": round(100 * d / abs(base["value"]), 2) if base["value"] else None})
        return {"spec": spec, "spec_label": info["spec_label"], "metric": metric,
                "metric_label": W.METRICS[metric][2], "higher_is_better": sign > 0,
                "iterations": iters, "version": sd.version,
                "played": {"talents": ts(simmers[0]), "value": round(base["value"], 2),
                           "se": base["se"]},
                "builds": rows, "warnings": simmers[0].warnings}

    def _find(self, slug: str, role: str | None, over: dict, refresh: bool) -> tuple:
        raw, char = self._character(slug, refresh)
        raw = self._with_talents(slug, raw)
        s = self._settings(over)
        market = U.Market(self.profiteer)
        api = self.api if self.has_keys else None
        inv = self.inv.load(slug, char.name)
        if inv is not None and inv.currency:
            char = replace(char, currency=dict(inv.currency))
        owned, notes = [], []
        worn_from = {"source": "blizzard", "time": char.summary().get("fetched")}
        # the addon sees gear the moment you put it on; Blizzard's profile only after a
        # logout and a re-import. Use whichever is newer.
        if inv is not None and inv.equipped and inv.bags_time > (worn_from["time"] or 0):
            self._step("Reading what the addon saw you wearing ...")
            gear, gnotes = U.addon_gear(self.fdb, char, inv.equipped, self.cache, api, self.simdata)
            if gear:
                changed = sorted(G.SLOT_NAMES.get(sl, sl) for sl in set(gear) | set(char.gear)
                                 if (gear.get(sl) and gear[sl].id) != (char.gear.get(sl) and char.gear[sl].id))
                char = replace(char, gear=gear)
                worn_from = {"source": "addon", "time": inv.bags_time, "changed": changed}
                notes += gnotes
        if inv is not None:
            self._step("Reading your bags and bank ...")
            owned, notes = U.owned_items(self.fdb, char, inv.owned, self.cache, api,
                                         self.simdata)
        role_ = role or G.role_for(char.cls, char.spec)
        # Equipment Manager sets: each as the gear you'd have on with it equipped, and
        # the one chosen for this spec (if any) stands in for what you wear
        set_gear: dict[str, dict] = {}
        if inv is not None and inv.sets:
            self._step("Reading your equipment sets ...")
            for name, items in inv.sets.items():
                set_gear[name] = self._set_gear(char, items, api)
        spec_set = self.spec_sets().get(f"{slug}|{role_}")
        if spec_set in set_gear:
            worn = char.gear
            char = replace(char, gear=set_gear[spec_set])
            owned = U.swap_pool(owned, worn, char.gear)
            worn_from = {**worn_from, "source": "set", "name": spec_set}
        else:
            spec_set = None
        measured, weights_info = self._stat_weights(slug, raw, char, role_, s)
        cfg_w = self.cfg.extra.get("weights") or {}
        overrides = {**cfg_w, role_: {**(measured or {}), **(cfg_w.get(role_) or {})}}
        self._step("Finding upgrades ...")

        def progress(d, n, msg=None):
            # item stats come from Blizzard once per item and are kept, so a long wait
            # here only happens the first time (about 1-2 minutes for ~3,000 items)
            self._step(msg or f"Looking up item stats from Blizzard: {d:,} of {n:,}. "
                              "First time only; they're saved for next time ...", d, n)
        def build(pool):
            res = U.find_upgrades(self.fdb, char, self.cache, market, s, role=role or None,
                                  api=api, weight_overrides=overrides,
                                  progress=progress,
                                  owned=pool, hidden=set(self.hidden_items()),
                                  pinned=self.pins(slug), have=owned)
            res["owned"]["inventory"] = inv.summary() if inv else None
            res["owned"]["spec_set"] = spec_set
            w = res["weights"]
            res["owned"]["sets"] = [
                {"name": n, "score": round(sum(G.score(it.stats, w, sl) for sl, it in g.items())
                                           + G.set_score(g, w), 1),
                 "gear": {sl: {**it.as_dict(), "score": round(G.score(it.stats, w, sl), 1)}
                          for sl, it in g.items()}}
                for n, g in sorted(set_gear.items())]
            res["owned"]["worn_from"] = worn_from
            res["owned"]["notes"] = notes
            res["bis_info"] = self._bis_tags(char.cls, res)
            res["meta"]["prices"] = {"source": "Forever Profiteer" if market.available else None,
                                     "site": P.SITE, "notes": market.notes}
            res["sim_info"] = self._sim_info(char, res["role"])
            res["weights_info"] = {**weights_info,
                                   "standard": G.weights_for(role_, G.Ratings(s.hit_rating, s.crit_rating),
                                                             cfg_w.get(role_), cls=char.cls)}
            self._attach_verdicts(slug, char, res)
            return res

        self._owned[slug] = owned
        res = build(owned)
        # Stat points put something from your bags in the best set, but WoWSims already
        # said it's no better than what you wear: leave it out, and measure the
        # upgrades against the set without it.
        left_out = [sw for sw in res["owned"].get("swaps") or []
                    if sw.get("item") and (sw.get("sim") or {}).get("status") == "ok"
                    and sw["sim"]["delta"] <= 0]
        if left_out:
            gone = {sw["item"]["id"] for sw in left_out}
            res = build([it for it in owned if it.id not in gone])
            res["owned"]["sim_left_out"] = left_out
        sd = self.simdata
        res["spec_options"] = []
        for o in G.spec_options(char.cls):
            sp = W.spec_for(char.cls, o["role"])
            res["spec_options"].append({**o, "sim": bool(sp and sd and sp in sd.specs),
                                        "active": o["role"] == res["role"]})
        return raw, char, res

    def upgrades(self, slug: str, role: str | None, over: dict, refresh: bool) -> dict:
        _, char, res = self._find(slug, role, over, refresh)
        res.pop("_gear", None)
        res.pop("_pool", None)
        self._add_icons(res)
        U.tag_reps(res, self.fdb, char)
        return res

    # -- icons for the character sheet -----------------------------------------
    def _icon_ids(self, res: dict) -> set[int]:
        ids = {it["id"] for it in (res.get("worn") or {}).values()}
        for row in res.get("slots") or []:
            if row.get("current"):
                ids.add(row["current"]["id"])
            for c in (row.get("best_value") or []) + (row.get("biggest") or []):
                ids.add(c["item"]["id"])
        # every upgrade row shows its icon
        for key in ("ranked", "biggest", "sim_ranked", "pinned", "owned_gear"):
            for c in res.get(key) or []:
                ids.add(c["item"]["id"])
        for d in (res.get("dungeons") or []) + (res.get("instances") or []):
            for c in d["items"]:
                ids.add(c["item"]["id"])
        owned = res.get("owned") or {}
        for sw in (owned.get("swaps") or []) + ((owned.get("sim") or {}).get("swaps") or []):
            if sw.get("item"):
                ids.add(sw["item"]["id"])
        return ids

    def icons(self, ids) -> dict[str, str]:
        """Icon URLs from Blizzard's item media API, cached on disk. Falls back to
        the icon name in WoWSims' data when Blizzard has none (or no keys)."""
        if self._icons is None:
            try:
                self._icons = json.loads(self.icon_path.read_text())
            except (OSError, ValueError):
                self._icons = {}
        cache = self._icons
        missing = [i for i in {str(i) for i in ids} if i not in cache]
        if missing and self.has_keys:
            api = self.api

            def one(iid):
                for ns in (api.static_ns, f"static-classic1x-{api.region}"):
                    try:
                        d, _ = api.get(f"/data/wow/media/item/{iid}", ns)
                    except Exception:
                        continue
                    for a in d.get("assets") or []:
                        if a.get("key") == "icon" and a.get("value"):
                            return a["value"]
                return ""
            with ThreadPoolExecutor(8) as ex:
                for iid, url in zip(missing, ex.map(one, missing)):
                    cache[iid] = url
            try:
                self.icon_path.write_text(json.dumps(cache))
            except OSError:
                pass
        sd = self.simdata
        out = {}
        for i in {str(i) for i in ids}:
            url = cache.get(i) or ""
            if not url:
                name = ((sd.items.get(i) or {}).get("i") if sd is not None else None) \
                    or (U.tier_piece(i) or {}).get("icon")
                if name:
                    url = f"https://render.worldofwarcraft.com/classic-us/icons/56/{name}.jpg"
            if url:
                out[i] = url
        return out

    def _add_icons(self, res: dict) -> None:
        try:
            res["icons"] = self.icons(self._icon_ids(res))
        except Exception:           # icons are decoration; never fail the page over them
            log.warning("item icons failed", exc_info=True)
            res["icons"] = {}

    # -- stat weights measured in WoWSims ----------------------------------------
    # Per character, spec and metric, for the gear worn when they were measured; measured
    # again when that gear, the WoWSims version or the spec's sim setup changes.
    def _all_weights(self) -> dict:
        try:
            return json.loads(self.weights_path.read_text())
        except (OSError, ValueError):
            return {}

    def _stat_weights(self, slug: str, raw: dict, char, role: str, s) -> tuple[dict | None, dict]:
        """(weight overrides for this role or None, what to tell the page about them)."""
        info = {"source": "standard", "reason": None}
        if not s.sim_weights:
            info["reason"] = "you chose the standard weights"
            return None, info
        sim = self._sim_info(char, role)
        if not sim["available"] or sim["reason"]:
            info["reason"] = sim["reason"] or "WoWSims isn't downloaded"
            return None, info
        sd, spec, metric = self.simdata, sim["spec"], sim["metric"]
        key = self._key(slug, spec, metric)
        sig = f"{sd.version}|{self._gear_sig({sl: it for sl, it in char.gear.items() if it})}"
        entry = self._all_weights().get(key)
        if not entry or entry.get("sig") != sig:
            self._step("Measuring what each stat is worth to you in WoWSims ...")
            simmer = W.Simmer(sd, spec, raw,
                              items={sl: it for sl, it in char.gear.items() if it},
                              metric=metric)
            try:
                m = W.measure_weights(
                    simmer, role, G.SCHOOL_WEIGHTS.get(char.cls, {}),
                    progress=lambda d, n: self._step(
                        "Measuring what each stat is worth to you in WoWSims ...", d, n))
            except (RuntimeError, ValueError, OSError) as e:
                log.warning("stat weights for %s: %s", key, e)
                info["reason"] = f"measuring them failed ({e})"
                return None, info
            finally:
                simmer.close()
            entry = {"sig": sig, **m}
            with self._verdict_lock:
                allw = self._all_weights()
                allw[key] = entry
                tmp = self.weights_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(allw))
                tmp.replace(self.weights_path)
            log.info("  stat weights for %s: %s", key, entry["per_point"])
        ratings = G.Ratings(s.hit_rating, s.crit_rating)
        over = G.measured_overrides(role, entry["per_point"], ratings)
        if over is None:
            info["reason"] = (f"{G.WEIGHT_ANCHOR.get(role, 'the main stat').replace('_', ' ').lower()} "
                              "made no difference in the sim")
            return None, info
        info.update(source="wowsims", spec_label=sim["spec_label"], metric=metric,
                    version=entry["version"], at=entry["at"], iterations=entry["iterations"])
        return over, info

    def _forget_weights(self, spec: str) -> None:
        with self._verdict_lock:
            allw = self._all_weights()
            keep = {k: v for k, v in allw.items() if k.split("|")[1:2] != [spec]}
            if keep != allw:
                tmp = self.weights_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(keep))
                tmp.replace(self.weights_path)

    def _sim_info(self, char, role: str) -> dict:
        spec = W.spec_for(char.cls, role)
        sd = self.simdata
        info = {"available": sd is not None, "spec": spec,
                "spec_label": W.SPEC_LABELS.get(spec, spec) if spec else None,
                "tank": spec in W.TANK_SPECS,
                "metric": (W.default_metric(spec, self.cfg.extra.get("tank_metric"))
                           if spec else None),
                "version": sd.version if sd else None, "reason": None}
        if spec is None:
            info["reason"] = (f"WoWSims doesn't sim {G.ROLE_LABELS.get(role, role).lower()} "
                              f"for {char.cls}s. It covers: " + ", ".join(W.SPEC_LABELS.values()))
        elif sd and spec not in sd.specs:
            info["reason"] = (f"Your WoWSims download is from before the gear finder could "
                              f"sim {info['spec_label']}. Update it to sim this character.")
            info["update"] = True
        return info

    def sim(self, slug: str, role: str | None, over: dict, metric: str | None = None,
            top: int | None = None) -> dict:
        """The upgrade list with WoWSims: your best owned set first, then upgrades
        to it."""
        raw, char, res = self._find(slug, role, over, False)
        info = res["sim_info"]
        best_items, pool = res.pop("_gear"), res.pop("_pool")
        if not info["available"]:
            raise ValueError("Download WoWSims first (python -m gearfinder data).")
        if info["reason"]:
            raise ValueError(info["reason"])
        sd, spec = self.simdata, info["spec"]
        metric = W.default_metric(spec, metric or self.cfg.extra.get("tank_metric"))
        iters = int(self.cfg.extra.get("sim_iterations") or 5000)
        top = int(top or self.cfg.extra.get("sim_top") or 20)

        simmer = W.Simmer(sd, spec, raw, iters, char.gear, metric)
        try:
            base_items = char.gear
            if pool:
                self._step("Simming the best set from your bags and bank ...")
                worn = simmer.run(simmer.gear)
                # start from the weights' pick, but keep worn pieces the sim can't model
                start = {}
                for sl in G.SLOTS:
                    it = best_items.get(sl)
                    if it is not None and W.spec_of_item(sd, it)[0] is None:
                        it = char.gear.get(sl)
                    start[sl] = it
                weights = res["weights"]
                order = sorted(pool + list(char.gear.values()),
                               key=lambda it: -G.score(it.stats, weights,
                                                       it.kind if it.kind in G.SLOTS
                                                       else "MAIN_HAND"))
                opt, opt_r, _ = W.optimize_owned(
                    simmer, start, order, char.cls_id in G.DUAL_WIELD,
                    progress=lambda n: self._step(
                        f"Trying your bag and bank gear in WoWSims ({n} sets) ..."))
                # a slot the best set leaves empty gets back what you wear, when it
                # fits (no reason to take off an off hand that costs nothing)
                for sl in G.SLOTS:
                    if opt.get(sl) is None and char.gear.get(sl) is not None:
                        mh = opt.get("MAIN_HAND")
                        if sl == "OFF_HAND" and mh is not None and mh.kind == "TWO_HAND":
                            continue
                        if any(v is char.gear[sl] for v in opt.values()):
                            continue
                        opt[sl] = char.gear[sl]
                        opt_r = simmer.run({s_: W.spec_of_item(sd, i)[0] for s_, i in opt.items()
                                            if i is not None and W.spec_of_item(sd, i)[0]})
                base_items = {k: v for k, v in opt.items() if v is not None}
                self._sim_base[self._key(slug, spec, metric)] = base_items
                simmer.gear = {}
                for sl, it in base_items.items():
                    sp, _ = W.spec_of_item(sd, it)
                    if sp:
                        simmer.gear[sl] = sp
                sign = W.METRICS[metric][1]
                swaps = []
                for sl in G.SLOTS:
                    new, old = opt.get(sl), char.gear.get(sl)
                    if new is not old:
                        swaps.append({"slot": sl, "slot_name": G.SLOT_NAMES[sl],
                                      "item": new.as_dict() if new else None,
                                      "replaces": old.name if old else None})
                gain = (opt_r["value"] - worn["value"]) * sign
                res["owned"]["sim"] = {
                    "worn": worn["value"], "best": opt_r["value"], "gain": round(gain, 2),
                    "gain_pct": (round(100 * gain / abs(worn["value"]), 2)
                                 if worn["value"] else None),
                    "swaps": swaps, "metric": metric,
                    "gear": {sl: it.as_dict() for sl, it in opt.items() if it is not None}}
            picks, seen = [], set()
            for row in res["ranked"][:top] + res["biggest"][:max(top // 2, 1)]:
                if row["item"]["id"] not in seen:
                    seen.add(row["item"]["id"])
                    picks.append(row)
            self._step(f"Simming {len(picks)} upgrades in WoWSims ...")
            sim = W.sim_candidates(sd, spec, raw, char, picks, iters,
                                   progress=lambda d, n: self._step(
                                       "Simming upgrades in WoWSims ...", d, n),
                                   items=base_items, metric=metric, simmer=simmer)
        finally:
            simmer.close()
        W.attach(res, sim)
        self._save_verdicts(slug, spec, metric, base_items, sim["results"],
                            best=self._key(slug, spec, metric) in self._sim_base)
        self._add_icons(res)
        return res

    def _sim_prep(self, slug: str, role: str | None, over: dict, metric: str | None):
        """What a one-off sim needs: the upgrade rows, the spec, and the gear to
        measure against (the last full sim's pick, else what you wear)."""
        raw, char, res = self._find(slug, role, over, False)
        info = res["sim_info"]
        res.pop("_gear", None)
        res.pop("_pool", None)
        if not info["available"]:
            raise ValueError("Download WoWSims first (button on the page, or "
                             "python -m gearfinder data --sim).")
        if info["reason"]:
            raise ValueError(info["reason"])
        rows = U.all_rows(res)
        spec = info["spec"]
        metric = W.default_metric(spec, metric or self.cfg.extra.get("tank_metric"))
        iters = int(self.cfg.extra.get("sim_iterations") or 5000)
        base = self._base_for(slug, spec, metric, char)
        based_on = "the gear your last full sim picked"
        if base is None:
            # stat weights' pick from the bank can sim worse than what you wear;
            # until a full sim has chosen, measure against what you wear
            base = {sl: it for sl, it in char.gear.items() if it is not None}
            based_on = "what you're wearing (run the full sim to use your best bags & bank gear)"
        return raw, char, rows, spec, metric, iters, base, based_on

    def sim_item(self, slug: str, role: str | None, over: dict, metric: str | None,
                 item_id: int) -> dict:
        """Sim one upgrade in WoWSims, against the gear the last full sim chose
        (else what you wear)."""
        raw, char, rows, spec, metric, iters, base, based_on = self._sim_prep(slug, role, over, metric)
        row = next((r for r in rows if r["item"]["id"] == item_id), None)
        if row is None:
            raise ValueError("That item isn't in the upgrade list any more; refresh the page.")
        self._step(f"Simming {row['item']['name']} in WoWSims ...")
        sim = W.sim_candidates(self.simdata, spec, raw, char, [row], iters,
                               progress=lambda d, n: self._step(
                                   f"Simming {row['item']['name']} in WoWSims ...", d, n),
                               items=base, metric=metric)
        meta = {k: v for k, v in sim.items() if k != "results"}
        meta["based_on"] = based_on
        self._save_verdicts(slug, spec, metric, base, {item_id: sim["results"][item_id]})
        return {"item_id": item_id, "result": sim["results"][item_id], "sim": meta}

    def sim_plan(self, slug: str, role: str | None, over: dict, metric: str | None,
                 item_ids: list[int], enchants: dict | None = None) -> dict:
        """Sim several upgrades worn together, added one at a time, then the enchant
        picks ({slot: effect id}) on top, on whatever the plan leaves in each slot."""
        enchants = {str(k): int(v) for k, v in (enchants or {}).items()
                    if str(v).isdigit() and int(v) > 0}
        if not item_ids and not enchants:
            raise ValueError("Pick at least one upgrade or enchant for the plan.")
        if len(item_ids) > 12:
            raise ValueError("Pick at most 12 upgrades for one plan.")
        raw, char, rows, spec, metric, iters, base, based_on = self._sim_prep(slug, role, over, metric)
        by_id = {}
        for r in rows:
            by_id.setdefault(r["item"]["id"], r)
        # a pick can leave the list between loading the page and simming (worn now,
        # hidden, filtered out): sim the rest, and say which were left out
        missing = [i for i in dict.fromkeys(item_ids) if i not in by_id]
        picks = [by_id[i] for i in dict.fromkeys(item_ids) if i in by_id]
        if missing and not picks and not enchants:
            raise ValueError("The picked items aren't in the upgrade list any more "
                             "(worn now, hidden or filtered out). Refresh the page.")
        parts = [f"{len(picks)} upgrade{'s' if len(picks) != 1 else ''}"] if picks else []
        if enchants:
            parts.append(f"{len(enchants)} enchant{'s' if len(enchants) != 1 else ''}")
        msg = f"Simming a plan of {' and '.join(parts)} ..."
        self._step(msg)
        sd = self.simdata

        def enchant_problem(sl, eid, it):
            if isinstance(it, dict):
                it = G.Item(id=it["id"], name=it.get("name", ""), kind=it.get("kind", ""),
                            item_class=it.get("item_class", -1), subclass=it.get("subclass", -1))
            row = sd.enchant_info.get(str(eid)) or {}
            if not E.fits(row, sl, it, char.cls_id, char.level):
                return f"doesn't fit {it.name or 'the item'} in this plan"
            return None
        simmer = W.Simmer(sd, spec, raw, iters, base, metric)
        try:
            out = W.sim_plan(simmer, picks, base, progress=lambda d, n: self._step(msg, d, n),
                             enchants=enchants, enchant_problem=enchant_problem)
        finally:
            simmer.close()
        for iid in missing:
            out["steps"].append({"kind": "item", "item_id": iid,
                                 "name": (self.fdb.item(iid) or [f"Item {iid}"])[0] or f"Item {iid}",
                                 "status": "skipped",
                                 "reason": "isn't in the upgrade list any more (worn now, hidden or filtered out)"})
        out["based_on"] = based_on
        return out

    def _page_gear(self, char, owned: list, gear: dict) -> dict:
        """{slot: gear.Item} for gear the page sends ({slot: item dict with id, name,
        kind, enchant}): the real items, with their enchant and random suffix, where you
        own them, else the item as ForeverDB knows it (a plan item you don't have yet)."""
        mine = [it for it in char.gear.values() if it is not None] + list(owned or [])
        out = {}
        main = gear.get("MAIN_HAND") if isinstance(gear.get("MAIN_HAND"), dict) else None
        for sl in G.SLOTS:
            d = gear.get(sl)
            if not isinstance(d, dict) or not str(d.get("id") or "").isdigit():
                continue
            if sl == "OFF_HAND" and main and main.get("kind") == "TWO_HAND":
                continue
            iid, ench = int(d["id"]), int(d.get("enchant") or 0)
            same = [it for it in mine if it.id == iid]
            it = next((x for x in same if (x.enchant or 0) == ench), same[0] if same else None)
            if it is None:
                row = self.fdb.item(iid) or []
                cls = d.get("item_class", row[4] if len(row) > 4 else -1)
                sub = d.get("subclass", row[5] if len(row) > 5 else -1)
                it = G.Item(id=iid, name=str(d.get("name") or (row[0] if row else "") or ""),
                            kind=str(d.get("kind") or ""), enchant=ench, where="plan",
                            item_class=int(cls if cls is not None else -1),
                            subclass=int(sub if sub is not None else -1))
            out[sl] = it
        return out

    def sim_gear(self, slug: str, role: str | None, over: dict, metric: str | None,
                 gear: dict) -> dict:
        """Sim exactly the gear the page's gear sheet shows ({slot: item dict with id,
        name, enchant}) next to what you wear. A piece WoWSims can't model keeps
        what you wear in its slot, and is listed."""
        raw, char, res = self._find(slug, role, over, False)
        info = res["sim_info"]
        res.pop("_gear", None)
        owned = list(res.pop("_pool", None) or []) + list(self._owned.get(slug) or [])
        if not info["available"]:
            raise ValueError("Download WoWSims first (button on the page, or "
                             "python -m gearfinder data --sim).")
        if info["reason"]:
            raise ValueError(info["reason"])
        if not isinstance(gear, dict):
            raise ValueError("No gear to sim.")
        sd, spec = self.simdata, info["spec"]
        metric = W.default_metric(spec, metric or self.cfg.extra.get("tank_metric"))
        iters = int(self.cfg.extra.get("sim_iterations") or 5000)
        # the real items (with their enchant and random suffix) where you own them
        mine = [it for it in char.gear.values() if it is not None] + owned

        def real(d: dict):
            iid, ench = int(d.get("id") or 0), int(d.get("enchant") or 0)
            same = [it for it in mine if it.id == iid]
            for it in same:
                if (it.enchant or 0) == ench:
                    return it
            return same[0] if same else G.Item(id=iid, name=str(d.get("name") or ""),
                                                kind=str(d.get("kind") or ""), enchant=ench)

        simmer = W.Simmer(sd, spec, raw, iters, char.gear, metric)
        shown, skipped, changed = {}, [], 0
        main = gear.get("MAIN_HAND") if isinstance(gear.get("MAIN_HAND"), dict) else None
        for sl in G.SLOTS:
            d = gear.get(sl)
            if sl == "OFF_HAND" and main and main.get("kind") == "TWO_HAND":
                d = None
            worn = char.gear.get(sl)
            if not isinstance(d, dict) or not str(d.get("id") or "").isdigit():
                changed += worn is not None
                continue
            it = real(d)
            sp, problem = W.spec_of_item(sd, it)
            if problem:
                kept = simmer.gear.get(sl) if worn is not None and worn.id != it.id else None
                skipped.append({"slot": sl, "slot_name": G.SLOT_NAMES.get(sl, sl),
                                "name": it.name or f"item {it.id}", "reason": problem,
                                "kept": worn.name if kept else None})
                if kept:
                    shown[sl] = kept
                continue
            shown[sl] = sp
            changed += worn is None or worn.id != it.id or (worn.enchant or 0) != (it.enchant or 0)
        self._step("Simming the gear on the sheet in WoWSims ...")
        simmer.prefetch([simmer.gear, shown],
                        progress=lambda d, n: self._step(
                            "Simming the gear on the sheet in WoWSims ...", d, n))
        base, r = simmer.run(simmer.gear), simmer.run(shown)
        sign = W.METRICS[metric][1]
        delta = (r["value"] - base["value"]) * sign
        return {"spec": spec, "spec_label": W.SPEC_LABELS.get(spec, spec), "metric": metric,
                "metric_label": W.METRICS[metric][2], "higher_is_better": sign > 0,
                "iterations": iters, "version": sd.version,
                "worn": {"value": round(base["value"], 2), "se": base["se"]},
                "shown": {"value": round(r["value"], 2), "se": r["se"], "metrics": r["metrics"]},
                "delta": round(delta, 2),
                "delta_pct": round(100 * delta / abs(base["value"]), 2) if base["value"] else None,
                "changed": changed, "skipped": skipped,
                "warnings": simmer.warnings + r["warnings"]}

    # -- enchants ---------------------------------------------------------------
    def _set_gear(self, char, items: dict, api) -> dict:
        """The gear you'd wear with an equipment set on: its items, nothing in a slot it
        leaves empty, and what you wear in slots it ignores."""
        got, _ = U.addon_gear(self.fdb, char, {sl: o for sl, o in items.items() if o is not None},
                              self.cache, api, self.simdata)
        gear = dict(char.gear)
        for sl, o in items.items():
            if o is None:
                gear.pop(sl, None)
            elif sl in got:
                gear[sl] = got[sl]
        mh = gear.get("MAIN_HAND")
        if mh is not None and mh.kind == "TWO_HAND" and "OFF_HAND" not in items:
            gear.pop("OFF_HAND", None)
        return {sl: it for sl, it in gear.items() if it is not None}

    def _enchant_slots(self, char, base: dict, weights: dict) -> list[tuple]:
        """(slot, item, options) for every piece that can take an enchant worth having."""
        sd = self.simdata
        if sd is None or not sd.enchant_info:
            raise ValueError("Enchant data comes with WoWSims: download (or update) it first.")
        out = []
        for sl in G.SLOTS:
            it = base.get(sl)
            if it is None or sl not in E.SLOT_TYPES:
                continue
            opts = E.options(sd, sl, it, char.cls_id, char.level, weights)
            if opts:
                out.append((sl, it, opts))
        return out

    def _enchant_base(self, slug, char, res, metric, gear=None):
        if isinstance(gear, dict) and gear:
            owned = list(res.get("_pool") or []) + list(self._owned.get(slug) or [])
            base = self._page_gear(char, owned, gear)
            if base:
                return base, "the Best gear on your gear sheet, your plan included"
        info = res["sim_info"]
        spec = info.get("spec") if info.get("available") and not info.get("reason") else None
        if spec:
            metric = W.default_metric(spec, metric or self.cfg.extra.get("tank_metric"))
            base = self._base_for(slug, spec, metric, char)
            if base is not None:
                return base, "the gear your last full sim picked"
        return ({sl: it for sl, it in char.gear.items() if it is not None},
                "what you're wearing")

    def enchants(self, slug: str, role: str | None, over: dict, metric: str | None,
                 gear: dict | None = None) -> dict:
        """Each piece of your gear (or the gear the page sends, such as the gear sheet's
        Best view with your plan): its enchant now, the enchants worth considering
        (by stat weights), and how you'd get each one and what it costs."""
        raw, char, res = self._find(slug, role, over, False)
        res.pop("_gear", None)
        base, based_on = self._enchant_base(slug, char, res, metric, gear)
        res.pop("_pool", None)
        weights = res["weights"]
        s = self._settings(over)
        market = U.Market(self.profiteer)
        market.restrict(char.faction, char.ruleset)
        finder = U.SourceFinder(self.fdb, char, market, s)
        ridx = E.recipe_index(self.fdb)
        sd = self.simdata
        slots = []
        work = self._enchant_slots(char, base, weights)
        # price every reagent and enchant item in one batch (a few dozen items, cached
        # an hour), so the per-search lookup cap isn't used up on them
        want = set()
        for _, _, opts in work:
            for o in opts:
                spell = E.enchanting_spell(self.fdb, ridx, o)
                if spell:
                    want |= {int(i) for i in (self.fdb.t("recipe").get(spell) or {}).get("re") or {}}
                elif o.get("item"):
                    want.add(int(o["item"]))
        if want and market.fp_markets:
            self._step("Getting reagent prices from Forever Profiteer ...")
            market.prefetch(sorted(want)[:150])
        for n, (sl, it, opts) in enumerate(work, 1):
            self._step("Pricing enchants ...", n, len(work))
            cur = sd.enchant_info.get(str(it.enchant)) if it.enchant else None
            current = None
            if it.enchant:
                current = {"id": it.enchant, "name": cur["n"] if cur else f"enchant {it.enchant}",
                           "text": E.describe(cur) if cur else "",
                           "points": round(G.score(E.enchant_stats(cur), weights, sl), 1) if cur else None}
            for o in opts:
                o["how"] = E.how_to_get(finder, self.fdb, ridx, o)
                o["current"] = bool(current and (o["id"] == current["id"] or o["name"] == current["name"]))
                o["gain"] = round(o["points"] - (current["points"] or 0 if current else 0), 1)
            slots.append({"slot": sl, "slot_name": G.SLOT_NAMES.get(sl, sl), "item": it.as_dict(),
                          "current": current, "options": opts})
        info = res["sim_info"]
        return {"role": res["role"], "role_label": res["role_label"], "based_on": based_on,
                "slots": slots, "can_sim": bool(info.get("available") and not info.get("reason")),
                "spec_label": info.get("spec_label"), "prices": market.available}

    def sim_enchants(self, slug: str, role: str | None, over: dict, metric: str | None,
                     choices: dict | None, gear: dict | None = None) -> dict:
        """With no choices: sim every enchant option on its own, slot by slot (and what
        your current enchant is worth). With {slot: enchant id}: sim them together, added
        one at a time. gear: the gear to enchant, as the page sends it (else the last
        full sim's pick, or what you wear)."""
        raw, char, rows, spec, metric, iters, base, based_on = self._sim_prep(slug, role, over, metric)
        _, _, res = self._find(slug, role, over, False)
        if isinstance(gear, dict) and gear:
            base, based_on = self._enchant_base(slug, char, res, metric, gear)
        res.pop("_pool", None)
        weights = res["weights"]
        sd = self.simdata
        work = self._enchant_slots(char, base, weights)
        simmer = W.Simmer(sd, spec, raw, iters, base, metric)
        sign = W.METRICS[simmer.metric][1]

        def with_enchant(gear, sl, eid):
            g = dict(gear)
            if g.get(sl) is None:
                return None
            spec_ = dict(g[sl])
            if eid:
                spec_["enchant"] = eid
            else:
                spec_.pop("enchant", None)
            g[sl] = spec_
            return g
        try:
            base_r = simmer.run(simmer.gear)
            out = {"spec_label": W.SPEC_LABELS.get(spec, spec), "metric": simmer.metric,
                   "higher_is_better": sign > 0, "iterations": simmer.iterations,
                   "based_on": based_on,
                   "baseline": {"value": round(base_r["value"], 2), "se": base_r["se"]}}
            if not choices:
                total = sum(len(o) + 1 for _, _, o in work)
                batch = []
                for sl, it, opts in work:
                    if it.enchant:
                        batch.append(with_enchant(simmer.gear, sl, 0))
                    batch += [with_enchant(simmer.gear, sl, o["id"]) for o in opts
                              if o["id"] in sd.enchants]
                simmer.prefetch([g for g in batch if g is not None],
                                lambda d, n: self._step("Simming enchants in WoWSims ...", d, n))
                done, results, current_worth = 0, {}, {}
                for sl, it, opts in work:
                    per = {}
                    if it.enchant:
                        g = with_enchant(simmer.gear, sl, 0)
                        if g is not None:
                            r = simmer.run(g)
                            current_worth[sl] = round((base_r["value"] - r["value"]) * sign, 2)
                    done += 1
                    for o in opts:
                        self._step("Simming enchants in WoWSims ...", done, total)
                        done += 1
                        if o["id"] not in sd.enchants:
                            per[o["id"]] = {"status": "skipped", "reason": "WoWSims can't apply it"}
                            continue
                        g = with_enchant(simmer.gear, sl, o["id"])
                        if g is None:
                            continue
                        r = simmer.run(g)
                        per[o["id"]] = {"status": "ok", "value": round(r["value"], 2),
                                        "delta": round((r["value"] - base_r["value"]) * sign, 2)}
                    results[sl] = per
                out.update({"results": results, "current_worth": current_worth})
            else:
                gear, cur, steps = dict(simmer.gear), base_r, []
                order = [sl for sl, _, _ in work if str(choices.get(sl) or "") not in ("", "0")]
                for n, sl in enumerate(order, 1):
                    self._step("Simming your enchant plan ...", n, len(order))
                    eid = int(choices[sl])
                    row = sd.enchant_info.get(str(eid)) or {}
                    g = with_enchant(gear, sl, eid)
                    if g is None or eid not in sd.enchants:
                        steps.append({"slot": sl, "id": eid, "name": row.get("n", str(eid)),
                                      "status": "skipped", "reason": "WoWSims can't apply it"})
                        continue
                    r = simmer.run(g)
                    steps.append({"slot": sl, "id": eid, "name": row.get("n", str(eid)), "status": "ok",
                                  "value": round(r["value"], 2),
                                  "delta": round((r["value"] - cur["value"]) * sign, 2)})
                    gear, cur = g, r
                total = (cur["value"] - base_r["value"]) * sign
                out.update({"steps": steps, "final": {"value": round(cur["value"], 2), "se": cur["se"]},
                            "delta": round(total, 2),
                            "delta_pct": round(100 * total / abs(base_r["value"]), 2) if base_r["value"] else None})
            out["warnings"] = simmer.warnings + base_r["warnings"]
            return out
        finally:
            simmer.close()

    # -- rotation settings -------------------------------------------------------
    def _spec_ok(self, spec: str) -> W.SimData:
        sd = self.simdata
        if sd is None:
            raise ValueError("Download WoWSims first.")
        if spec not in sd.specs:
            raise ValueError(f"WoWSims has no setup for {spec!r}.")
        return sd

    def sim_setup(self, spec: str) -> dict:
        return W.sim_setup(self._spec_ok(spec), spec)

    def save_sim_setup(self, spec: str, body: dict) -> dict:
        """Save your rotation settings for a spec, after WoWSims has read them."""
        sd = self._spec_ok(spec)
        if body.get("reset"):
            W.save_custom(sd, spec, {})
        else:
            base = sd.spec_settings(spec, custom=False)
            base_rot = base["player"].get("rotation") or {}
            custom: dict = {}
            text = body.get("rotation_text")
            rot = base_rot
            if text is not None and text.strip() != W.rotation_text(sd, spec, base_rot).strip():
                parsed, msgs = W.parse_rotation(sd, spec, text)
                if parsed is None:
                    raise ValueError("WoWSims can't read the rotation: " + "; ".join(msgs[:5]))
                custom["rotation"] = rot = parsed
            known = {v["name"]: v for v in W.rotation_vars(rot)}
            defaults = {k: v["value"] for k, v in known.items()}
            changed = {k: str(v).strip() for k, v in (body.get("vars") or {}).items()
                       if k in defaults and str(v).strip() != defaults[k]}
            bad = [f"{k} should be {want}" for k, v in changed.items()
                   if (want := W.check_var(known[k]["kind"], v))]
            if bad:
                raise ValueError("; ".join(bad))
            if changed:
                custom["vars"] = changed
                # check the values read as WoWSims values
                trial = W.apply_custom({"player": {"rotation": json.loads(json.dumps(rot))}},
                                       {"vars": changed})
                _, msgs = W.parse_rotation(sd, spec, W.rotation_text(
                    sd, spec, trial["player"]["rotation"]))
                if _ is None:
                    raise ValueError("WoWSims can't read those values: " + "; ".join(msgs[:5]))
            dur = body.get("duration")
            enc = base.get("encounter")
            if dur not in (None, "") and enc:
                dur = float(dur)
                if not 10 <= dur <= 1800:
                    raise ValueError("Fight length must be 10 to 1800 seconds.")
                if dur != enc.get("duration"):
                    custom["duration"] = dur
            W.save_custom(sd, spec, custom)
        # sims picked under the old settings no longer hold
        self._sim_base = {k: v for k, v in self._sim_base.items() if k.split("|")[1] != spec}
        self._forget_verdicts(spec)
        self._forget_weights(spec)
        return W.sim_setup(sd, spec)

    # -- best in slot (Wowhead) ----------------------------------------------------
    def _bis_tags(self, cls: str, res: dict) -> dict:
        """Mark upgrade rows with their rank on Wowhead's list, when it's cached
        (a normal search never fetches it)."""
        role = res["role"]
        info = {"known": (cls, role) in BIS.PAGES, "cached": False}
        hit = self.wowhead.cached(cls, role)
        if not hit or hit.get("error"):
            return info
        info.update(cached=True, url=hit["url"], fetched=hit["fetched"])
        rank = {}
        for rows in hit["ranked"].values():
            for r in rows:
                rank.setdefault(r["item"], r["rank"])
        for sname, got in hit["sets"].items():
            for iid in got.values():
                rank.setdefault(iid, "BiS")
        rows = res["ranked"] + res["biggest"] + [r for sl in res["slots"]
                                                 for r in sl["best_value"] + sl["biggest"]]
        for r in rows:
            if r["item"]["id"] in rank:
                r["bis_rank"] = rank[r["item"]["id"]]
        return info

    def bis(self, slug: str, role: str | None, over: dict, refresh: bool = False) -> dict:
        """Wowhead's BiS lists for this spec, checked against what you have: for
        each slot, the list's pick and its ranked options, which you own, what
        each is worth to you and how to get it."""
        raw, char, res = self._find(slug, role, over, False)
        best = res.pop("_gear")
        pool = res.pop("_pool", None) or []
        role = res["role"]
        try:
            wh = self.wowhead.get(char.cls, role, refresh)
        except BIS.BisError as e:
            raise ValueError(str(e))
        best_char = replace(char, gear={k: v for k, v in best.items() if v is not None})
        weights = res["weights"]
        s = self._settings(over)
        ids = sorted({r["item"] for rows in wh["ranked"].values() for r in rows} |
                     {i for got in wh["sets"].values() for i in got.values()})
        # what we already know: upgrade rows, worn gear, bags & bank
        known = {}
        for r in res["ranked"] + res["biggest"] + [r for sl in res["slots"]
                                                   for r in sl["best_value"] + sl["biggest"]]:
            known.setdefault(r["item"]["id"], r)
        have = {}
        for it in list(char.gear.values()) + pool:
            if it is not None:
                have.setdefault(it.id, it.where or "equipped")
        api = self.api if self.has_keys else None
        self._step("Reading Wowhead's BiS items ...")
        if api is not None:
            self.cache.fill(api, ids)
        raw_items = self.cache.get_many(ids)
        market = U.Market(self.profiteer)
        market.restrict(char.faction, char.ruleset)
        set_ids = sorted({i for got in wh["sets"].values() for i in got.values()} - set(have))
        tradeable = [i for i in set_ids if ((raw_items.get(i) or {}).get("preview_item") or
                                           raw_items.get(i) or {}).get("binding", {}).get("type")
                     not in ("ON_ACQUIRE", "QUEST")]
        market.prefetch(tradeable[:U.FP_MAX_ITEMS])
        finder = U.SourceFinder(self.fdb, best_char, market, s)
        sd = self.simdata

        hidden = self.hidden_items()

        def info(iid: int, slot: str) -> dict:
            row = self.fdb.item(iid) or []
            d = raw_items.get(iid)
            item = None
            if d is not None and "_error" not in d:
                item = U.forever_stats(G.parse_item(d, iid))
            elif sd is not None and W.base_stats(sd, iid) is not None:
                item = G.Item(id=iid, name=row[0] if row and row[0] else "",
                              quality=U.QUALITY.get(row[1], "") if row else "",
                              stats=W.base_stats(sd, iid))
            whi = (wh.get("items") or {}).get(str(iid))
            if item is None and whi:
                # new items only Wowhead knows yet: its own stats
                item = G.Item(id=iid, name=whi["name"], quality=whi["quality"],
                              kind=G.INV.get(whi.get("inv"), ""), req_level=whi.get("req") or 0,
                              stats=dict(whi["stats"]))
            if item is not None and not item.name and whi:
                item.name = whi["name"]
            if item is not None and not item.quality and whi:
                item.quality = whi["quality"]
            name = (item.name if item and item.name else
                    (row[0] if row and row[0] else (whi or {}).get("name") or f"Item {iid}"))
            out = {"id": iid, "name": name,
                   "quality": (item.quality if item and item.quality else
                               (U.QUALITY.get(row[1], "") if row else "")),
                   "have": have.get(iid), "usable": U.usable(self.fdb, char, iid, min_quality=0),
                   "hidden": iid in hidden}
            if item is not None:
                item.kind = item.kind or G.INV.get(row[6] if len(row) > 6 else None, "")
                item.level = item.level or (row[3] if len(row) > 3 and row[3] else 0)
                out["item"] = item.as_dict()
                cur = best_char.gear.get(slot)
                if cur is not None and cur.id == iid:
                    out["gain"] = 0.0
                else:
                    g, _, rep, _ = U._gain(best_char, item, weights, slot)
                    if math.isfinite(g):
                        out["gain"] = round(g, 1)
                    else:
                        # unique and already worn, or an off hand beside a two-hander
                        out["gain"], out["blocked"] = None, "can't wear it with your current gear"
            k = known.get(iid)
            if k is not None:
                out["hours"], out["source"] = k["hours"], k["sources"][0]
                out["ah"] = next((x for x in k["sources"] if x["type"] == "ah"), None)
            elif not out["have"]:
                srcs = finder.find(iid, market.listings([iid]).get(iid))
                if srcs:
                    out["source"] = srcs[0].as_dict()
                    out["hours"] = out["source"]["hours"]       # None for raids
                    ah = next((x for x in srcs if x.type == "ah"), None)
                    out["ah"] = ah.as_dict() if ah else None
            if (wh.get("sources") or {}).get(str(iid)) and (
                    not out.get("source") or "unknown" in (out["source"].get("where") or "").lower()):
                out["wh_source"] = wh["sources"][str(iid)]
            wh_txt = (wh.get("sources") or {}).get(str(iid)) or ""
            if wh_txt.strip().upper() == "TBC":
                # Wowhead lists it, but it isn't obtainable yet
                out["wh_kind"], out["wh_source"], out["hours"] = "tbc", wh_txt, None
            elif any(f" in {r}" in wh_txt or wh_txt == r for r in RAID_NAMES):
                out["wh_kind"] = "raid"
                if not out.get("source") or not out["source"].get("raid"):
                    out["wh_source"] = wh_txt
                    if out.get("source", {}).get("type") != "ah":
                        out["hours"] = None
            return out

        slots = []
        for sl in G.SLOTS:
            group = next((g for g, rows in wh["ranked"].items()
                          if sl in rows[0]["slots"]), None)
            picks = {name: info(got[sl], sl) for name, got in wh["sets"].items() if sl in got}
            opts = [{"rank": r["rank"], **info(r["item"], sl)}
                    for r in (wh["ranked"].get(group) or [])]
            cur = best_char.gear.get(sl)
            slots.append({"slot": sl, "slot_name": G.SLOT_NAMES[sl], "group": group,
                          "current": cur.as_dict() if cur else None,
                          "picks": picks, "options": opts})
        icons = self.icons({o["id"] for x in slots for o in list(x["picks"].values()) + x["options"]}
                           | {x["current"]["id"] for x in slots if x["current"]})
        for iid, whi in (wh.get("items") or {}).items():
            if iid not in icons and whi.get("icon"):
                icons[iid] = f"https://render.worldofwarcraft.com/classic-us/icons/56/{whi['icon']}.jpg"
        U.tag_reps(slots, self.fdb, char)
        return {"url": wh["url"], "title": wh["title"], "fetched": wh["fetched"],
                "role": role, "role_label": res["role_label"], "sets": list(wh["sets"]),
                "slots": slots, "icons": icons, "prices": market.available}

    WEAPON_KINDS = {"ONE_HAND", "MAIN_HAND_ONLY", "TWO_HAND", "OFF_HAND", "OFF_HAND_WEAPON"}

    def compare_weapons(self, slug: str, role: str | None, over: dict,
                        metric: str | None, upgrades: int = 8) -> dict:
        """Every weapon setup from what you wear, your bags and bank, and the best
        weapon upgrades, simmed in WoWSims with the rest of your gear unchanged."""
        raw, char, res = self._find(slug, role, over, False)
        info = res["sim_info"]
        res.pop("_gear", None)
        # everything you own, including anything the best set left out after a sim
        pool = (res.pop("_pool", None) or []) + self._owned.get(slug, [])
        if not info["available"]:
            raise ValueError("Download WoWSims first (button on the page, or "
                             "python -m gearfinder data --sim).")
        if info["reason"]:
            raise ValueError(info["reason"])
        sd, spec = self.simdata, info["spec"]
        metric = W.default_metric(spec, metric or self.cfg.extra.get("tank_metric"))
        iters = int(self.cfg.extra.get("sim_iterations") or 5000)
        weights = res["weights"]
        base = self._base_for(slug, spec, metric, char)
        based_on = "the gear your last full sim picked"
        if base is None:
            base = {sl: it for sl, it in char.gear.items() if it is not None}
            based_on = "what you're wearing"

        options, skipped, seen = [], [], set()

        def add(item: dict, spec_, problem, origin: str, score: float, extra=None):
            key = f"{origin}:{item['id']}:{(spec_ or {}).get('enchant', 0)}:{(spec_ or {}).get('randomSuffix', 0)}"
            dedupe = (item["id"], (spec_ or {}).get("enchant", 0), (spec_ or {}).get("randomSuffix", 0))
            if dedupe in seen:
                return
            seen.add(dedupe)
            if problem or spec_ is None:
                skipped.append({"item": item, "reason": problem or "not in WoWSims"})
                return
            options.append({"key": key, "item": item, "spec": spec_, "score": score,
                            "origin": origin, **(extra or {})})

        def wscore(it):
            sl = "OFF_HAND" if it.kind in W.OFF_KINDS else "MAIN_HAND"
            return G.score(it.stats, weights, sl)

        mine = [it for sl, it in char.gear.items() if sl in ("MAIN_HAND", "OFF_HAND") and it]
        mine += [it for sl, it in base.items() if sl in ("MAIN_HAND", "OFF_HAND") and it]
        mine += [it for it in pool if it.kind in self.WEAPON_KINDS]
        for it in mine:
            sp, prob = W.spec_of_item(sd, it)
            add(it.as_dict(), sp, prob, it.where or "equipped", wscore(it))
        rows, ids = [], set()
        for r in sorted(U.all_rows(res), key=lambda r: -r["gain"]):
            if r["slot"] in ("MAIN_HAND", "OFF_HAND") and r["item"]["id"] not in ids \
                    and not r.get("have"):
                ids.add(r["item"]["id"])
                rows.append(r)
        # the best few upgrades, and every weapon you pinned
        for r in rows[:upgrades] + [r for r in rows[upgrades:] if r.get("pinned")]:
            sp, prob = W.item_spec(sd, r["item"]["id"], r["item"]["name"])
            add({**r["item"], "where": "upgrade"}, sp, prob, "upgrade", r.get("score") or 0,
                {"carry": True, "hours": r["hours"],
                 "source": r["sources"][0] if r["sources"] else None,
                 "ah": next((x for x in r["sources"] if x["type"] == "ah"), None)})

        self._step("Comparing weapons in WoWSims ...")
        simmer = W.Simmer(sd, spec, raw, iters, base, metric)
        try:
            out = W.compare_weapons(simmer, options,
                                    {sl: it.kind for sl, it in base.items() if it},
                                    char.cls_id in G.DUAL_WIELD,
                                    int(self.cfg.extra.get("weapon_sets") or 40),
                                    progress=lambda d, n: self._step(
                                        "Comparing weapons in WoWSims ...", d, n))
        finally:
            simmer.close()
        by_key = {o["key"]: {k: v for k, v in o.items() if k not in ("spec",)} for o in options}
        cur = (base.get("MAIN_HAND"), base.get("OFF_HAND"))
        for row in out["setups"]:
            row["main"] = by_key[row["main"]]
            row["off"] = by_key[row["off"]] if row["off"] else None
            row["hours"] = round(sum((x or {}).get("hours") or 0
                                     for x in (row["main"], row["off"])), 2)
            row["raid"] = any((x or {}).get("origin") == "upgrade" and (x or {}).get("hours") is None
                              for x in (row["main"], row["off"]))
        out["current"] = {"main": cur[0].as_dict() if cur[0] else None,
                          "off": cur[1].as_dict() if cur[1] else None}
        # each weapon upgrade's verdict: the best setup it's part of, against the
        # weapons you have now (setups' deltas are gains: higher is better)
        verdicts = {}
        cur_names = " + ".join(it.name for it in cur if it is not None) or "empty hands"
        cur_ids = {it.id for it in cur if it is not None}
        for row in out["setups"]:
            for part, other in ((row["main"], row["off"]), (row["off"], row["main"])):
                # upgrades, and weapons from your bags and bank (the gear sheet's
                # "equip what you own" can pick one on stat points alone)
                if not part or part.get("origin") == "equipped" or part["item"]["id"] in cur_ids:
                    continue
                iid = part["item"]["id"]
                if iid in verdicts and verdicts[iid]["delta"] >= row["delta"]:
                    continue
                verdicts[iid] = {
                    "status": "ok", "delta": row["delta"], "delta_pct": row["delta_pct"],
                    "value": row["value"], "se": out["baseline"]["se"],
                    "slot": "OFF_HAND" if part is row["off"] else "MAIN_HAND",
                    "replaces": cur_names, "source": "weapons",
                    "owned": part.get("origin") != "upgrade",
                    "with": (other or {}).get("item", {}).get("name") if other else None,
                    "per_hour": (round(row["delta"] / max(part["hours"], 0.05), 2)
                                 if part.get("hours") is not None else None)}
        self._save_verdicts(slug, spec, metric, base, verdicts)
        out["verdicts"] = verdicts
        out["skipped"] = skipped
        out["based_on"] = based_on
        out["spec_label"] = info["spec_label"]
        icons = self.icons({o["item"]["id"] for o in options} |
                           {x["item"]["id"] for x in skipped})
        out["icons"] = icons
        U.tag_reps(out, self.fdb, char)
        return out

    def save_inventory(self, slug: str, text: str) -> dict:
        if not slug:
            raise ValueError("Import a character first.")
        return self.inv.save_paste(slug, text).summary()

    def update_data(self, what: str = "all") -> dict:
        out = {}
        if what in ("all", "items"):
            self._step("Downloading ForeverDB (~25 MB) ...")
            update_fdb(self.fdb_path, log=lambda m: self._step(m))
            self._fdb = None
            out["foreverdb"] = self.fdb.build
        if what in ("all", "sim"):
            self._step("Downloading WoWSims ...")
            with self._sim_update_lock:
                out["wowsims"] = W.update(self.sim_path, log=lambda m: self._step(m))
            self._sim = None
        return out

    def install_addon(self) -> dict:
        dirs = I.find_wow_dirs(self.cfg.wow_path)
        if not dirs:
            raise ValueError("Couldn't find World of Warcraft. Set [addon] wow_path in "
                             "config.toml, or copy addon/GearFinderSync into "
                             "World of Warcraft/_<game>_/Interface/AddOns yourself.")
        return {"installed": [str(I.install_addon(d)) for d in dirs]}

    def run(self, job, *args):
        """One heavy job at a time; report progress while it runs."""
        if not self.lock.acquire(blocking=False):
            raise RuntimeError("Busy with another request, try again in a moment.")
        self.progress.update(busy=True, message="", done=0, total=0)
        self._last_step = ""
        name = getattr(job, "__name__", "job")
        what = " ".join(str(a) for a in args[:2] if isinstance(a, str) and a)
        log.info("%s %s%s", _who(), name, f" ({what})" if what else "")
        t0 = time.monotonic()
        ok = False
        try:
            out = job(*args)
            ok = True
            return out
        finally:
            log.info("%s %s %s in %.1fs", _who(), name, "done" if ok else "failed",
                     time.monotonic() - t0)
            self.progress.update(busy=False, message="", done=0, total=0)
            self.lock.release()


# developer leftovers in the item data, never in the game
_TEST_ITEM = re.compile(r"\bTEST\b|\(test\)|\[PH\]|^Deprecated|^OLD |^QA |^Monster - ")


class _Quit(Exception):
    """route() asks whoever is serving the page to close."""


def _call(fn):
    """Run one request: (status, JSON-able body)."""
    try:
        return 200, fn()
    except (ValueError, FileNotFoundError, RuntimeError) as e:
        return 400, {"error": str(e)}
    except Exception as e:  # noqa: BLE001
        log.exception("%s request failed", _who())
        return 500, {"error": f"{type(e).__name__}: {e}"}


def route(app: App, method: str, url: str, body: dict | None = None) -> tuple[int, dict]:
    """Every request the page makes, by method and URL (with its query): the web
    server and the desktop window both go through here. Raises _Quit for /api/quit."""
    u = urlparse(url)
    path = u.path
    if method == "GET":
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        if path == "/api/hidden":
            return _call(lambda: {"hidden": app._hidden_list()})
        if path == "/api/status":
            return _call(app.status)
        if path == "/api/progress":
            return 200, dict(app.progress)
        if path == "/api/upgrades":
            slug, role = q.pop("slug", ""), q.pop("role", "")
            refresh = q.pop("refresh", "") == "1"
            return _call(lambda: app.run(app.upgrades, slug, role, q, refresh))
        if path == "/api/sim_setup":
            return _call(lambda: app.sim_setup(q.get("spec", "")))
        if path == "/api/items":
            return _call(lambda: app.search_items(q.get("slug", ""), q.get("q", ""),
                                                  slot=q.get("slot", "")))
        if path == "/api/admin":
            return _call(app.admin_info)
        if path == "/api/talents":
            return _call(lambda: app.run(app.talents, q.get("slug", ""), q.get("role") or None))
        if path == "/api/bis":
            slug, role = q.pop("slug", ""), q.pop("role", "")
            refresh = q.pop("refresh", "") == "1"
            return _call(lambda: app.run(app.bis, slug, role or None, q, refresh))
        return 404, {"error": "not found"}
    if method != "POST":
        return 405, {"error": "not allowed"}
    body = body if isinstance(body, dict) else {}
    settings = lambda: {k: str(v) for k, v in (body.get("settings") or {}).items()}
    sim_args = lambda: (body.get("slug", ""), body.get("role") or None, settings(),
                        body.get("metric") or None)
    if path == "/api/import":
        return _call(lambda: app.run(app.import_character, body.get("name", "")))
    if path == "/api/data":
        return _call(lambda: app.run(app.update_data, body.get("what", "all")))
    if path == "/api/sim":
        return _call(lambda: app.run(app.sim, *sim_args()))
    if path == "/api/talents":
        return _call(lambda: app.run(app.save_talents, body.get("slug", ""), body.get("role") or None,
                                     str(body.get("talents") or "")))
    if path == "/api/sim_talents":
        b = body.get("builds")
        return _call(lambda: app.run(app.sim_talents, *sim_args(), b if isinstance(b, list) else []))
    if path == "/api/sim_gear":
        return _call(lambda: app.run(app.sim_gear, *sim_args(), body.get("gear")))
    if path == "/api/sim_item":
        return _call(lambda: app.run(app.sim_item, *sim_args(), int(body.get("item_id") or 0)))
    if path == "/api/enchants":
        gear = body.get("gear") if isinstance(body.get("gear"), dict) else None
        return _call(lambda: app.run(app.enchants, *sim_args(), gear))
    if path == "/api/enchant_sim":
        ch = body.get("choices")
        gear = body.get("gear") if isinstance(body.get("gear"), dict) else None
        return _call(lambda: app.run(app.sim_enchants, *sim_args(),
                                     ch if isinstance(ch, dict) else None, gear))
    if path == "/api/keys":
        return _call(lambda: app.set_keys(str(body.get("client_id") or ""),
                                          str(body.get("client_secret") or ""),
                                          str(body.get("region") or "us")))
    if path == "/api/quit":
        raise _Quit()
    if path == "/api/hide":
        raw_id = str(body.get("item_id") or "")
        iid = int(raw_id) if raw_id.isdigit() else 0
        return _call(lambda: app.set_hidden(iid, str(body.get("name") or ""),
                                            body.get("hidden", True) is not False))
    if path == "/api/spec_set":
        return _call(lambda: app.set_spec_set(str(body.get("slug") or ""), str(body.get("role") or ""),
                                              str(body.get("name") or "")))
    if path == "/api/raids_off":
        return _call(lambda: app.set_raid_off(str(body.get("name") or ""),
                                              body.get("off", True) is not False))
    if path == "/api/pin":
        raw_id = str(body.get("item_id") or "")
        return _call(lambda: app.set_pin(str(body.get("slug") or ""),
                                         int(raw_id) if raw_id.isdigit() else 0,
                                         body.get("pinned", True) is not False))
    if path == "/api/sim_plan":
        ids = [int(i) for i in body.get("item_ids") or [] if str(i).isdigit()]
        ench = body.get("enchants")
        return _call(lambda: app.run(app.sim_plan, *sim_args(), ids,
                                     ench if isinstance(ench, dict) else None))
    if path == "/api/sim_setup":
        return _call(lambda: app.save_sim_setup(body.get("spec", ""), body))
    if path == "/api/weapons":
        return _call(lambda: app.run(app.compare_weapons, *sim_args()))
    if path == "/api/inventory":
        return _call(lambda: app.save_inventory(body.get("slug", ""), body.get("text", "")))
    if path == "/api/addon":
        return _call(lambda: app.run(app.install_addon))
    uid = str(body.get("id") or "")
    if path == "/api/admin/invite":
        return _call(lambda: app.admin_invite(str(body.get("name") or ""), body.get("admin") is True))
    if path == "/api/admin/renew":
        return _call(lambda: app.admin_renew(uid))
    if path == "/api/admin/admin":
        return _call(lambda: app.admin_set_admin(uid, body.get("admin") is True))
    if path == "/api/admin/remove":
        return _call(lambda: app.admin_remove(uid))
    if path == "/api/admin/worker":
        return _call(lambda: app.admin_worker_key(str(body.get("name") or "")))
    if path == "/api/admin/worker_remove":
        return _call(lambda: app.admin_worker_remove(uid))
    if path == "/api/admin/character":
        return _call(lambda: app.admin_forget_character(str(body.get("slug") or "")))
    return 404, {"error": "not found"}


def page_html() -> str:
    return (STATIC / "upgrades.html").read_text(encoding="utf-8")


# hosted mode: requests no friend may make, and ones only the admin may
HOSTED_BLOCKED = {"/api/keys", "/api/quit", "/api/addon"}
HOSTED_ADMIN = {"/api/data", "/api/sim_setup"}


def _admin_only(path: str) -> bool:
    return path in HOSTED_ADMIN or path == "/api/admin" or path.startswith("/api/admin/")
MAX_BODY = 4 * 1024 * 1024


# Cloudflare (the shared site's tunnel) gives up on a request after 100 s with a 524.
# A request still running after LONG_WAIT seconds is answered 202 {"pending": id}, and
# the page asks GET /api/pending?id= for the answer, each ask waiting LONG_WAIT again.
LONG_WAIT = 45.0
PENDING_KEEP = 600.0          # an answer nobody came back for is dropped after this


class _Pending:
    """Requests still running past LONG_WAIT, by id."""

    def __init__(self):
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Lock()

    def start(self, fn, user: dict | None) -> dict:
        job = {"done": threading.Event(), "out": None, "err": None,
               "user": (user or {}).get("id"), "t": time.monotonic()}

        def work():
            _ctx.user = user
            try:
                job["out"] = fn()
            except BaseException as e:  # noqa: BLE001 - handed to whoever collects it
                job["err"] = e
            finally:
                _ctx.user = None
                job["t"] = time.monotonic()
                job["done"].set()
        threading.Thread(target=work, daemon=True, name="request").start()
        return job

    def park(self, job: dict) -> str:
        import secrets
        jid = secrets.token_urlsafe(12)
        with self.lock:
            now = time.monotonic()
            for k in [k for k, j in self.jobs.items()
                      if j["done"].is_set() and now - j["t"] > PENDING_KEEP]:
                del self.jobs[k]
            self.jobs[jid] = job
        return jid

    def get(self, jid: str, user: dict | None) -> dict | None:
        with self.lock:
            job = self.jobs.get(jid)
        if job is None or job["user"] != (user or {}).get("id"):
            return None
        return job

    def drop(self, jid: str) -> None:
        with self.lock:
            self.jobs.pop(jid, None)


def make_handler(app: App):
    hosted = app.users is not None
    pending = _Pending()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # our own request log is below
            log.debug("http: " + fmt, *args)

        def _client(self) -> str:
            # behind a Cloudflare tunnel every request comes from cloudflared
            return (self.headers.get("CF-Connecting-IP")
                    or (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
                    or self.client_address[0])

        def _log(self, code: int, body):
            path = self.path
            if path.startswith(H.INVITE_PATH):
                path = H.INVITE_PATH + "<invite>"          # never log invite tokens
            took = time.monotonic() - getattr(self, "_t0", time.monotonic())
            err = body.get("error") if isinstance(body, dict) else None
            quiet = path.startswith(("/api/progress", "/api/pending", "/healthz", "/api/worker/"))
            level = (logging.DEBUG if quiet and code < 400 else logging.ERROR if code >= 500
                     else logging.WARNING if code in (401, 403, 413) else logging.INFO)
            log.log(level, "%s %s %s %s -> %d %.2fs%s", _who(), self._client(), self.command,
                    path[:200], code, took, f"  ({err})" if err else "")

        def _send(self, code: int, body, ctype="application/json", headers=None):
            self._log(code, body)
            data = body if isinstance(body, bytes) else json.dumps(_finite(body)).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if hosted:
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _page(self, code: int, msg: str, headers=None):
            self._send(code, (H.SIGN_IN_PAGE % msg).encode(), "text/html; charset=utf-8", headers)

        def _foreign(self) -> bool:
            """A request this page didn't make: another website in the browser (or a
            DNS name pointed at this machine) trying to use the server."""
            port = self.server.server_address[1]
            ok = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
            host = self.headers.get("Host") or ""
            if hosted:
                public = H.public_host()
                if public and host not in ok | {public}:
                    return True
                origin = self.headers.get("Origin")
                return origin is not None and urlparse(origin).netloc != host
            if host not in ok:
                return True
            origin = self.headers.get("Origin")
            return origin is not None and origin.removeprefix("http://") not in ok

        def _cookie(self) -> str | None:
            from http.cookies import CookieError, SimpleCookie
            try:
                c = SimpleCookie(self.headers.get("Cookie") or "")
            except CookieError:
                return None
            return c[H.COOKIE].value if H.COOKIE in c else None

        def _session(self, token: str, max_age: int) -> dict:
            secure = (self.headers.get("X-Forwarded-Proto") == "https"
                      or H.public_url().startswith("https://"))
            return {"Set-Cookie": f"{H.COOKIE}={token}; Path=/; Max-Age={max_age}; HttpOnly; "
                                  f"SameSite=Lax{'; Secure' if secure else ''}"}

        def _signed_in(self) -> dict | None:
            _ctx.user = app.users.check(self._cookie())
            return _ctx.user

        def _worker(self, path: str):
            """The sim worker on another computer: a worker key, not an invite cookie."""
            auth = self.headers.get("Authorization") or ""
            worker = app.workers.check(auth[7:].strip() if auth.startswith("Bearer ") else None)
            if worker is None:
                log.warning("sim worker with a key that doesn't work, from %s", self._client())
                return self._send(401, {"error": "This worker key doesn't work."})
            try:
                n = min(int(self.headers.get("Content-Length") or 0), MAX_BODY + 1)
            except ValueError:
                n = 0
            if n > MAX_BODY:
                return self._send(413, {"error": "That's too much at once."})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                body = {}
            body = body if isinstance(body, dict) else {}
            sd = app.simdata
            if path == "/api/worker/next":
                return self._send(200, app.hub.take(worker, body, sd.version if sd else None))
            if path == "/api/worker/done":
                return self._send(200, {"ok": app.hub.finish(worker, body.get("results"))})
            return self._send(404, {"error": "not found"})

        def do_GET(self):
            self._t0 = time.monotonic()
            try:
                self._get()
            finally:
                _ctx.user = None

        def _get(self):
            path = urlparse(self.path).path
            if path == "/healthz":
                return self._send(200, b"ok", "text/plain")
            if self._foreign():
                log.warning("refused: Host %r, Origin %r (is GEARFINDER_PUBLIC_URL right?)",
                            self.headers.get("Host"), self.headers.get("Origin"))
                return self._send(403, {"error": "not allowed"})
            if hosted:
                if path.startswith(H.INVITE_PATH):
                    token = path[len(H.INVITE_PATH):]
                    who = app.users.check(token)
                    if who is None:
                        log.warning("invite link that doesn't work from %s", self._client())
                        return self._page(403, "This invite link doesn't work any more. "
                                               "Ask for a new one.")
                    log.info("%s signed in with their invite link", f"[{who['name']}]")
                    return self._send(303, b"", "text/plain",
                                      {"Location": "/", **self._session(token, 400 * 86400)})
                if path == "/signout":
                    return self._send(303, b"", "text/plain",
                                      {"Location": "/", **self._session("", 0)})
                user = self._signed_in()
                if user is None:
                    if path.startswith("/api/"):
                        return self._send(401, {"error": "Sign in with your invite link."})
                    return self._page(401, "This Gear Finder is private. Open the invite "
                                           "link you were sent to sign in.")
                if path.startswith("/api/admin") and not user["admin"]:
                    return self._send(403, {"error": "Only the site's admin can do that."})
            if path in ("/", "/index.html"):
                return self._send(200, page_html().encode(), "text/html; charset=utf-8")
            if path == "/addon.zip":
                return self._send(200, _addon_zip(), "application/zip",
                                  {"Content-Disposition": 'attachment; filename="GearFinderSync.zip"'})
            if path == "/api/pending":
                return self._collect(parse_qs(urlparse(self.path).query).get("id", [""])[-1])
            self._routed(lambda: route(app, "GET", self.path))

        def _routed(self, fn):
            """Answer fn() (a route() call) when it's done, or after LONG_WAIT seconds
            with 202 {"pending": id} while it carries on."""
            job = pending.start(fn, current_user())
            if job["done"].wait(LONG_WAIT):
                return self._finish(job)
            self._send(202, {"pending": pending.park(job)})

        def _collect(self, jid: str):
            job = pending.get(jid, current_user())
            if job is None:
                return self._send(404, {"error": "That request's answer is gone; try again."})
            if not job["done"].wait(LONG_WAIT):
                return self._send(202, {"pending": jid})
            pending.drop(jid)
            self._finish(job)

        def _finish(self, job):
            if job["err"] is not None:
                raise job["err"]
            self._send(*job["out"])

        def do_POST(self):
            self._t0 = time.monotonic()
            try:
                self._post()
            finally:
                _ctx.user = None

        def _post(self):
            # JSON only: a browser won't send that cross-site without asking us first
            if self._foreign() or not (self.headers.get("Content-Type") or "").startswith("application/json"):
                log.warning("refused: Host %r, Origin %r", self.headers.get("Host"),
                            self.headers.get("Origin"))
                return self._send(403, {"error": "not allowed"})
            path = urlparse(self.path).path
            if hosted and path.startswith("/api/worker/"):
                return self._worker(path)
            if hosted:
                user = self._signed_in()
                if user is None:
                    return self._send(401, {"error": "Sign in with your invite link."})
                if path in HOSTED_BLOCKED:
                    return self._send(403, {"error": "That isn't available on the shared site."})
                if _admin_only(path) and not user["admin"]:
                    return self._send(403, {"error": "Only the site's admin can do that."})
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n > MAX_BODY:
                return self._send(413, {"error": "That's too much at once."})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                body = {}
            try:
                self._routed(lambda: route(app, "POST", self.path, body))
            except _Quit:
                self._send(200, {"ok": True})
                # shut down from another thread: serve_forever() is waiting on this one
                threading.Thread(target=self.server.shutdown, daemon=True).start()

    return Handler


def _addon_zip() -> bytes:
    """The Gear Finder Sync addon, zipped, for friends to put in their AddOns folder."""
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(I.ADDON_DIR.rglob("*")):
            if f.is_file():
                z.write(f, f"{I.ADDON_DIR.name}/{f.relative_to(I.ADDON_DIR).as_posix()}")
    return buf.getvalue()


def _finite(x):
    """JSON the browser can read: infinities and NaN (which Python's json writes
    as bare Infinity / NaN) become null."""
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, dict):
        return {k: _finite(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_finite(v) for v in x]
    return x


def _already_running(url: str) -> bool:
    """Is a gear finder already answering at this address?"""
    import urllib.request
    try:
        with urllib.request.urlopen(url + "api/status", timeout=3) as r:
            return "foreverdb" in json.loads(r.read() or b"{}")
    except (OSError, ValueError):
        return False


def setup_logging(hosted: bool) -> None:
    """GEARFINDER_LOG=debug|info|warning|error (default: info when hosted, so `docker logs`
    shows every request; warning on your own computer)."""
    name = (os.getenv("GEARFINDER_LOG") or ("info" if hosted else "warning")).upper()
    level = getattr(logging, name, None)
    if not isinstance(level, int):
        level = logging.INFO
    h = logging.StreamHandler()
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.handlers[:] = [h]
    log.setLevel(level)
    log.propagate = False


def serve(cfg: Config, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True):
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{port}/"
    app = App(cfg)
    setup_logging(app.users is not None)
    st = app.status()
    log.info("data: %s", cfg.data_dir)
    log.info("item sources: %s", f"ForeverDB {st['foreverdb']['build']} "
             f"({st['foreverdb']['age_days']:.0f} days old)" if st["foreverdb"] else "not downloaded")
    log.info("WoWSims: %s", f"{st['wowsims']['version']} ({len(st['wowsims']['specs'])} specs)"
             if st["wowsims"] else "not installed")
    log.info("Blizzard keys: %s; AH prices: %s; characters: %d",
             f"set ({cfg.keys_from})" if app.has_keys else "MISSING",
             "Forever Profiteer" if cfg.profiteer else "off", len(st["characters"]))
    if app.users is not None:
        log.info("public URL: %s; invites: %s", H.public_url() or "NOT SET",
                 ", ".join(u["name"] + (" (admin)" if u["admin"] else "") for u in app.users.all())
                 or "none")
        open_browser = False
        print(f"Hosted mode: friends sign in with invite links ({len(app.users.all())} so far).")
        if not H.public_url():
            print("  GEARFINDER_PUBLIC_URL isn't set: any Host header is accepted, and invite "
                  "links print as localhost.")
        if not app.users.all():
            print("  No one can sign in yet: python -m gearfinder invite add YOUR_NAME --admin")
    try:
        srv = ThreadingHTTPServer((host, port), make_handler(app))
    except OSError as e:
        if _already_running(url):
            # started twice (a second click on the app): just show the one that's running
            print(f"Gear finder is already running at {url}")
            if open_browser:
                webbrowser.open(url)
            return
        raise SystemExit(f"Can't listen on {host}:{port}: {e.strerror or e}. "
                         "Something else is using that port; try --port 8766.")
    print(f"Gear finder running at {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
