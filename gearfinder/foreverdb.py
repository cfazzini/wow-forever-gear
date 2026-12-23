"""Where items come from in WoW Forever, from ForeverDB.

ForeverDB (https://github.com/foreverfraddons/forever-db, GPL-3.0) merges the
Forever client's own tables, QuestieDB's Forever data, VMaNGOS / cMaNGOS,
AllTheThings and drop rates players recorded in WoW Forever. It is the only
open data that knows Forever's new items, quests and vendors.

Its release `forever.json.gz` is ~25 MB (100 MB of JSON). `update()` downloads
it once and keeps only the tables the upgrade finder uses, in a much smaller
`slim.json.gz` that loads in well under a second.
"""
from __future__ import annotations

import gzip
import json
import time
from pathlib import Path

import requests

RELEASE_URL = ("https://github.com/foreverfraddons/forever-db/releases/download/"
               "latest/forever.json.gz")

# Tables copied as they are. Key meanings (ForeverDB README):
#   item   [name, quality, reqLevel, itemLevel, class, subclass, inventoryType,
#           icon, allowableClass, requiredSkill, requiredSkillRank,
#           allowableRaces, minFaction, minReputation]
#   npc    [name, subname, minLv, maxLv, rank 0 normal/1 elite/2 rare elite/3 boss/4 rare]
#   drop / odrop / idrop   item -> [[npc / object / container item, chance per 10000], ...]
#   rew    item -> [quest, ...]          vend  item -> [vendor npc, ...]
#   recipe spell -> {s skill line, l learnable at, m item made, re {reagent: n},
#                    t trainers, i recipe items}
#   rmade  item -> [recipe spell, ...]   world item -> min level (random world drop)
#   quest  [title, level, minLevel]      qflag quest -> letters (A/H faction, p repeatable,
#                                          u unobtainable, e event-only, c class-only)
#   qwk    quest -> [seconds players really took, runs]
#   seen   "c123" -> {item: [drops, corpses]}  (sample size behind a drop rate)
#   rarenpc npc -> {r, lv, z, n, gap (respawn hint, s)}
#   nfac   npc -> "A" / "H" / "AH"       iprice item -> [vendor buy, sell] (copper)
#   rfac   faction -> name               nyi   "i<item>" -> 1 (never implemented)
#   iset   set -> {n, items, bonus}      umap  uiMap -> [name, parent, type, ...]
#   area   areaId -> [name, ...]          dng   areaId -> [dungeon name, ...]
KEEP = ["item", "npc", "drop", "odrop", "idrop", "rew", "vend", "recipe", "rmade", "world",
        "quest", "qflag", "qwk", "seen", "rarenpc", "nfac", "iprice", "rfac", "nyi", "iset",
        "umap", "area", "dng", "meta"]


# Bump when slim() keeps something new, so a saved slim.json.gz from an older version is
# downloaded again at startup (2: Forever raid bosses placed from `ind`).
FORMAT = 2


def _first(v):
    return v[0] if isinstance(v, list) and v else None


def slim(full: dict) -> dict:
    """The tables the upgrade finder needs, trimmed."""
    out = {k: full.get(k, {}) for k in KEEP}
    out["meta"] = {k: full.get("meta", {}).get(k) for k in ("build", "hash", "sources")}
    out["meta"]["format"] = FORMAT
    # bonding only: 0 none, 1 bind on pickup, 2 on equip, 3 on use, 4 quest
    out["bond"] = {k: v[0] for k, v in full.get("iinfo", {}).items() if v}
    # quests: [races, classes, preQuestSingle, preQuestGroup, creature objectives,
    #          item objectives, zoneOrSort, requiredSkill, sourceItem, requiredMinRep]
    pad = lambda v, n: v + [None] * (n - len(v))
    out["qx"] = {k: [v[0], v[1], v[2], v[3], v[7], v[9], v[10], v[13], v[17], v[18]]
                 for k, v in ((k, pad(v, 19)) for k, v in full.get("qx", {}).items())}
    # quests an item starts (e.g. Head of Nefarian -> The Lord of Blackrock)
    qstart: dict[str, list[int]] = {}
    for it, q in full.get("start", {}).items():
        qstart.setdefault(str(q), []).append(int(it))
    out["qstart"] = qstart
    # prices players saw at vendors: item -> lowest copper (0 = paid in something else)
    vp: dict[str, int] = {}
    for _npc, items in full.get("vp", {}).items():
        for it, row in items.items():
            p = _first(row)
            if p is not None and (it not in vp or p < vp[it]):
                vp[it] = p
    out["vp"] = vp
    # where every creature / object that drops something lives:
    #   instance map id (spw) when the servers know its spawn, else the Forever raid
    #   ForeverDB puts it in (ind -> dng area), else Forever ui map (spz / spm)
    sources = ({f"c{s}" for v in full.get("drop", {}).values() for s, *_ in v} |
               {f"o{s}" for v in full.get("odrop", {}).values() for s, *_ in v})
    sources |= {f"c{n}" for v in full.get("vend", {}).values() for n in v}
    loc = {}
    for key in sources:
        w = full.get("spw", {}).get(key)
        if w:
            loc[key] = ["map", w[0][0]]
            continue
        area = next((a for a in full.get("ind", {}).get(key) or ()
                     if (_first(full.get("dng", {}).get(str(a))) in FOREVER_RAIDS)), None)
        if area is not None:
            loc[key] = ["dng", area]
            continue
        ui = full.get("spz", {}).get(key) or full.get("spm", {}).get(key)
        if ui:
            loc[key] = ["ui", int(next(iter(ui)))]
    out["loc"] = loc
    out["obj"] = {k[1:]: full.get("obj", {}).get(k[1:]) for k in sources if k[0] == "o"}
    # which side can earn each reputation: "a" / "h" / "b" (both)
    side = {k: v[0] for k, v in full.get("rfaci", {}).items() if v}
    side.update(PVP_FACTION_SIDES)
    out["fside"] = side
    # recipe spell names, to match the recipes a character knows (Blizzard gives names)
    spells = full.get("spell", {})
    out["rname"] = {k: (spells.get(k) or {}).get("n") for k in full.get("recipe", {})}
    return out


def update(path: str | Path, url: str = RELEASE_URL, log=print) -> dict:
    """Download the latest ForeverDB release and write the slim cache."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = path.with_name("forever.json.gz")
    log(f"Downloading ForeverDB ({url}) ...")
    with requests.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        tmp = raw.with_suffix(".part")
        with tmp.open("wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
        tmp.replace(raw)
    log("Trimming it to what the upgrade finder needs ...")
    with gzip.open(raw, "rt", encoding="utf-8") as f:
        full = json.load(f)
    data = slim(full)
    del full
    tmp = path.with_suffix(".part")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    tmp.replace(path)
    raw.unlink(missing_ok=True)
    log(f"ForeverDB {data['meta'].get('build')} ready: {len(data['item'])} items.")
    return data


# Vendor items paid in a currency, not gold. ForeverDB only records that they cost
# no gold, so the counts come from WoW Forever guides (Nov 2026: mmonerds.com,
# warcrafttavern.com, xboosty.com): item -> (currency item, how many).
TARNISHED_REAL = 226404
_PIX = {
    # trinkets
    272437: 125, 272438: 125, 272439: 125, 272440: 125,
    # belts, one per armor type and role
    **{i: 100 for i in (272393, 272394, 272395, 272396, 272397, 272398, 272399,
                        272401, 272402, 272403, 272404, 272405, 272410)},
    # rings and cloaks
    **{i: 75 for i in (272406, 272407, 272408, 272409, 272411, 272413, 272414, 272415)},
    # idols, totems and librams
    **{i: 50 for i in range(272427, 272437)},
    228175: 15, 228176: 15,          # Libram of Holy Alacrity, Totem of Thunder
}
CURRENCY_COSTS: dict[int, tuple[int, int]] = {i: (TARNISHED_REAL, n) for i, n in _PIX.items()}
# how each currency is earned, for the effort estimate and the note on the item
CURRENCIES = {
    TARNISHED_REAL: {"name": "Tarnished Undermine Real", "short": "Reals",
                     "how": "one from each boss in level 50-60 dungeons"},
}


# Battleground reputations, by side (ForeverDB marks Silverwing Sentinels as both).
PVP_FACTION_SIDES = {"509": "a", "510": "h", "729": "h", "730": "a", "889": "h", "890": "a"}

# Classic instance map ids (spw's first number). Forever's own new instances
# aren't in the server databases' spawn tables yet, so they don't show up here.
INSTANCES = {
    33: ("Shadowfang Keep", "dungeon"), 34: ("The Stockade", "dungeon"),
    36: ("The Deadmines", "dungeon"), 43: ("Wailing Caverns", "dungeon"),
    47: ("Razorfen Kraul", "dungeon"), 48: ("Blackfathom Deeps", "dungeon"),
    70: ("Uldaman", "dungeon"), 90: ("Gnomeregan", "dungeon"),
    109: ("Sunken Temple", "dungeon"), 129: ("Razorfen Downs", "dungeon"),
    189: ("Scarlet Monastery", "dungeon"), 209: ("Zul'Farrak", "dungeon"),
    229: ("Blackrock Spire", "dungeon"), 230: ("Blackrock Depths", "dungeon"),
    289: ("Scholomance", "dungeon"), 329: ("Stratholme", "dungeon"),
    349: ("Maraudon", "dungeon"), 389: ("Ragefire Chasm", "dungeon"),
    429: ("Dire Maul", "dungeon"),
    249: ("Onyxia's Lair", "raid"), 309: ("Zul'Gurub", "raid"),
    409: ("Molten Core", "raid"), 469: ("Blackwing Lair", "raid"),
    509: ("Ruins of Ahn'Qiraj", "raid"), 531: ("Temple of Ahn'Qiraj", "raid"),
    533: ("Naxxramas", "raid"),
    30: ("Alterac Valley", "battleground"), 489: ("Warsong Gulch", "battleground"),
    529: ("Arathi Basin", "battleground"),
    449: ("Champions' Hall", "pvp"), 450: ("Hall of Legends", "pvp"),
}
# WoW Forever's own raids, which the server spawn tables (and so INSTANCES) don't have
# yet. Wowhead's guides name them as item sources ("<boss> in Hyjal Summit"), and its
# icons for that loot are raid icons (e.g. inv_cape_cloth_raidwarlockhyjalc60).
FOREVER_RAIDS = {"Hyjal Summit", "The Barrow Deeps"}
RAID_NAMES = {name for name, kind in INSTANCES.values() if kind == "raid"} | FOREVER_RAIDS
CONTINENTS = {0: "Eastern Kingdoms", 1: "Kalimdor"}


class ForeverDB:
    def __init__(self, data: dict):
        self.d = data
        self._rname_index = None

    @classmethod
    def load(cls, path: str | Path) -> "ForeverDB":
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(
                f"No ForeverDB data at {path}. Run:  python -m gearfinder data")
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return cls(json.load(f))

    @property
    def format(self) -> int:
        return self.t("meta").get("format") or 1

    @property
    def build(self) -> str:
        return self.d.get("meta", {}).get("build") or "?"

    def t(self, table: str) -> dict:
        return self.d.get(table) or {}

    # -- lookups -----------------------------------------------------------
    def item(self, item_id) -> list | None:
        return self.t("item").get(str(item_id))

    def item_name(self, item_id) -> str:
        it = self.item(item_id)
        return it[0] if it else f"Item {item_id}"

    def npc(self, npc_id) -> list | None:
        return self.t("npc").get(str(npc_id))

    def npc_name(self, npc_id) -> str:
        n = self.npc(npc_id)
        return n[0] if n else f"NPC {npc_id}"

    def obj_name(self, obj_id) -> str:
        return (_first(self.t("obj").get(str(obj_id))) or f"Object {obj_id}")

    def quest(self, quest_id) -> list | None:
        return self.t("quest").get(str(quest_id))

    def bonding(self, item_id) -> int | None:
        return self.t("bond").get(str(item_id))

    def never_implemented(self, item_id) -> bool:
        return f"i{item_id}" in self.t("nyi")

    def location(self, key: str) -> tuple[str, str]:
        """("dungeon" / "raid" / "battleground" / "world" / "unknown", place name)
        for a "c123" creature or "o45" object."""
        loc = self.t("loc").get(key)
        if not loc:
            return "unknown", "location unknown"
        kind, v = loc
        if kind == "dng":
            name = _first(self.t("dng").get(str(v))) or f"instance {v}"
            return ("raid" if name in RAID_NAMES else "dungeon"), name
        if kind == "map":
            if v in INSTANCES:
                name, k = INSTANCES[v]
                return k, name
            if v in CONTINENTS:
                return "world", CONTINENTS[v]
            return "instance", f"instance map {v}"
        um = self.t("umap").get(str(v))
        return "world", (um[0] if um else f"map {v}")

    def recipe_spells_by_name(self) -> dict[str, list[str]]:
        if self._rname_index is None:
            idx: dict[str, list[str]] = {}
            for spell, name in self.t("rname").items():
                if name:
                    idx.setdefault(name.lower(), []).append(spell)
            self._rname_index = idx
        return self._rname_index

    def age_days(self) -> float | None:
        try:
            t = time.mktime(time.strptime(self.build, "%Y-%m-%d"))
        except (ValueError, TypeError):
            return None
        return (time.time() - t) / 86400
