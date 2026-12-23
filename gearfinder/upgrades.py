"""Next-best-upgrade finder.

1. Import a character from Blizzard's profile API (gear with its exact stats,
   spec, professions with known recipes, reputations, completed quests).
2. Collect candidate items from ForeverDB: equippable by the class at its
   level, with at least one known way to get them, and not far below what's
   already in the slot.
3. Score every candidate with the role's stat weights against what's in the
   slot it would replace (gain, in points).
4. Turn every way to get it into estimated *hours of effort*: drops from real
   drop rates, run lengths and loot-roll competition; quests with their
   unfinished prerequisites; vendors with price and reputation; crafting with
   materials priced from the auction house; AH listings. Gold counts as hours
   at your gold-per-hour rate.
5. Rank by gain per hour. The top of that list is "the next best item to go for".

Every assumption is a setting (config.toml [gear]) and every result carries
the reasons behind its estimate.
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, asdict, fields, replace
from pathlib import Path

from . import gear as G
from . import wowsims as W
from .foreverdb import CURRENCIES, CURRENCY_COSTS, FOREVER_RAIDS, INSTANCES, ForeverDB

PROFESSIONS = {164: "Blacksmithing", 165: "Leatherworking", 197: "Tailoring",
               202: "Engineering", 171: "Alchemy", 333: "Enchanting", 755: "Jewelcrafting",
               185: "Cooking", 129: "First Aid", 186: "Mining", 182: "Herbalism",
               393: "Skinning", 356: "Fishing"}
STANDINGS = ["Hated", "Hostile", "Unfriendly", "Neutral", "Friendly", "Honored",
             "Revered", "Exalted"]
PVP_WORDS = ("honor", "pvp", "battlemaster", "warsong", "arathor", "defilers",
             "frostwolf", "stormpike", "silverwing", "legion")
# raw reputation where each standing starts (Hated .. Exalted)
REP_FLOORS = [-42000, -6000, -3000, 0, 3000, 9000, 21000, 42000]
# reputations you can only earn inside a raid
WORLD_DROP_SOURCES = 8     # more unrated sources than this = a world drop table
PVP_FACTIONS = {"509", "510", "729", "730", "889", "890"}
RAID_FACTIONS = {910: "Temple of Ahn'Qiraj", 749: "Molten Core", 270: "Zul'Gurub"}
# Blackrock Spire is one map in the data; its upper half (UBRS, 10 players) is told
# apart by who is in it.
UBRS = "Upper Blackrock Spire"
LBRS = "Lower Blackrock Spire"
UBRS_NAMES = {"Pyroguard Emberseer", "Solakar Flamewreath", "Jed Runewatcher",
              "Goraluk Anvilcrack", "Gyth", "Warchief Rend Blackhand", "The Beast",
              "General Drakkisath", "Lord Valthalak", "Mor Grayhoof"}
UBRS_PREFIXES = ("Blackhand", "Summoned Blackhand", "Rage Talon", "Chromatic", "Rookery",
                 "Bloodaxe")


def brs_half(name: str | None) -> str:
    name = name or ""
    return UBRS if name in UBRS_NAMES or name.startswith(UBRS_PREFIXES) else LBRS


# Dire Maul's wings and Stratholme's two sides are run on their own, so loot is
# placed in the part it drops in, by who (or which chest) drops it.
DM_EAST, DM_WEST, DM_NORTH = "Dire Maul East", "Dire Maul West", "Dire Maul North"
STRAT_LIVE, STRAT_UNDEAD = "Stratholme Live", "Stratholme Undead"
PARTS = {
    "Dire Maul": [
        (DM_NORTH, {"Captain Kromcrush", "Cho'Rush the Observer", "Guard Fengus", "Guard Mol'dar",
                    "Guard Slip'kik", "King Gordok", "Stomper Kreeg", "Gordok Tribute",
                    "Fengus's Chest", "Knot Thimblejack's Cache", "Ogre Tannin Basket"},
         ("Gordok",)),
        (DM_EAST, {"Alzzin the Wildshaper", "Hydrospawn", "Lethtendris", "Pimgib", "Pusillin",
                   "Zevrim Thornhoof", "Isalien", "Ironbark Protector", "Old Ironbark",
                   "Carrion Swarmer", "Warpwood Crusher", "Warpwood Tangler", "Felvine Shard",
                   "Warpwood Pod"},
         ("Wildspawn", "Phase Lasher", "Fel Lash", "Whip Lasher", "Death Lash")),
        (DM_WEST, {"Tendris Warpwood", "Illyanna Ravenoak", "Ferra", "Magister Kalendris",
                   "Immol'thar", "Prince Tortheldrin", "Tsu'zee", "Revanchion", "Lord Hel'nurath",
                   "Falrin Treeshaper", "Residual Monstrosity", "Shen'dralar Provisioner",
                   "Warpwood Guardian", "Warpwood Stomper", "Warpwood Treant", "The Prince's Chest",
                   "A Dusty Tome"},
         ("Eldreth", "Arcane", "Mana Remnant", "Petrified", "Skeletal Highborne",
          "Rotting Highborne")),
    ],
    "Stratholme": [
        (STRAT_UNDEAD, {"Magistrate Barthilas", "Baroness Anastari", "Nerub'enkan",
                        "Maleki the Pallid", "Ramstein the Gorger", "Baron Rivendare", "Stonespine",
                        "Bile Spewer", "Venom Belcher", "Patchwork Horror", "Mangled Cadaver",
                        "Ravaged Cadaver", "Eye of Naxxramas", "Fleshflayer Ghoul",
                        "Black Guard Sentry"},
         ("Thuzadin", "Crypt ", "Skeletal ", "Rockwing", "Plague Ghoul", "Ghoul Ravener")),
        (STRAT_LIVE, {"Malor the Zealous", "Cannon Master Willey", "Archivist Galford",
                      "Grand Crusader Dathrohan", "Balnazzar", "Hearthsinger Forresten", "Skul",
                      "The Unforgiven", "Timmy the Cruel", "Jarien", "Sothos", "Sothos and Jarien's Heirlooms", "Balzaphon",
                      "Stratholme Courier", "Fras Siabi", "Postmaster Malown", "Vengeful Phantom",
                      "Ghostly Citizen", "Spectral Citizen", "Wailing Banshee", "Shrieking Banshee",
                      "Ragged Ghoul", "Malor's Strongbox", "Unfinished Painting", "Postbox Parcel",
                      "Enchanted Scarlet Thread", "Cannonball Stack", "Scourge Data",
                      "Stratholme Supply Crate", "Supply Crate"},
         ("Crimson",)),
    ],
}
# what's left over in each: the part you're most likely in
PART_DEFAULT = {"Dire Maul": None, "Stratholme": STRAT_LIVE}


def instance_part(place: str, name: str | None) -> str:
    """The wing or side of a dungeon that a mob or chest is in (the place itself
    for dungeons that are run whole)."""
    name = name or ""
    if place == "Blackrock Spire":
        return brs_half(name)
    for part, names, prefixes in PARTS.get(place, ()):
        if name in names or name.startswith(prefixes):
            return part
    return PART_DEFAULT.get(place) or place


# Dungeon elites the data has no spawn location for, placed by hand (only sure ones).
NPC_PLACES = {
    "Darkmaster Gandling": "Scholomance",
    "Ramstein the Gorger": "Stratholme", "Crimson Hammersmith": "Stratholme",
    "Ragged Ghoul": "Stratholme",
    "Watchman Doomgrip": "Blackrock Depths", "Black Guard Sentry": "Blackrock Depths",
    "Twilight's Hammer Executioner": "Blackrock Depths", "Gorosh the Dervish": "Blackrock Depths",
    "Blackbreath Crony": "Blackrock Depths",
    "Gordok Bushwacker": "Dire Maul",
    "Zul'Farrak Zombie": "Zul'Farrak", "Nekrum Gutchewer": "Zul'Farrak",
    "Sandfury Cretin": "Zul'Farrak", "Shadowpriest Sezz'ziz": "Zul'Farrak",
    "Nightmare Suppressor": "Sunken Temple", "Hakkari Bloodkeeper": "Sunken Temple",
    "Baron Aquanis": "Blackfathom Deeps", "Aku'mai Servant": "Blackfathom Deeps",
    "Deviate Moccasin": "Wailing Caverns",
    # bosses, summons and event mobs
    "Kirtonos the Herald": "Scholomance", "Death Knight Darkreaver": "Scholomance",
    "Balnazzar": "Stratholme", "Postmaster Malown": "Stratholme", "Undead Postman": "Stratholme",
    "Gizrul the Slavener": "Blackrock Spire", "Urok Enforcer": "Blackrock Spire",
    "Urok Ogre Magus": "Blackrock Spire",
    # Blackrock Depths: Ring of Law challengers and the Grim Guzzler
    **{k: "Blackrock Depths" for k in (
        "Grizzle", "Eviscerator", "Anub'shiah", "Ok'thor the Breaker", "Hedrum the Creeper",
        "Theldren", "Hurley Blackbreath", "High Priestess of Thaurissan")},
    "Lord Hel'nurath": "Dire Maul", "Xorothian Dreadsteed": "Dire Maul",
    "Eldreth Wraith": "Dire Maul",
    "Gahz'rilla": "Zul'Farrak", "Theka the Martyr Shapeshift": "Zul'Farrak",
    "Avatar of Hakkar": "Sunken Temple", "Shade of Hakkar": "Sunken Temple",
    "Atal'ai Deathwalker's Spirit": "Sunken Temple",
    "Tuten'kash": "Razorfen Downs", "Plaguemaw the Rotting": "Razorfen Downs",
    "Mutanus the Devourer": "Wailing Caverns", "Cobrahn Snake Form": "Wailing Caverns",
    "Sneed": "The Deadmines",
    "Grubbis": "Gnomeregan", "Chomper": "Gnomeregan",
    "Scorn": "Scarlet Monastery",
}
# Dungeon chests and objects with no location, placed by hand.
OBJ_PLACES = {
    "Sothos and Jarien's Heirlooms": "Stratholme",
}
DARK_KEEPER = "Dark Keeper "          # BRD's Shadowforge vault keepers

# Raid bosses and adds, battleground summons and world bosses the data has no
# spawn location for, placed by hand: name -> (kind, place). Without this, a
# boss-ranked NPC with no location is shown as "<name>'s instance (location unknown)".
NPC_INSTANCES = {
    **{k: ("raid", "Molten Core") for k in (
        "Ragnaros", "Flamewaker Elite", "Flamewaker Healer")},
    "Nefarian": ("raid", "Blackwing Lair"),
    **{k: ("raid", "Zul'Gurub") for k in (
        "High Priestess Arlokk", "Gri'lek", "Hazza'rah", "Renataki", "Wushoolay",
        "Ohgan", "Zulian Guardian")},
    "Ouro": ("raid", "Temple of Ahn'Qiraj"),
    "Hive'Regal Hunter-Killer": ("raid", "Ruins of Ahn'Qiraj"),
    **{k: ("raid", "Naxxramas") for k in (
        "Sapphiron", "Plague Slime (Blue)", "Plague Slime (Red)", "Plague Slime (Green)")},
    # Alterac Valley: summoned lords and the valley's elites (battleground drops are skipped)
    **{k: ("battleground", "Alterac Valley") for k in (
        "Lokholar the Ice Lord", "Ivus the Forest Lord", "Winterax Berserker", "Winterax Hunter",
        "Frostwolf Shredder Unit", "Stormpike Shredder Unit", "Frostwolf Outrunner",
        "Stormpike Ranger", "Frostwolf Reaver", "Seasoned Reaver", "Veteran Reaver",
        "Champion Reaver")},
    # summoned out in the open: a world boss, not an instance
    "Prince Thunderaan": ("zone", "Silithus"),
}


def npc_place(name: str | None) -> str | None:
    """The dungeon an unlocated elite is in, when we know it."""
    if not name:
        return None
    if name.startswith(DARK_KEEPER):
        return "Blackrock Depths"
    if name in UBRS_NAMES or name.startswith(UBRS_PREFIXES):
        return UBRS
    return NPC_PLACES.get(name)


def rep_requirement(fdb: ForeverDB, char, item_id) -> dict | None:
    """The reputation an item needs to buy and wear ("Requires <faction> - <standing>"):
    {"faction", "standing", "met", "you"} (you: your standing, None when you haven't met
    them), or None when it needs none."""
    it = fdb.item(item_id) or []
    fac, need = (it[12] if len(it) > 12 else None), (it[13] if len(it) > 13 else None)
    if not fac or not need or not 0 <= int(need) < len(STANDINGS):
        return None
    fac, need = int(fac), int(need)
    have = char.reps.get(fac) if char else None
    name = ((char.rep_names.get(fac) if char else None) or fdb.t("rfac").get(str(fac))
            or f"faction {fac}")
    return {"faction": name, "standing": STANDINGS[need],
            "met": have is not None and have >= need,
            "you": STANDINGS[min(have, 7)] if have is not None else None}


def tag_reps(obj, fdb: ForeverDB, char) -> None:
    """Add "req_rep" (rep_requirement) to every item dict in a page response."""
    seen: dict[int, dict | None] = {}

    def walk(x):
        if isinstance(x, dict):
            iid = x.get("id")
            if isinstance(iid, int) and "name" in x and ("kind" in x or "quality" in x):
                if iid not in seen:
                    seen[iid] = rep_requirement(fdb, char, iid)
                if seen[iid]:
                    x["req_rep"] = seen[iid]
            for v in x.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                if isinstance(v, (dict, list)):
                    walk(v)
    walk(obj)


QUALITY = {0: "POOR", 1: "COMMON", 2: "UNCOMMON", 3: "RARE", 4: "EPIC", 5: "LEGENDARY"}


# -- settings -----------------------------------------------------------------
@dataclass
class Settings:
    gold_per_hour: float = 50.0        # what an hour of your time is worth in gold
    travel_hours: float = 0.15         # getting to a vendor / the AH / a trainer
    dungeon_hours: float = 1.0         # one 5-man run, start to finish
    raid_hours: float = 3.0            # one raid night (raids lock out weekly)
    dungeon_share: float = 2.0         # ~how many in a group also want an item
    raid_share: float = 5.0
    kill_minutes: float = 1.5          # an ordinary open-world mob
    elite_kill_minutes: float = 4.0
    rare_wait_hours: float = 1.0       # finding a rare spawn up
    object_minutes: float = 10.0       # finding and opening a chest / object
    quest_hours: float = 0.75          # a quest nobody timed (ForeverDB times some)
    rep_hours_per_standing: float = 10.0
    currency_hours: float = 3.0        # vendor items paid in tokens / honor / marks
    reals_per_run: float = 5.0         # Tarnished Undermine Reals from one dungeon run
    crafter_hours: float = 0.5         # finding someone to craft it for you
    unknown_mat_hours: float = 1.0     # per material that isn't on the AH
    skill_hours_per_point: float = 0.1
    unknown_drop_chance: float = 0.03  # used when a drop rate isn't known
    world_drop_hours: float = 150.0    # random world drops: you won't plan for those
    min_gain: float = 1.0              # smallest gain (points) worth listing
    ilvl_margin: int = 8               # skip items this far below what's in the slot
    hit_rating: float = 10.0           # Forever rating per 1 % hit
    crit_rating: float = 14.0          # Forever rating per 1 % crit
    include_raids: bool = False
    include_pvp: bool = False
    solo_only: bool = False
    max_gold: float | None = None      # skip upgrades whose cheapest way costs more (gold)
    sim_weights: bool = True           # stat weights measured in WoWSims, when it can
    raids_off: str = ""                # raids not in the game yet, "|" between names

    @property
    def off(self) -> set[str]:
        return {x.strip() for x in self.raids_off.split("|") if x.strip()}

    @classmethod
    def from_config(cls, cfg, **over) -> "Settings":
        s = cls()
        # blank values (an empty form field) mean "not set": keep the config's value
        src = {**getattr(cfg, "extra", {}),
               **{k: v for k, v in over.items() if v is not None and str(v).strip() != ""}}
        for f in fields(cls):
            if f.name in src:
                v = src[f.name]
                if f.type in ("bool",) or isinstance(getattr(s, f.name), bool):
                    v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
                elif f.name == "max_gold":
                    v = float(v) if str(v).strip() not in ("", "None") else None
                else:
                    v = type(getattr(s, f.name))(v)
                setattr(s, f.name, v)
        return s


# -- character ----------------------------------------------------------------
def slugify(name: str) -> str:
    """'Fuzz Dio' / 'Fuzz-Dio' / 'fuzz dio' -> 'fuzz-dio' (Forever: first + surname)."""
    parts = name.strip().replace("-", " ").split()
    return "-".join(p.lower() for p in parts)


def fetch_character(api, slug: str) -> dict:
    """Everything the upgrade finder needs, straight from Blizzard."""
    out = {"slug": slug, "fetched": int(time.time())}
    out["profile"] = api.character(slug)
    for part in ("equipment", "specializations", "professions", "reputations",
                 "quests/completed"):
        try:
            out[part.replace("/", "_")] = api.character(slug, part)
        except Exception as e:  # noqa: BLE001 - a missing part just weakens the estimate
            out[part.replace("/", "_")] = {"error": str(e)}
    return out


@dataclass
class Character:
    slug: str
    name: str
    level: int
    cls: str
    cls_id: int
    race: str
    race_id: int
    faction: str                       # "H" / "A"
    spec: str | None
    spec_points: dict[str, int]
    gear: dict[str, G.Item]
    professions: dict[int, dict]       # skill line -> {name, skill, max, recipes (lower names)}
    reps: dict[int, int]               # faction id -> standing tier 0..7
    rep_names: dict[int, str]
    completed: set[int]
    fetched: int
    guild: str | None = None
    ruleset: str | None = None
    currency: dict[int, int] = field(default_factory=dict)   # from the addon: item id -> count

    def summary(self) -> dict:
        return {"slug": self.slug, "name": self.name, "level": self.level, "class": self.cls,
                "race": self.race, "faction": "Horde" if self.faction == "H" else "Alliance",
                "spec": self.spec, "spec_points": self.spec_points, "guild": self.guild,
                "ruleset": self.ruleset, "fetched": self.fetched,
                "professions": [{"id": k, "name": v["name"], "skill": v["skill"],
                                 "max": v["max"], "recipes": len(v["recipes"])}
                                for k, v in self.professions.items()]}


def parse_character(raw: dict) -> Character:
    p = raw["profile"]
    cls = (p.get("character_class") or {}).get("name", "")
    gear = {}
    for it in (raw.get("equipment") or {}).get("equipped_items", []):
        slot = (it.get("slot") or {}).get("type")
        if slot in G.SLOTS:
            item = G.parse_item(it)
            item.where = "equipped"
            item.enchant = next((e.get("enchantment_id") for e in it.get("enchantments") or []
                                 if (e.get("enchantment_slot") or {}).get("type") ==
                                 "PERMANENT"), 0) or 0
            gear[slot] = item
    spec, points = None, {}
    for grp in (raw.get("specializations") or {}).get("specialization_groups", []):
        if grp.get("is_active"):
            for sp in grp.get("specializations", []):
                n = (sp.get("specialization") or {}).get("name")
                points[n] = sp.get("spent_points") or 0
    if points:
        spec = max(points, key=points.get)
    profs = {}
    pr = raw.get("professions") or {}
    for x in (pr.get("primaries") or []) + (pr.get("secondaries") or []):
        pid = (x.get("profession") or {}).get("id")
        tiers = x.get("tiers") or []
        skill = max((t.get("skill_points") or 0 for t in tiers), default=x.get("skill_points") or 0)
        mx = max((t.get("max_skill_points") or 0 for t in tiers), default=0)
        recipes = {r.get("name", "").lower() for t in tiers for r in t.get("known_recipes") or []}
        profs[pid] = {"name": (x.get("profession") or {}).get("name"), "skill": skill,
                      "max": mx, "recipes": recipes}
    reps, rep_names = {}, {}
    for r in (raw.get("reputations") or {}).get("reputations", []):
        fid = (r.get("faction") or {}).get("id")
        reps[fid] = (r.get("standing") or {}).get("tier", 3)
        rep_names[fid] = (r.get("faction") or {}).get("name")
    done = {q.get("id") for q in (raw.get("quests_completed") or {}).get("quests", [])}
    fac = (p.get("faction") or {}).get("type", "")
    return Character(
        slug=raw["slug"], name=" ".join(x for x in (p.get("name"), p.get("surname")) if x),
        level=p.get("level") or 1, cls=cls, cls_id=G.CLASS_IDS.get(cls, 0),
        race=(p.get("race") or {}).get("name", ""), race_id=(p.get("race") or {}).get("id", 0),
        faction="H" if fac.upper().startswith("H") else "A",
        spec=spec, spec_points=points, gear=gear, professions=profs, reps=reps,
        rep_names=rep_names, completed=done, fetched=raw.get("fetched", 0),
        guild=(p.get("guild") or {}).get("name"), ruleset=(p.get("ruleset") or {}).get("name"))


def save_character(raw: dict, folder: str | Path) -> Path:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{raw['slug']}.json"
    path.write_text(json.dumps(raw))
    return path


def load_character(slug: str, folder: str | Path) -> dict | None:
    path = Path(folder) / f"{slug}.json"
    return json.loads(path.read_text()) if path.exists() else None


# -- item stat cache (Blizzard static data) -----------------------------------
class ItemCache:
    """Blizzard item JSON, kept in a small SQLite file: item stats don't change."""

    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
        self.conn.execute("CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, "
                          "json TEXT, ts INTEGER)")

    def get_many(self, ids) -> dict[int, dict]:
        ids = list(ids)
        out = {}
        for i in range(0, len(ids), 900):
            chunk = ids[i:i + 900]
            q = ",".join("?" * len(chunk))
            for r in self.conn.execute(f"SELECT id, json FROM items WHERE id IN ({q})", chunk):
                out[r[0]] = json.loads(r[1])
        return out

    def fill(self, api, ids, workers: int = 8, progress=None) -> int:
        have = self.get_many(ids)
        missing = [i for i in ids if i not in have]
        done = 0

        def one(i):
            try:
                return i, api.item(i)
            except Exception as e:  # noqa: BLE001
                return i, {"_error": getattr(e, "status", None) or str(e)}

        with ThreadPoolExecutor(workers) as pool:
            for i, d in pool.map(one, missing):
                if "_error" in d and d["_error"] != 404:
                    continue      # network trouble: try again next time
                self.conn.execute("INSERT OR REPLACE INTO items VALUES (?,?,?)",
                                  (i, json.dumps(d), int(time.time())))
                done += 1
                if done % 100 == 0:
                    self.conn.commit()    # keep what's fetched even if the app is closed midway
                if progress and done % 25 == 0:
                    progress(done, len(missing))
        self.conn.commit()
        return done


# -- auction house ----------------------------------------------------------------
# item id -> WoWSims' stats for it, or None. Set by the app. Blizzard's item API
# lacks many classic items in Forever's data and falls back to original Classic,
# whose stats Forever changed for some (Gift of the Elven Magi gained +135
# healing). WoWSims' item database is built for Forever, so it wins when it has
# the item. Gear you wear keeps the stats from your character profile.
SIM_STATS = None
SIM_NAME = None           # item id -> its name in WoWSims' data, or None. Set by the app.


def forever_stats(item: G.Item) -> G.Item:
    st = SIM_STATS(item.id) if SIM_STATS is not None else None
    if st:
        item.stats = dict(st)
    return item


# WoW Forever's tier tokens ("Corrupted Helm of the Warden") and the set pieces each
# is traded for: neither ForeverDB nor Blizzard's item API has the link. Made by
# tools/make_tier_tokens.py from WoWSims' item data and Wowhead's tooltips.
_TIER: dict | None = None


def tier() -> dict:
    global _TIER
    if _TIER is None:
        try:
            _TIER = json.loads((Path(__file__).parent / "tier_tokens.json").read_text("utf-8"))
        except (OSError, ValueError):
            _TIER = {}
        _TIER.setdefault("tokens", {})
        _TIER.setdefault("pieces", {})
    return _TIER


def _token_rate() -> float:
    """The average drop rate of the tokens whose rate is known."""
    known = [h["chance"] for t in tier()["tokens"].values() for h in t.get("drops") or []
             if h.get("chance")]
    return sum(known) / len(known) if known else 0.5


def tier_piece(iid) -> dict | None:
    """The tier piece's entry (set, class, token, quality, icon), if a token buys it."""
    return tier()["pieces"].get(str(iid))


def item_from(fdb: "ForeverDB", iid: int, d: dict | None) -> G.Item | None:
    """The item from Blizzard's data (d, as ItemCache keeps it). Many of Forever's own
    items aren't in Blizzard's item API (it answers 404): those are built from
    ForeverDB (name, quality, slot, item level) and WoWSims' stats. None when
    neither knows its stats."""
    if d is not None and "_error" not in d:
        return forever_stats(G.parse_item(d, iid))
    st = SIM_STATS(iid) if SIM_STATS is not None else None
    if not st:
        return None
    row = list(fdb.item(iid) or []) + [None] * 7
    name = row[0] or (SIM_NAME(iid) if SIM_NAME is not None else None) or f"Item {iid}"
    quality = row[1] if row[1] is not None else (tier_piece(iid) or {}).get("quality")
    return G.Item(id=iid, name=name, quality=QUALITY.get(quality, ""),
                  kind=G.INV.get(row[6], ""), level=row[3] or 0, req_level=row[2] or 0,
                  item_class=row[4] if row[4] is not None else -1,
                  subclass=row[5] if row[5] is not None else -1, stats=dict(st))


FP_MAX_ITEMS = 80         # upgrades priced on Forever Profiteer per search, at most
FP_MAX_EXTRA = 60         # plus materials, recipes and quest items


class Market:
    """Auction prices from Forever Profiteer's hourly data (see profiteer.py),
    asked item by item for the items that matter. Without it, AH is skipped."""

    def __init__(self, profiteer=None):
        self.profiteer = profiteer
        self.fp_markets: dict[str, dict] = {}
        self.fp: dict[int, dict[str, dict]] = {}
        self._fv: dict[int, int | None] = {}
        self._extra = 0
        self.notes: list[str] = []

    def restrict(self, faction: str, ruleset: str | None = None):
        """The houses this character can buy from: its own faction's and Blackwater,
        on its realm type."""
        self._fv.clear()
        if self.profiteer is None:
            return
        try:
            self.fp_markets = self.profiteer.markets(faction, ruleset or "")
        except Exception as e:              # prices are optional; say so and go on
            self.fp_markets = {}
            self.notes.append(f"Forever Profiteer prices unavailable: {e}")

    @property
    def available(self) -> bool:
        return bool(self.fp_markets)

    @property
    def last_scan(self) -> int | None:
        return max((m.get("snapshot_at") or 0 for m in self.fp_markets.values()),
                   default=None) or None

    def prefetch(self, item_ids, progress=None) -> None:
        """Get prices for these items (cached for an hour)."""
        if not self.fp_markets:
            return
        before = self.profiteer.errors
        self.fp.update(self.profiteer.prices(self.fp_markets, item_ids, progress))
        if self.profiteer.errors > before:
            self.notes.append(f"Forever Profiteer: {self.profiteer.errors - before} "
                              "price lookups failed")

    def _home(self) -> str | None:
        for label in ("horde", "alliance"):
            if label in self.fp_markets:
                return label
        return next(iter(self.fp_markets), None)

    def listings(self, item_ids) -> dict[int, dict]:
        """Cheapest listing of each item (exact item, no random suffix) over the
        houses. Only items already fetched (prefetch) are known."""
        out = {}
        for iid in item_ids:
            rows = [{"price": r["min"], "qty": r["qty"], "house": label,
                     "ts": r.get("ts") or r["at"], "value": r.get("value") or None,
                     "avg": r.get("avg") or None, "normal": r.get("normal") or None,
                     "sold_day": r.get("sold_day") or 0}
                    for label, r in (self.fp.get(iid) or {}).items() if r["qty"] and r["min"]]
            if rows:
                out[iid] = min(rows, key=lambda x: x["price"])
        return out

    def lookup(self, item_id: int) -> dict | None:
        """The cheapest listing of one item, fetching it if needed (recipes, quest
        items). Capped per search so a search never sends a flood of requests."""
        if item_id not in self.fp and self.fp_markets and self._extra < FP_MAX_EXTRA:
            self._extra += 1
            self.prefetch([item_id])
        return self.listings([item_id]).get(item_id)

    def value(self, item_id: int) -> int | None:
        """What a material costs: its market value on the home house, else the
        cheapest listing now."""
        if item_id in self._fv:
            return self._fv[item_id]
        fv = None
        home = self._home()
        if home:
            if item_id not in self.fp and self._extra < FP_MAX_EXTRA:
                self._extra += 1
                self.prefetch([item_id])
            fv = ((self.fp.get(item_id) or {}).get(home) or {}).get("value") or None
            if fv is None:
                fv = (self.listings([item_id]).get(item_id) or {}).get("price")
        self._fv[item_id] = fv
        return fv


# -- sources and effort ------------------------------------------------------------
@dataclass
class Source:
    type: str                  # ah / craft / vendor / quest / drop / object / container / world
    where: str
    detail: str
    hours: float
    gold: int = 0              # copper you pay
    avg: int = 0               # AH: average price over 14 days (copper)
    instance: str = ""         # drops: the dungeon or raid it drops in ("" = not in one)
    instance_kind: str = ""    # "dungeon" / "raid" when it's in one
    group: str = "solo"        # solo / group / raid / pvp
    flags: list[str] = field(default_factory=list)
    quest: int = 0             # quests: its id (for a Wowhead link)
    cost: str = ""             # vendors paid in a currency: "125 Tarnished Undermine Real"

    @property
    def raid(self) -> bool:
        """Raid content (raid drops, raid quests and reputations, world bosses): an
        option worth knowing about, but its effort can't be estimated."""
        return self.group == "raid"

    def as_dict(self) -> dict:
        d = asdict(self)
        d["hours"] = None if self.raid else round(self.hours, 2)
        d["raid"] = self.raid
        return d


def _pct(p: float) -> str:
    return f"{p * 100:.1f}%" if p >= 0.01 else f"{p * 100:.2f}%"


def _gold(c) -> str:
    """Copper as "12g 34s"."""
    if c is None:
        return "-"
    c = int(round(c))
    sign = "-" if c < 0 else ""
    c = abs(c)
    g, rem = divmod(c, 10000)
    s, cp = divmod(rem, 100)
    if g:
        return f"{sign}{g:,}g {s:02d}s" if g < 1000 else f"{sign}{g:,}g"
    return f"{sign}{s}s {cp:02d}c" if s else f"{sign}{cp}c"


class SourceFinder:
    def __init__(self, fdb: ForeverDB, char: Character, market: Market, s: Settings):
        self.fdb, self.char, self.market, self.s = fdb, char, market, s
        self._recipes_known = None
        self._resolving: set[int] = set()
        self.off = s.off                  # raids not in the game yet: nothing from them
        self._off_only: set[int] = set()  # items whose only sources are in those raids

    # gold costs count as time at your gold-per-hour rate
    def gold_hours(self, copper) -> float:
        return (copper or 0) / 10000 / max(self.s.gold_per_hour, 0.01)

    def find(self, item_id: int, ah: dict | None = None, depth: int = 0) -> list[Source]:
        if item_id in self._resolving or depth > 3:
            return []
        self._resolving.add(item_id)
        try:
            return self._find(item_id, ah, depth)
        finally:
            self._resolving.discard(item_id)

    def _find(self, item_id: int, ah: dict | None, depth: int) -> list[Source]:
        out = self._find_all(item_id, ah, depth)
        if self.off:
            kept = [x for x in out if x.instance not in self.off
                    and not any(f.startswith(OFF_FLAG) for f in x.flags)]
            if out and not kept:
                self._off_only.add(item_id)
            out = kept
        return out

    def _find_all(self, item_id: int, ah: dict | None, depth: int) -> list[Source]:
        out: list[Source] = []
        key = str(item_id)
        bop = self.fdb.bonding(item_id) == 1
        if ah and not bop:
            out.append(self._ah(ah))
        out += self._vendors(item_id)
        out += self._quests(item_id, depth)
        out += self._drops(item_id)
        out += self._objects(item_id)
        out += self._tier_tokens(item_id)
        if depth == 0:
            out += self._crafts(item_id, bop)
            out += self._containers(item_id)
        if key in self.fdb.t("world") and not out:
            out.append(Source("world", "anywhere", "random world drop (any mob of the right "
                              "level)", self.s.world_drop_hours, flags=["random world drop"]))
        if bop:
            for x in out:
                if x.type in ("drop", "object", "container"):
                    x.flags.append("binds on pickup")
        it = self.fdb.item(item_id) or []
        fac, need = (it[12] if len(it) > 12 else None), (it[13] if len(it) > 13 else None)
        if fac and need:
            # "Requires <faction> - <standing>": to buy it and to wear it
            side = self.fdb.t("fside").get(str(fac), "b")
            if side in ("a", "h") and side.upper() != self.char.faction:
                return []
            h, flag, g = self._rep_gap(int(fac), int(need))
            if g == "off":
                return []
            if str(fac) in PVP_FACTIONS:
                g = "pvp"
            name = (self.char.rep_names.get(int(fac)) or self.fdb.t("rfac").get(str(fac))
                    or f"faction {fac}")
            for x in out:
                x.hours += h
                x.flags.append(flag or f"{STANDINGS[need]} with {name}: you have it")
                if g != "solo" and x.group in ("solo", "group"):
                    x.group = g
        # a way you can plan around first; raids only when there's nothing else
        return sorted(out, key=lambda x: (x.raid, x.hours))

    # -- AH
    def _ah(self, ah: dict) -> Source:
        age_h = (time.time() - ah["ts"]) / 3600
        flags = []
        if age_h > 6:
            flags.append(f"AH data is {age_h:.0f}h old")
        detail = f"{ah['qty']} listed, cheapest {_gold(ah['price'])}"
        if ah.get("avg"):
            detail += f", average {_gold(ah['avg'])} over 14 days"
        if ah.get("sold_day"):
            sd = ah["sold_day"]
            detail += f", ~{sd:.0f} sold a day" if sd >= 1 else ", under 1 sold a day"
        usual = ah.get("normal") or ah.get("value")
        if usual and usual < ah["price"] * 0.8:
            flags.append(f"listed above its usual {_gold(usual)}: worth waiting for")
        return Source("ah", f"{ah['house'].title()} auction house", detail,
                      self.s.travel_hours + self.gold_hours(ah["price"]), gold=ah["price"],
                      avg=ah.get("avg") or 0, flags=flags)

    # -- vendors
    def _vendors(self, item_id: int) -> list[Source]:
        npcs = self.fdb.t("vend").get(str(item_id)) or []
        if not npcs:
            return []
        mine = self.char.faction
        usable = [n for n in npcs if mine in (self.fdb.t("nfac").get(str(n)) or "AH")]
        if not usable:
            return []
        seen = self.fdb.t("vp").get(str(item_id))
        listed = (self.fdb.t("iprice").get(str(item_id)) or [None])[0]
        price = seen if seen is not None else (listed or 0)
        hours = self.s.travel_hours + self.gold_hours(price)
        flags, group = [], "solo"
        if seen is None and not listed:
            # nobody has recorded a price: usually tokens, marks or a rep currency
            hours += self.s.currency_hours
            flags.append("price not recorded (likely tokens or a currency); effort is a guess")
        names = [self.fdb.npc_name(n) for n in usable[:3]]
        kinds = {self.fdb.location(f"c{n}")[0] for n in usable}
        if seen == 0:
            hours += self.s.currency_hours
            flags.append("paid in tokens / honor / marks, not gold")
        subs = " ".join(((self.fdb.npc(n) or [None, None])[1] or "").lower() for n in usable)
        if kinds & {"battleground", "pvp"} or any(w in subs for w in PVP_WORDS):
            group = "pvp"
            flags.append("PvP reward")
        where = ", ".join(names) + (f" +{len(usable) - 3} more" if len(usable) > 3 else "")
        cur = CURRENCY_COSTS.get(item_id)
        if cur and not price:
            # a currency we know the price in: effort is the dungeon runs to earn it
            cid, n = cur
            c = CURRENCIES[cid]
            have = self.char.currency.get(cid)            # None: the addon hasn't counted them
            left = max(0, n - (have or 0))
            runs = left / max(self.s.reals_per_run, 0.1)
            hours = self.s.travel_hours + runs * self.s.dungeon_hours
            flags = [f for f in flags if "price not recorded" not in f and "paid in tokens" not in f]
            rr = f"about {runs:.0f} dungeon run{'s' if round(runs) != 1 else ''} at ~{self.s.reals_per_run:g} a run"
            if have is None:
                flags.append(f"{c['name']}: {c['how']}; {n} is {rr}. The Gear Finder Sync addon "
                             "counts the ones you have")
            elif left == 0:
                flags.append(f"you have {have} {c['name']}s: enough to buy it")
            else:
                flags.append(f"{c['name']}: {c['how']}; you have {have}, so {left} more is {rr}")
            cost = f"{n} {c['short']}" + (f" (you have {have})" if have is not None else "")
            return [Source("vendor", where, f"sold for {n} {c['name']}", hours, group=group,
                           flags=flags, cost=cost)]
        price_txt = _gold(price) if price else "no gold price"
        return [Source("vendor", where, f"sold for {price_txt}", hours, gold=price or 0,
                       group=group, flags=flags)]

    # -- quests
    def _prereqs_left(self, q: int, seen: set) -> list[int]:
        """Earlier quests in the chain you haven't done, nearest first."""
        if q in seen or len(seen) > 15:
            return []
        seen.add(q)
        x = self.fdb.t("qx").get(str(q))
        if not x:
            return []
        out = []
        single, group = x[2] or [], x[3] or []
        single = [single] if isinstance(single, int) else single
        group = [group] if isinstance(group, int) else group
        open_single = [p for p in single if p not in self.char.completed]
        if single and len(open_single) == len(single):   # need any one of them
            out += [open_single[0]] + self._prereqs_left(open_single[0], seen)
        for p in group:                                   # need all of them
            if p not in self.char.completed:
                out += [p] + self._prereqs_left(p, seen)
        return out

    def _quest_place(self, q: int) -> tuple[str, str | None]:
        """("dungeon"/"raid"/"world", instance name) for where a quest's work is."""
        x = self.fdb.t("qx").get(str(q)) or []
        zone = x[6] if len(x) > 6 else None
        targets = [obj[0] if isinstance(obj, list) else obj
                   for obj in (x[4] if len(x) > 4 and x[4] else [])]
        def part(place):
            # Dire Maul's wings, Stratholme's sides, upper or lower Blackrock Spire:
            # whichever the quest's targets are in
            for npc in targets:
                n = self.fdb.npc(npc)
                if n and n[0]:
                    return instance_part(place, n[0])
            return place
        if isinstance(zone, int) and zone > 0 and str(zone) in self.fdb.t("dng"):
            name = self.fdb.t("dng")[str(zone)][0]
            raid = any(name == n for n, k in INSTANCES.values() if k == "raid")
            return ("raid", name) if raid else ("dungeon", part(name))
        for npc in targets:
            kind, place = self.fdb.location(f"c{npc}")
            if kind in ("dungeon", "raid"):
                return kind, part(place) if kind == "dungeon" else place
        return "world", None

    def _rep_gap(self, faction: int, need_tier: int) -> tuple[float, str | None, str]:
        """(hours, flag, group) to reach a standing with a faction."""
        have = self.char.reps.get(faction)
        name = (self.char.rep_names.get(faction) or self.fdb.t("rfac").get(str(faction))
                or f"faction {faction}")
        group = "raid" if faction in RAID_FACTIONS else "solo"
        if RAID_FACTIONS.get(faction) in self.off:
            group = "off"                 # only earned in a raid that isn't in the game
        where = f" (earned in {RAID_FACTIONS[faction]})" if faction in RAID_FACTIONS else ""
        if have is None:
            have = 0 if faction in RAID_FACTIONS else 3
            if have < need_tier:
                return ((need_tier - have) * self.s.rep_hours_per_standing,
                        f"needs {STANDINGS[need_tier]} with {name}{where}; you haven't met "
                        f"them", group)
        if have < need_tier:
            return ((need_tier - have) * self.s.rep_hours_per_standing,
                    f"needs {STANDINGS[need_tier]} with {name}{where} "
                    f"(you're {STANDINGS[min(have, 7)]})", group)
        return 0.0, None, "solo"

    def _needs_item(self, iid: int, depth: int, why: str) -> tuple[float, str, str, int]:
        """(hours, flag, group, gold) to get an item a quest needs."""
        ah = self.market.lookup(iid)
        ways = self.find(iid, ah, depth + 1)
        name = self.fdb.item_name(iid)
        if not ways and iid in self._off_only:
            return 0.0, f"{OFF_FLAG} {name}", "off", 0
        if not ways:
            return self.s.quest_hours, f"{why} {name} (source unknown)", "solo", 0
        w = ways[0]
        return w.hours, f"{why} {name}: {w.type}, {w.where}", w.group, w.gold

    def _quests(self, item_id: int, depth: int = 0) -> list[Source]:
        out = []
        for q in self.fdb.t("rew").get(str(item_id)) or []:
            flags_s = self.fdb.t("qflag").get(str(q)) or ""
            if "u" in flags_s:
                continue
            other = "A" if self.char.faction == "H" else "H"
            if other in flags_s and self.char.faction not in flags_s:
                continue
            if q in self.char.completed and "p" not in flags_s:
                continue
            x = (self.fdb.t("qx").get(str(q)) or []) + [None] * 10
            classes = x[1]
            if classes and not G.class_allowed(self.char.cls_id, classes):
                continue
            qrow = (self.fdb.quest(q) or [None]) + [None, None]
            title, qlvl, minlvl = qrow[:3]
            title = title or f"a quest the data has no name for (#{q})"
            if minlvl and minlvl > self.char.level:
                continue
            skill = x[7]
            if skill and isinstance(skill, list) and skill[0]:
                mine = self.char.professions.get(skill[0])
                if not mine or mine["skill"] < (skill[1] if len(skill) > 1 else 0):
                    continue
            timed = self.fdb.t("qwk").get(str(q))
            hours = (timed[0] / 3600) if timed else self.s.quest_hours
            gold = 0
            chain = self._prereqs_left(q, set())
            pre = len(chain)
            hours += pre * self.s.quest_hours
            flags, groups = [], {"solo"}
            if pre:
                flags.append(f"{pre} earlier quest{'s' if pre > 1 else ''} in the chain first")
            if "e" in flags_s:
                flags.append("only during a world event")
                hours += 24 * 7
            kind, place = self._quest_place(q)
            if kind == "raid" and place in self.off:
                continue                  # its work is in a raid that isn't in the game
            inside = (place or "", kind) if kind in ("dungeon", "raid") else ("", "")
            if kind == "dungeon":
                hours += self.s.dungeon_hours
                groups.add("group")
                flags.append(f"work is in {place}")
            elif kind == "raid":
                hours += self.s.raid_hours
                groups.add("raid")
                flags.append(f"work is in {place} (raid)")
            rep = x[9]
            if rep and isinstance(rep, list) and len(rep) > 1 and rep[0]:
                tier = next((i for i, lo in reversed(list(enumerate(REP_FLOORS)))
                             if rep[1] >= lo), 3)
                h, flag, g = self._rep_gap(int(rep[0]), tier)
                hours += h
                groups.add(g)
                if flag:
                    flags.append(flag)
            # items the quest (and the earlier ones in its chain) need: what starts
            # them, and what you hand in
            needed, have = [], set()
            for qq in [q] + chain[:6]:
                xx = (self.fdb.t("qx").get(str(qq)) or []) + [None] * 10
                starters = [xx[8]] if xx[8] else []
                starters += [i for i in self.fdb.t("qstart").get(str(qq), [])
                             if i not in starters]
                for i in starters[:1]:
                    if i not in have:
                        needed.append((i, "starts with"))
                        have.add(i)
                for obj in (xx[5] or [])[:4]:
                    iid = obj[0] if isinstance(obj, list) else obj
                    if iid and iid not in have:
                        needed.append((iid, "needs"))
                        have.add(iid)
                if qq != q:
                    kind2, place2 = self._quest_place(qq)
                    if kind2 == "raid" and place2 in self.off:
                        groups.add("off")
                    if kind2 in ("dungeon", "raid"):
                        hours += self.s.dungeon_hours if kind2 == "dungeon" else self.s.raid_hours
                        groups.add("group" if kind2 == "dungeon" else "raid")
                        flags.append(f"an earlier quest's work is in {place2}")
            for iid, why in needed:
                h, flag, g, cost = self._needs_item(int(iid), depth, why)
                hours += h
                gold += cost
                groups.add(g)
                flags.append(flag)
            if "off" in groups:
                continue                  # needs something only a raid that's off has
            group = next(g for g in ("raid", "pvp", "group", "solo") if g in groups)
            where = title + (f" (level {qlvl})" if qlvl else "")
            out.append(Source("quest", where, "quest reward", hours, gold=gold, group=group,
                              flags=flags, quest=q, instance=inside[0], instance_kind=inside[1]))
        return out

    # -- drops
    def _sample(self, key: str, item_id: int) -> str | None:
        s = (self.fdb.t("seen").get(key) or {}).get(str(item_id))
        if s and s[1] < 30:
            return f"rate from only {s[1]} kills"
        return None

    def _drops(self, item_id: int) -> list[Source]:
        rows = self.fdb.t("drop").get(str(item_id)) or []
        sellers = set(self.fdb.t("vend").get(str(item_id)) or [])
        # an NPC "dropping" what it sells is the server data's vendor stock, not loot
        rows = [r for r in rows if not (r[0] in sellers and not (len(r) > 1 and r[1]))]
        by_instance: dict[tuple[str, str], list] = {}
        out = []
        unknown = [r for r in rows if not (len(r) > 1 and r[1])]
        if len(unknown) > WORLD_DROP_SOURCES:
            # a long list of mobs with no rate = a shared (world drop) loot table
            rows = [r for r in rows if len(r) > 1 and r[1]]
            out.append(Source("world", "many mobs",
                              f"random drop from {len(unknown)} kinds of mobs, e.g. "
                              f"{', '.join(self.fdb.npc_name(r[0]) for r in unknown[:3])}",
                              self.s.world_drop_hours, flags=["random world drop"]))
        for row in rows:
            npc, chance = row[0], row[1] if len(row) > 1 else 0
            n = self.fdb.npc(npc)
            if not n:
                continue
            fac = self.fdb.t("nfac").get(str(npc)) or ""
            if self.char.faction in fac and len(fac) == 1:
                continue            # friendly to you: you can't kill it
            kind, place = self.fdb.location(f"c{npc}")
            if not n[0] and kind == "unknown" and npc_place(n[0]) is None:
                # no name, no rank, no location: new content the data only has an id
                # for (Forever's Hyjal Summit raid, for one). Nothing to go on, so no
                # made-up "kill it in five minutes" estimate.
                continue
            p = chance / 10000 if chance else 0.0
            if kind == "unknown" and n[0] in NPC_INSTANCES:
                kind, place = NPC_INSTANCES[n[0]]
            if kind == "unknown" and npc_place(n[0]):
                kind, place = "dungeon", npc_place(n[0])
            if kind == "dungeon":
                place = instance_part(place, n[0])
            if kind == "unknown" and len(n) > 4 and n[4] in (1, 3):
                # named elites nobody has a spawn for are nearly always instance bosses
                kind = "raid" if n[4] == 3 else "dungeon"
                place = f"{n[0]}'s instance (location unknown)"
            if kind in ("dungeon", "raid", "instance"):
                by_instance.setdefault((kind, place), []).append((npc, p, n))
                continue
            if kind == "battleground":
                continue
            rank = n[4] if len(n) > 4 else 0
            flags = []
            if not p:
                p = self.s.unknown_drop_chance
                flags.append("drop rate unknown (assumed "
                             f"{_pct(self.s.unknown_drop_chance)})")
            note = self._sample(f"c{npc}", item_id)
            if note:
                flags.append(note)
            group = "solo"
            if rank == 3:          # world boss
                per = self.s.raid_hours
                group = "raid"
                flags.append("world boss")
            elif rank in (2, 4):   # rare spawn
                rare = self.fdb.t("rarenpc").get(str(npc)) or {}
                gap = rare.get("gap")
                per = max(self.s.rare_wait_hours, (gap or 0) / 3600 / 2)
                flags.append("rare spawn")
            elif rank == 1:
                per = self.s.elite_kill_minutes / 60
                if (n[2] or 0) >= self.char.level:
                    group = "group"
                    flags.append("elite: bring a friend")
            else:
                per = self.s.kill_minutes / 60
            if kind == "unknown":
                flags.append("location unknown")
            lv = f", level {n[2]}" if n[2] else ""
            out.append(Source("drop", f"{n[0]} ({place}{lv})", f"{_pct(p)} drop chance",
                              per / p, group=group, flags=flags))
        for (kind, place), mobs in by_instance.items():
            known = [p for _, p, _ in mobs if p]
            flags = []
            if known:
                p_run = 1 - math.prod(1 - p for p in known)
            else:
                p_run = self.s.unknown_drop_chance
                flags.append(f"drop rate unknown (assumed {_pct(p_run)})")
            p_run = min(p_run, 1.0)
            mobs.sort(key=lambda m: -m[1])
            # new raids: some creatures only have an id in the data, no name yet
            shown = [m[2][0] for m in mobs if m[2][0]][:3]
            if shown:
                names = ", ".join(shown) + (
                    f" +{len(mobs) - len(shown)} more" if len(mobs) > len(shown) else "")
            else:
                names = ("a creature with no name in the data yet" if len(mobs) == 1
                         else f"{len(mobs)} creatures with no name in the data yet")
            for npc, _, _ in mobs[:1]:
                note = self._sample(f"c{npc}", item_id)
                if note:
                    flags.append(note)
            if kind == "raid":
                per, share, group = self.s.raid_hours, self.s.raid_share, "raid"
            else:
                per, share, group = self.s.dungeon_hours, self.s.dungeon_share, "group"
                runs = share / p_run
                flags.append(f"~{runs:.0f} run{'s' if runs >= 1.5 else ''} "
                             f"(sharing loot with ~{share:g})")
            out.append(Source("drop", f"{place}: {names}", f"{_pct(p_run)} per run",
                              per * share / p_run, group=group, flags=flags,
                              instance="" if "location unknown" in place else place,
                              instance_kind="raid" if kind == "raid" else "dungeon"))
        return out

    def _tier_tokens(self, item_id: int) -> list[Source]:
        """A tier piece: the token that drops for it, traded in for the piece."""
        piece = tier_piece(item_id)
        tok = tier()["tokens"].get(str((piece or {}).get("token")))
        if (not tok or piece.get("cls") != self.char.cls_id
                or self.char.cls_id not in (tok.get("classes") or [])):
            return []
        name = tok["name"]
        trade = f"tier token: trade in {name} for it (or another set's {tok['slot'].lower()} piece)"
        # Forever's own drop data first, then Wowhead's (it knows Forever's new raids)
        out = [x for x in self._drops(piece["token"]) if x.instance]
        if not out:
            for h in tok.get("drops") or []:
                p = h.get("chance") or 0.0
                flags = []
                if not p:
                    # no rate seen yet: about what the other tokens drop at
                    p = _token_rate()
                    flags.append(f"drop rate unknown (assumed {_pct(p)}, like the other tokens)")
                raid = h.get("kind") == "raid"
                per, share = ((self.s.raid_hours, self.s.raid_share) if raid
                              else (self.s.dungeon_hours, self.s.dungeon_share))
                out.append(Source("drop", f"{h['place']}: {h['boss']}", f"{_pct(p)} per run",
                                  per * share / p, group="raid" if raid else "group",
                                  flags=flags, instance=h["place"],
                                  instance_kind="raid" if raid else "dungeon"))
        for x in out:
            x.where = f"{x.where} (token: {name})"
            x.detail = f"{x.detail} for {name}"
            x.flags = [trade, "the token binds on pickup"] + x.flags
        return out

    def _objects(self, item_id: int) -> list[Source]:
        out = []
        for row in self.fdb.t("odrop").get(str(item_id)) or []:
            obj, chance = row[0], row[1] if len(row) > 1 else 0
            kind, place = self.fdb.location(f"o{obj}")
            if kind == "unknown" and self.fdb.obj_name(obj) in OBJ_PLACES:
                kind, place = "dungeon", OBJ_PLACES[self.fdb.obj_name(obj)]
            if kind == "dungeon":
                place = instance_part(place, self.fdb.obj_name(obj))
            p = chance / 10000 if chance else self.s.unknown_drop_chance
            flags = [] if chance else ["open rate unknown"]
            if kind == "dungeon":
                per, group = self.s.dungeon_hours * self.s.dungeon_share, "group"
            elif kind == "raid":
                per, group = self.s.raid_hours * self.s.raid_share, "raid"
            else:
                per, group = self.s.object_minutes / 60, "solo"
            out.append(Source("object", f"{self.fdb.obj_name(obj)} ({place})",
                              f"{_pct(p)} per open", per / p, group=group, flags=flags,
                              instance=place if kind in ("dungeon", "raid") else "",
                              instance_kind=kind if kind in ("dungeon", "raid") else ""))
        return out

    def _containers(self, item_id: int) -> list[Source]:
        out = []
        for row in self.fdb.t("idrop").get(str(item_id)) or []:
            box, chance = row[0], row[1] if len(row) > 1 else 0
            p = chance / 10000 if chance else self.s.unknown_drop_chance
            ways = self.find(box, None, depth=1)
            if not ways:
                continue
            w = ways[0]
            out.append(Source("container", f"{self.fdb.item_name(box)} via {w.where}",
                              f"{_pct(p)} from each {self.fdb.item_name(box)}", w.hours / p,
                              gold=int(w.gold / p), group=w.group, flags=w.flags,
                              instance=w.instance, instance_kind=w.instance_kind))
        return out

    # -- crafting
    def _known_spells(self) -> set[str]:
        if self._recipes_known is None:
            idx = self.fdb.recipe_spells_by_name()
            self._recipes_known = {sp for prof in self.char.professions.values()
                                   for name in prof["recipes"] for sp in idx.get(name, [])}
        return self._recipes_known

    def _mats(self, reagents: dict) -> tuple[int, list[str], float, set[str]]:
        """(copper for what's on the AH / at vendors, notes on the rest,
        hours to get the rest, groups those need)."""
        total, notes, hours, groups = 0, [], 0.0, set()
        for rid, n in reagents.items():
            rid = int(rid)
            v = self.market.value(rid)
            if v is None:
                vend = self.fdb.t("vend").get(str(rid))
                ip = self.fdb.t("iprice").get(str(rid))
                v = ip[0] if vend and ip else None
            if v is not None:
                total += v * n
                continue
            ways = self.find(rid, None, depth=2)
            name = self.fdb.item_name(rid)
            if ways:
                w = ways[0]
                hours += w.hours * n
                groups.add(w.group)
                notes.append(f"{n}x {name} not on the AH: {w.type}, {w.where}")
            else:
                hours += self.s.unknown_mat_hours * n
                notes.append(f"{n}x {name}: not on the AH, source unknown")
        return total, notes, hours, groups

    def _crafts(self, item_id: int, bop: bool) -> list[Source]:
        out = []
        for spell in self.fdb.t("rmade").get(str(item_id)) or []:
            r = self.fdb.t("recipe").get(str(spell))
            if not r:
                continue
            line, learn = r.get("s"), r.get("l") or 0
            prof_name = PROFESSIONS.get(line, f"profession {line}")
            cost, notes, mat_hours, mat_groups = self._mats(r.get("re") or {})
            hours = self.gold_hours(cost) + mat_hours + 0.1
            flags = list(notes)
            mine = self.char.professions.get(line)
            if mine and str(spell) in self._known_spells():
                where = f"craft it ({prof_name}, you know it)"
            elif mine:
                where = f"craft it ({prof_name}, recipe not learned)"
                if mine["skill"] < learn:
                    gap = learn - mine["skill"]
                    hours += gap * self.s.skill_hours_per_point
                    flags.append(f"needs {prof_name} {learn} (you have {mine['skill']})")
                teach = r.get("i") or []
                if teach:
                    ways = []
                    for rec in teach:
                        ah = self.market.lookup(rec)
                        ways += self.find(rec, ah, depth=1)
                    if ways:
                        w = min(ways, key=lambda x: x.hours)
                        hours += w.hours
                        flags.append(f"recipe {self.fdb.item_name(teach[0])}: {w.type} "
                                     f"- {w.where}")
                        cost += w.gold
                    else:
                        hours += self.s.quest_hours
                        flags.append(f"recipe {self.fdb.item_name(teach[0])}: source unknown")
                else:
                    hours += self.s.travel_hours
                    flags.append("learn it from a trainer")
            else:
                if bop:
                    continue        # someone else can't make it for you
                where = f"have a {prof_name.lower()} crafter make it"
                hours += self.s.crafter_hours
            detail = f"materials ~{_gold(cost)}" if cost else "materials"
            group = next(g for g in ("raid", "pvp", "group", "solo") if g in mat_groups | {"solo"})
            out.append(Source("craft", where, detail, hours, gold=cost, group=group,
                              flags=flags))
        return out


# -- the finder -------------------------------------------------------------------
@dataclass
class Candidate:
    item: G.Item
    slot: str
    gain: float
    base: float
    replaces: str | None
    sources: list[Source]
    note: str = ""
    sets: dict | None = None        # set bonuses it turns on or off (G.set_change)

    @property
    def hours(self) -> float:
        return self.sources[0].hours if self.sources else math.inf

    @property
    def raid_only(self) -> bool:
        return bool(self.sources) and self.sources[0].raid

    @property
    def efficiency(self) -> float:
        # raid-only items have no effort to divide by: they rank after the rest
        return 0.0 if self.raid_only else self.gain / max(self.hours, 0.05)

    def as_dict(self, weights) -> dict:
        return {"item": self.item.as_dict(), "slot": self.slot,
                "slot_name": G.SLOT_NAMES.get(self.slot, self.slot),
                "gain": round(self.gain, 1),
                "gain_pct": round(100 * self.gain / self.base, 1) if self.base >= 5 else None,
                "replaces": self.replaces,
                "hours": None if self.raid_only or not self.sources else round(self.hours, 2),
                "raid": self.raid_only,
                "efficiency": round(self.efficiency, 2), "note": self.note,
                **({"sets": self.sets} if self.sets else {}),
                "sources": [s.as_dict() for s in self.sources[:6]],
                "score": round(G.score(self.item.stats, weights, self.slot), 1)}


def _dungeon(src: Source) -> bool:
    """A drop (or chest) in a known 5-man dungeon or UBRS: not raids."""
    return src.type != "quest" and _inside(src) and src.instance_kind == "dungeon"


def _inside(src: Source) -> bool:
    """A source in a known dungeon or raid (its loot, or a quest whose work is there)."""
    return (src.instance_kind in ("dungeon", "raid") and bool(src.instance)
            and not src.instance.startswith("instance map") and src.hours > 0)


OFF_FLAG = "only from a raid that's off:"


# players a raid is run with (Classic sizes; anything else is just "raid")
RAID_SIZES = {"Zul'Gurub": "20-man", "Ruins of Ahn'Qiraj": "20-man", "Molten Core": "40-man",
              "Onyxia's Lair": "40-man", "Blackwing Lair": "40-man",
              "Temple of Ahn'Qiraj": "40-man", "Naxxramas": "40-man"}


def all_places() -> list[tuple[str, str]]:
    """(kind, name) of every dungeon (wings and halves as they're run) and raid."""
    out = []
    for name, kind in INSTANCES.values():
        if kind == "dungeon":
            parts = ([LBRS, UBRS] if name == "Blackrock Spire"
                     else [p for p, _, _ in PARTS.get(name, ())] or [name])
            out += [("dungeon", p) for p in parts]
        elif kind == "raid":
            out.append(("raid", name))
    out += [("raid", n) for n in FOREVER_RAIDS]
    return sorted(set(out), key=lambda x: (x[0] == "raid", x[1]))


def instance_loot(entries, s: Settings) -> list[dict]:
    """Every dungeon and raid with upgrades in it, and all of them: its loot (with
    the chance per run, loot shared with the group) and the quests whose work is
    there. Dungeons first by the points a run is expected to bring, then raids."""
    by: dict[tuple[str, str], dict[int, dict]] = {}
    for item, slot, gain, src, cheapest in entries:
        if not _inside(src):
            continue
        kind = src.instance_kind
        d = by.setdefault((kind, src.instance), {})
        per = s.raid_hours if kind == "raid" else s.dungeon_hours
        quest = src.type == "quest"
        q = None if quest else min(1.0, per / src.hours)
        had = d.get(item.id)
        # loot over a quest (it's what a run brings), then the better chance
        if had and (had["q"] is not None and (q is None or had["q"] >= q)):
            continue
        if had and had["q"] is None and q is None:
            continue
        d[item.id] = {"item": item, "slot": slot, "gain": gain, "q": q, "src": src,
                      "cheapest": cheapest}
    out = []
    for (kind, name), items in by.items():
        rows = sorted(items.values(), key=lambda r: -r["gain"])
        ev, miss_all, slots = 0.0, 1.0, {}
        for r in rows:
            g = _slot_group(r["slot"])
            slots.setdefault(g, 1.0)
            if r["q"] is None:
                continue
            ev += r["gain"] * r["q"] * slots[g]   # only when nothing bigger for it dropped
            slots[g] *= 1 - r["q"]
            miss_all *= 1 - r["q"]
        loot = [r for r in rows if r["q"] is not None]
        per = s.raid_hours if kind == "raid" else s.dungeon_hours
        boss = lambda src: src.where.split(": ", 1)[1] if ": " in src.where else src.where
        out.append({
            "name": name, "kind": kind,
            "size": (RAID_SIZES.get(name, "raid") if kind == "raid"
                     else "10-man" if name == UBRS else "5-man"),
            "ev": round(ev, 2), "per_hour": round(ev / per, 2),
            "p_any": round(1 - miss_all, 3) if loot else 0.0,
            "count": len(rows), "slots": len(slots), "quests": len(rows) - len(loot),
            "best_gain": round(rows[0]["gain"], 1),
            "items": [{
                "item": r["item"].as_dict(), "slot": r["slot"],
                "slot_name": G.SLOT_NAMES.get(r["slot"], r["slot"]),
                "gain": round(r["gain"], 1), "type": r["src"].type, "detail": r["src"].detail,
                "chance": round(r["q"], 4) if r["q"] is not None else None,
                "runs": round(1 / r["q"], 1) if r["q"] else None,
                "boss": r["src"].where if r["src"].type == "quest" else boss(r["src"]),
                "quest": r["src"].quest or None,
                "hours": None if r["src"].raid else round(r["src"].hours, 2),
                "cheaper": ({"type": r["cheapest"].type, "where": r["cheapest"].where,
                             "hours": round(r["cheapest"].hours, 2), "gold": r["cheapest"].gold}
                            if r["cheapest"] and r["cheapest"].instance != name
                            and not r["cheapest"].raid
                            and r["cheapest"].hours < r["src"].hours else None),
            } for r in rows],
        })
    out.sort(key=lambda d: (d["kind"] == "raid", -d["ev"], -d["best_gain"]))
    return out


def _slot_group(slot: str) -> str:
    return "FINGER" if slot.startswith("FINGER") else "TRINKET" if slot.startswith("TRINKET") else slot


def dungeon_plan(entries, s: Settings, top: int = 10) -> list[dict]:
    """Rank dungeons by the upgrade points one run is expected to bring.

    Each entry's chance per run is what its effort estimate already assumes (drop
    rate shared with the group). Upgrades for the same slot don't add up: the
    bigger one counts first and a smaller one only when the bigger one doesn't drop.
    """
    by: dict[str, dict[int, tuple]] = {}
    for item, slot, gain, src, cheapest in entries:
        q = min(1.0, s.dungeon_hours / src.hours)
        d = by.setdefault(src.instance, {})
        if item.id not in d or d[item.id][3] < q:
            d[item.id] = (item, slot, gain, q, src, cheapest)
    out = []
    for name, items in by.items():
        rows = sorted(items.values(), key=lambda r: -r[2])
        ev, miss_all, slots = 0.0, 1.0, {}
        for item, slot, gain, q, src, cheapest in rows:
            g = _slot_group(slot)
            miss = slots.get(g, 1.0)          # chance nothing bigger for this slot dropped
            ev += gain * q * miss
            slots[g] = miss * (1 - q)
            miss_all *= 1 - q
        boss = lambda src: src.where.split(": ", 1)[1] if ": " in src.where else src.where
        out.append({
            "name": name, "size": "10-man" if name == UBRS else "5-man",
            "ev": round(ev, 2), "per_hour": round(ev / s.dungeon_hours, 2),
            "p_any": round(1 - miss_all, 3), "count": len(rows), "slots": len(slots),
            "best_gain": round(rows[0][2], 1),
            "items": [{
                "item": item.as_dict(), "slot": slot, "slot_name": G.SLOT_NAMES.get(slot, slot),
                "gain": round(gain, 1), "chance": round(q, 4), "boss": boss(src),
                "type": src.type, "detail": src.detail,
                "runs": round(1 / q, 1) if q else None,
                "cheaper": ({"type": cheapest.type, "where": cheapest.where,
                             "hours": round(cheapest.hours, 2), "gold": cheapest.gold}
                            if cheapest and cheapest.instance != name and not cheapest.raid
                            and cheapest.hours < src.hours else None),
            } for item, slot, gain, q, src, cheapest in rows[:12]],
        })
    out.sort(key=lambda d: -d["ev"])
    return out[:top]


def _allowed(src: Source, s: Settings) -> bool:
    if src.group == "raid" and not s.include_raids:
        return False
    if src.group == "pvp" and not s.include_pvp:
        return False
    if s.solo_only and src.group != "solo":
        return False
    if s.max_gold is not None and src.gold > s.max_gold * 10000:
        return False
    return True


def usable(fdb: ForeverDB, char: Character, iid: int, min_quality: int = 2) -> bool:
    """Can this character wear the item (class, armor/weapon skill, level, race,
    profession)?"""
    row = fdb.item(iid)
    if not row or len(row) < 7:
        return False
    name, quality, req, ilvl, icls, sub, inv = row[:7]
    piece = tier_piece(iid)
    if piece:
        if piece.get("cls") != char.cls_id:
            return False
        quality = quality if quality is not None else piece.get("quality")
    if (quality or 0) < min_quality or (req or 0) > char.level or inv not in G.INV:
        return False
    if not G.can_use(char.cls_id, icls, sub):
        return False
    if len(row) > 8 and not G.class_allowed(char.cls_id, row[8]):
        return False
    race_bit = 1 << (char.race_id - 1) if char.race_id else 0
    if len(row) > 11 and race_bit and row[11] not in (None, -1, 0) and row[11] > 0 \
            and not row[11] & race_bit:
        return False
    if len(row) > 9 and row[9]:          # needs a profession skill to use
        mine = char.professions.get(row[9])
        if not mine or mine["skill"] < (row[10] or 0):
            return False
    return bool(G.target_slots(G.INV[inv], char.cls_id))


def candidate_ids(fdb: ForeverDB, char: Character, listed: set[int], margin: int) -> list[int]:
    """Items worth fetching stats for."""
    cur_ilvl = {}
    for slot, it in char.gear.items():
        row = fdb.item(it.id)
        cur_ilvl[slot] = (row[3] if row and row[3] else 0)
    has_source = set()
    for t in ("drop", "odrop", "idrop", "rew", "vend", "rmade"):
        has_source.update(int(k) for k in fdb.t(t))
    has_source |= listed
    pieces = tier()["pieces"]
    has_source |= {int(k) for k, p in pieces.items() if p.get("cls") == char.cls_id}
    # the other pieces of sets you're wearing: worth a look whatever their item level
    set_pieces = {i for it in char.gear.values() if it is not None for i in it.set_items}
    out = []
    race_bit = 1 << (char.race_id - 1) if char.race_id else 0
    for k, row in fdb.t("item").items():
        iid = int(k)
        if iid not in has_source or fdb.never_implemented(iid) or len(row) < 7:
            continue
        name, quality, req, ilvl, icls, sub, inv = row[:7]
        piece = pieces.get(k)
        if piece:
            if piece.get("cls") != char.cls_id:
                continue
            quality = quality if quality is not None else piece.get("quality")
        if (quality or 0) < 2 or (req or 0) > char.level or inv not in G.INV:
            continue
        if not G.can_use(char.cls_id, icls, sub):
            continue
        if len(row) > 8 and not G.class_allowed(char.cls_id, row[8]):
            continue
        if len(row) > 11 and race_bit and row[11] not in (None, -1, 0) and row[11] > 0 \
                and not row[11] & race_bit:
            continue
        if len(row) > 9 and row[9]:          # needs a profession skill to use
            mine = char.professions.get(row[9])
            if not mine or mine["skill"] < (row[10] or 0):
                continue
        slots = G.target_slots(G.INV[inv], char.cls_id)
        if not slots:
            continue
        floor = min((cur_ilvl.get(s, 0) for s in slots), default=0)
        if G.INV[inv] == "TWO_HAND":
            floor = min(cur_ilvl.get("MAIN_HAND", 0), floor)
        # (a tier piece's item level isn't in the data: always worth a look)
        if (ilvl or 0) < floor - margin and iid not in set_pieces and not piece:
            continue
        out.append(iid)
    return out


def _after(gear: dict, item: G.Item, slot: str) -> dict:
    """The gear with `item` put in `slot`, the way _item_gain() puts it there."""
    g = dict(gear)
    if item.kind == "TWO_HAND" and slot in ("MAIN_HAND", "OFF_HAND"):
        g["MAIN_HAND"], g["OFF_HAND"] = item, None
    elif slot in ("FINGER_1", "FINGER_2", "TRINKET_1", "TRINKET_2"):
        g[slot] = item          # set_info() passes the weaker slot of the pair
    else:
        g[slot] = item
    return g


def set_info(char: Character, item: G.Item, slot: str, weights) -> dict | None:
    """How wearing `item` in `slot` turns set bonuses on or off (G.set_change)."""
    if not item.set_id and not any(it is not None and it.set_id for it in char.gear.values()):
        return None
    slot = _weaker(char, item, slot, weights)
    return G.set_change(char.gear, _after(char.gear, item, slot), weights)


def _weaker(char: Character, item: G.Item, slot: str, weights) -> str:
    """For a ring or trinket: the slot of the pair it would replace (the weaker one)."""
    if slot not in ("FINGER_1", "FINGER_2", "TRINKET_1", "TRINKET_2"):
        return slot
    pair = ("FINGER_1", "FINGER_2") if slot.startswith("FINGER") else ("TRINKET_1", "TRINKET_2")
    sc = lambda sl: G.score(char.gear[sl].stats, weights, sl) if char.gear.get(sl) else 0.0  # noqa: E731
    return pair[0] if sc(pair[0]) <= sc(pair[1]) else pair[1]


def _gain(char: Character, item: G.Item, weights, slot: str) -> tuple[float, float, str | None,
                                                                         str]:
    """(gain, score of what it replaces, what it replaces, note), counting set bonuses
    it turns on or off."""
    gain, base, rep_, note = _item_gain(char, item, weights, slot)
    if math.isfinite(gain):
        ch = set_info(char, item, slot, weights)
        if ch:
            gain += ch["score"]
    return gain, base, rep_, note


def _item_gain(char: Character, item: G.Item, weights, slot: str) -> tuple[float, float,
                                                                              str | None, str]:
    """(gain, score of what it replaces, what it replaces, note): the item alone."""
    sc = lambda it, sl: G.score(it.stats, weights, sl) if it else 0.0
    gear = char.gear
    new = sc(item, slot)
    if slot in ("MAIN_HAND", "OFF_HAND"):
        mh, oh = gear.get("MAIN_HAND"), gear.get("OFF_HAND")
        mh_2h = bool(mh and mh.kind == "TWO_HAND")
        if item.kind == "TWO_HAND":
            base = sc(mh, "MAIN_HAND") + sc(oh, "OFF_HAND")
            names = " + ".join(x.name for x in (mh, oh) if x) or None
            return new - base, base, names, "replaces main and off hand" if oh else ""
        if slot == "OFF_HAND":
            if mh_2h:
                return -math.inf, 0, None, ""
            base = sc(oh, "OFF_HAND")
            return new - base, base, oh.name if oh else None, ""
        base = sc(mh, "MAIN_HAND")
        note = "your off hand slot stays empty unless you add one" if mh_2h else ""
        return new - base, base, mh.name if mh else None, note
    if slot in ("FINGER_1", "FINGER_2", "TRINKET_1", "TRINKET_2"):
        pair = ("FINGER_1", "FINGER_2") if slot.startswith("FINGER") else ("TRINKET_1",
                                                                             "TRINKET_2")
        a, b = gear.get(pair[0]), gear.get(pair[1])
        if any(x and x.id == item.id for x in (a, b)):
            return -math.inf, 0, None, ""       # already wearing one (most are unique)
        sa, sb = sc(a, pair[0]), sc(b, pair[1])
        weaker, ws = (a, sa) if sa <= sb else (b, sb)
        return new - ws, ws, weaker.name if weaker else None, ""
    cur = gear.get(slot)
    if cur and cur.id == item.id:
        return -math.inf, 0, None, ""
    base = sc(cur, slot)
    return new - base, base, cur.name if cur else None, ""


# -- gear you already own ----------------------------------------------------------
def owned_items(fdb: ForeverDB, char: Character, owned, cache: ItemCache, api=None,
                sd=None) -> tuple[list[G.Item], list[str]]:
    """Bag and bank gear (inventory.OwnedItem) as scored Items, keeping what this
    character can wear. Random-suffix stats come from WoWSims' item data."""
    notes: list[str] = []
    ids = sorted({o.item_id for o in owned})
    if api is not None and ids:
        cache.fill(api, ids)
    raw = cache.get_many(ids)
    out = []
    for o in owned:
        if not usable(fdb, char, o.item_id, min_quality=0):
            continue
        d = raw.get(o.item_id)
        row = fdb.item(o.item_id) or []
        if d is None or "_error" in d:
            base = W.base_stats(sd, o.item_id) if sd is not None else None
            if base is None:
                notes.append(f"{o.name or o.item_id}: no item data from Blizzard or WoWSims; left out")
                continue
            it = G.Item(id=o.item_id, name=row[0] if row else str(o.item_id),
                        quality=QUALITY.get(row[1], "") if row else "",
                        item_class=row[4] if len(row) > 4 else -1,
                        subclass=row[5] if len(row) > 5 else -1,
                        req_level=row[2] or 0 if len(row) > 2 else 0, stats=base)
            if (sd.items.get(str(o.item_id)) or {}).get("e"):
                it.effects.append("Has an equip/use effect (not in Blizzard's data; not scored)")
            notes.append(f"{o.name or it.name}: stats from WoWSims' data (Blizzard has none for it)")
        else:
            it = forever_stats(G.parse_item(d, o.item_id))
        it.level = it.level or (row[3] if len(row) > 3 and row[3] else 0)
        it.kind = it.kind or G.INV.get(row[6] if len(row) > 6 else None, "")
        it.enchant, it.bonus, it.where = o.enchant, (o.bonus or None), o.where
        if o.name:
            it.name = o.name
        if sd is not None:
            sid = W.suffix_id(sd, o.item_id, o.name, o.bonus)
            if sid:
                for k, v in W.suffix_stats(sd, o.item_id, sid).items():
                    it.stats[k] = it.stats.get(k, 0) + v
            elif (sd.items.get(str(o.item_id)) or {}).get("s"):
                notes.append(f"{it.name}: its random suffix is unknown, so only base stats count")
        out.append(it)
    return out, notes


def addon_gear(fdb: ForeverDB, char: Character, equipped: dict, cache: ItemCache, api=None,
               sd=None) -> tuple[dict[str, G.Item], list[str]]:
    """What the Gear Finder Sync addon saw you wearing ({slot: OwnedItem}), as
    {slot: Item}, with enchants and random suffixes."""
    order = [(sl, o) for sl, o in equipped.items() if o is not None]
    items, notes = owned_items(fdb, char, [o for _, o in order], cache, api, sd)
    by_id: dict[int, list[G.Item]] = {}
    for it in items:
        by_id.setdefault(it.id, []).append(it)
    gear = {}
    for sl, o in order:
        got = by_id.get(o.item_id)
        if got:
            it = got.pop(0)
            it.where = "equipped"
            gear[sl] = it
    return gear, notes


def swap_pool(owned: list[G.Item], worn: dict, now: dict) -> list[G.Item]:
    """Bag and bank gear once `now` (an equipment set) is the gear you count as worn:
    the set's pieces leave the pool, and what you really wear that isn't in the set
    joins it."""
    from collections import Counter
    # set pieces you aren't wearing are in your bags or bank: take them out of the pool
    taken = (Counter(it.id for it in now.values() if it is not None)
             - Counter(it.id for it in worn.values() if it is not None))
    pool = []
    for it in owned:
        if taken[it.id] > 0:
            taken[it.id] -= 1
            continue
        pool.append(it)
    in_set = Counter(it.id for it in now.values() if it is not None)
    for it in worn.values():
        if it is None:
            continue
        if in_set[it.id] > 0:
            in_set[it.id] -= 1
        else:
            pool.append(it)
    return pool


def best_set(char: Character, pool: list[G.Item], weights) -> dict[str, G.Item | None]:
    """The highest-scoring gear among what's worn and `pool` (bags, bank). Ties
    keep what's worn. Rings and trinkets aren't doubled up (most are unique)."""
    def key(it, sl):
        return (round(G.score(it.stats, weights, sl), 3), it.where == "equipped")

    worn = [it for it in char.gear.values()]
    by_kind: dict[str, list[G.Item]] = {}
    for it in worn + pool:
        by_kind.setdefault(it.kind, []).append(it)
    gear: dict[str, G.Item | None] = {}
    for sl in G.SLOTS:
        if sl in ("FINGER_1", "FINGER_2", "TRINKET_1", "TRINKET_2", "MAIN_HAND", "OFF_HAND"):
            continue
        opts = by_kind.get(sl, [])
        gear[sl] = max(opts, key=lambda x: key(x, sl)) if opts else char.gear.get(sl)
    for kind, pair in (("FINGER", ("FINGER_1", "FINGER_2")),
                       ("TRINKET", ("TRINKET_1", "TRINKET_2"))):
        chosen: list[G.Item] = []
        for it in sorted(by_kind.get(kind, []), key=lambda x: key(x, pair[0]), reverse=True):
            if any(c.id == it.id for c in chosen):
                continue
            chosen.append(it)
            if len(chosen) == 2:
                break
        # keep each chosen piece in the slot it's already in
        slots = dict.fromkeys(pair)
        for it in chosen:
            for sl in pair:
                if char.gear.get(sl) is it:
                    slots[sl] = it
        for it in chosen:
            if not any(v is it for v in slots.values()):
                free = next(sl for sl in pair if slots[sl] is None)
                slots[free] = it
        gear.update(slots)
    dw = char.cls_id in G.DUAL_WIELD
    mains = by_kind.get("ONE_HAND", []) + by_kind.get("MAIN_HAND_ONLY", [])
    offs = by_kind.get("OFF_HAND", []) + (by_kind.get("OFF_HAND_WEAPON", []) +
                                          by_kind.get("ONE_HAND", []) if dw else [])
    two = by_kind.get("TWO_HAND", [])
    best2 = max(two, key=lambda x: key(x, "MAIN_HAND")) if two else None
    bm = max(mains, key=lambda x: key(x, "MAIN_HAND")) if mains else None
    rest = [o for o in offs if o is not bm]
    bo = max(rest, key=lambda x: key(x, "OFF_HAND")) if rest else None
    pair_score = ((key(bm, "MAIN_HAND")[0] if bm else 0) + (key(bo, "OFF_HAND")[0] if bo else 0),
                  bool(bm and bm.where == "equipped"))
    if best2 and (bm is None or key(best2, "MAIN_HAND") > pair_score):
        gear["MAIN_HAND"], gear["OFF_HAND"] = best2, None
    else:
        gear["MAIN_HAND"], gear["OFF_HAND"] = bm, bo
    return _with_sets(gear, worn + pool, weights, char.cls_id)


def _with_sets(gear: dict, items: list[G.Item], weights, cls_id: int) -> dict:
    """best_set() picks each slot on its own; a set bonus can make a weaker piece
    worth keeping (or wearing). Swap set pieces in, one slot at a time, while the
    whole set of gear scores higher with its bonuses counted. Weapons stay as picked."""
    pieces = [it for it in items if it.set_id and it.set_bonuses]
    if not pieces:
        return gear

    def total(g):
        return (sum(G.score(it.stats, weights, sl) for sl, it in g.items() if it is not None)
                + G.set_score(g, weights))
    best, best_t = dict(gear), total(gear)
    for _ in range(4):
        improved = False
        for it in pieces:
            for sl in G.target_slots(it.kind, cls_id):
                if sl in ("MAIN_HAND", "OFF_HAND") or best.get(sl) is it:
                    continue
                if any(x is it or (x is not None and x.id == it.id and it.unique)
                       for x in best.values()):
                    continue
                trial = {**best, sl: it}
                t = total(trial)
                if t > best_t + 1e-6:
                    best, best_t, improved = trial, t, True
        if not improved:
            break
    return best


def _swaps(char: Character, best: dict, weights) -> list[dict]:
    out = []
    for sl in G.SLOTS:
        new, old = best.get(sl), char.gear.get(sl)
        if new is old:
            continue
        sc = lambda it: G.score(it.stats, weights, sl) if it else 0.0  # noqa: E731
        out.append({"slot": sl, "slot_name": G.SLOT_NAMES[sl],
                    "item": ({**new.as_dict(), "score": round(sc(new), 1)} if new else None),
                    "replaces": old.name if old else None,
                    "gain": round(sc(new) - sc(old), 1)})
    return out


PIN_MAX = 30              # items you can pin to a character


def _pinned_rows(fdb: ForeverDB, char: Character, worn: Character, cache: ItemCache,
                 market: Market, finder: "SourceFinder", weights, ids: list[int],
                 owned: list[G.Item], cand_ids: set[int], api=None) -> list[dict]:
    """Items you picked yourself: scored and sourced like upgrades, but shown whatever
    the gain, the filters or whether this character can use them."""
    ids = list(dict.fromkeys(ids))[:PIN_MAX]
    if not ids:
        return []
    have = {it.id: it for it in owned}
    have.update({it.id: it for it in worn.gear.values() if it is not None})
    if api is not None:
        cache.fill(api, [i for i in ids if i not in have])
    raw = cache.get_many(ids)
    # Forever's own items Blizzard doesn't know: binding unknown, so ask the AH anyway
    tradeable = [i for i in ids if i not in have
                 and (not raw.get(i) or "_error" in raw[i]
                      or ((raw[i].get("preview_item") or raw[i]).get("binding") or {}).get("type")
                      not in ("ON_ACQUIRE", "QUEST"))]
    if tradeable and market.fp_markets:
        market.prefetch(tradeable)
    ah = market.listings(ids)
    out = []
    for iid in ids:
        row = fdb.item(iid) or []
        problems = []
        if iid in have:
            item = have[iid]
        else:
            item = item_from(fdb, iid, raw.get(iid))
            if item is None:
                item = G.Item(id=iid, name=row[0] if row and row[0] else f"Item {iid}",
                              quality=QUALITY.get(row[1], "") if len(row) > 1 else "")
                problems.append("neither Blizzard nor WoWSims has stats for it, so it can't be scored")
        item.level = item.level or (row[3] if len(row) > 3 and row[3] else 0)
        item.kind = item.kind or G.INV.get(row[6] if len(row) > 6 else None, "")
        if not usable(fdb, worn, iid, min_quality=0):
            problems.append(f"{worn.name} can't use it (class, armor or weapon skill, "
                            "level, race or profession)")
        if fdb.never_implemented(iid):
            problems.append("the game data marks it as never added to the game")
        slots = G.target_slots(item.kind, char.cls_id) or ["MAIN_HAND"]
        best = None
        for slot in slots:
            gain, base, rep, note = _gain(char, item, weights, slot)
            if best is None or gain > best[0]:
                best = (gain, base, rep, note, slot)
        gain, base, rep, note, slot = best
        if not math.isfinite(gain):
            cur = char.gear.get(slot)
            note = ("you're wearing it" if any(x is not None and x.id == iid
                                                 for x in char.gear.values())
                    else "can't wear it with your current gear")
            gain, rep = 0.0, cur.name if cur else None
        srcs = [] if iid in have else finder.find(iid, ah.get(iid))
        if not srcs and iid not in have:
            problems.append("no known way to get it in the game data")
        c = Candidate(item, slot, gain, base, rep, srcs, note,
                      set_info(char, item, slot, weights) if math.isfinite(best[0]) else None
                      ).as_dict(weights)
        c.update(pinned=True, extra=iid not in cand_ids, problems=problems,
                 have=(have[iid].where or "equipped") if iid in have else None)
        out.append(c)
    return out


def all_rows(res: dict) -> list[dict]:
    """Every upgrade row in a find_upgrades() result, pinned items and your bag and
    bank gear included."""
    return (res["ranked"] + res["biggest"] + [r for s in res["slots"]
                                              for r in s["best_value"] + s["biggest"]]
            + (res.get("pinned") or []) + (res.get("owned_gear") or []))


def _owned_rows(char: Character, owned: list[G.Item], weights) -> list[dict]:
    """Every piece you wear, or have in your bags and bank, that you could put on, as an upgrade-style row,
    better or worse than what it would replace: so it can go in a plan and be simmed.
    Pieces the best owned set already wears are left out."""
    wearing = {id(it) for it in char.gear.values() if it is not None}
    out, seen = [], set()
    for item in owned:
        if id(item) in wearing or item.id in seen:
            continue
        seen.add(item.id)
        best = None
        for slot in G.target_slots(item.kind, char.cls_id):
            gain, base, rep, note = _gain(char, item, weights, slot)
            if math.isfinite(gain) and (best is None or gain > best[0]):
                best = (gain, base, rep, note, slot)
        if best is None:
            continue                      # can't go on with this gear (unique, say)
        gain, base, rep, note, slot = best
        c = Candidate(item, slot, gain, base, rep, [], note,
                      set_info(char, item, slot, weights)).as_dict(weights)
        c.update(owned=True, extra=True, have=item.where or "equipped", hours=0, efficiency=0)
        out.append(c)
    return sorted(out, key=lambda c: -c["gain"])


def find_upgrades(fdb: ForeverDB, char: Character, cache: ItemCache, market: Market,
                  s: Settings, role: str | None = None, api=None, weight_overrides=None,
                  progress=None, owned: list[G.Item] | None = None,
                  hidden: set[int] | None = None, pinned: list[int] | None = None,
                  have: list[G.Item] | None = None) -> dict:
    """Upgrades worth going for. With `owned` (bag and bank gear), the best set
    you already own is worked out first and upgrades are measured against it.
    `hidden` items (ones you've marked as not really in the game) are never offered;
    ones you already own still count."""
    role = role or G.role_for(char.cls, char.spec)
    weights = G.weights_for(role, G.Ratings(s.hit_rating, s.crit_rating),
                            (weight_overrides or {}).get(role), cls=char.cls)
    worn_char = char
    owned = owned or []
    best_gear = best_set(char, owned, weights) if owned else None
    if best_gear is not None:
        char = replace(char, gear={k: v for k, v in best_gear.items() if v is not None})
    owned_ids = {it.id for it in owned}
    market.restrict(char.faction, char.ruleset)
    hidden = hidden or set()
    ids = [i for i in candidate_ids(fdb, char, set(), s.ilvl_margin)
           if i not in owned_ids and i not in hidden]
    if api is not None:
        cache.fill(api, ids, progress=progress)
    raw = cache.get_many(ids)
    finder = SourceFinder(fdb, char, market, s)

    unscored: set[str] = set()
    not_fetched = 0
    ups = []                        # (item, best slot result, tradeable)
    held: list[dict] = []           # upgrades held back by a set bonus they'd break
    for iid in ids:
        d = raw.get(iid)
        item = item_from(fdb, iid, d)
        if item is None:
            not_fetched += d is None
            continue
        d = d if d is not None and "_error" not in d else {}
        row = fdb.item(iid) or []
        item.level = item.level or (row[3] if len(row) > 3 and row[3] else 0)
        item.kind = item.kind or G.INV.get(row[6] if len(row) > 6 else None, "")
        best = None
        for slot in G.target_slots(item.kind, char.cls_id):
            gain, base, rep, note = _gain(char, item, weights, slot)
            if best is None or gain > best[0]:
                best = (gain, base, rep, note, slot)
        if not best or best[0] < s.min_gain:
            # an upgrade on its own that only falls short because it breaks a set bonus
            if best and math.isfinite(best[0]):
                alone = _item_gain(char, item, weights, best[4])[0]
                ch = set_info(char, item, best[4], weights)
                if alone >= s.min_gain and ch and ch["lost"]:
                    held.append({"item": item.as_dict(), "slot": best[4],
                                 "slot_name": G.SLOT_NAMES.get(best[4], best[4]),
                                 "replaces": best[2], "alone": round(alone, 1),
                                 "gain": round(best[0], 1), "sets": ch})
            continue
        bind = ((d.get("preview_item") or d).get("binding") or {}).get("type", "")
        ups.append((item, best, bind not in ("ON_ACQUIRE", "QUEST")))

    # Forever Profiteer: ask only about the biggest upgrades that can be traded
    trade = sorted((u for u in ups if u[2]), key=lambda u: -u[1][0])[:FP_MAX_ITEMS]
    if trade and market.fp_markets:
        market.prefetch([u[0].id for u in trade],
                        progress=(lambda d_, n: progress(d_, n, "Getting auction prices "
                                                          "from Forever Profiteer ..."))
                        if progress else None)
    ah = market.listings([u[0].id for u in ups])

    cands: list[Candidate] = []
    in_dungeons = []                # (item, slot, gain, dungeon source, cheapest allowed way)
    for item, best, _ in ups:
        unscored |= {k for k in item.stats if k not in weights and k not in ("DPS",)}
        found = finder.find(item.id, ah.get(item.id))
        srcs = [x for x in found if _allowed(x, s)]
        gain, base, rep, note, slot = best
        # the dungeon plan and the loot lists look at every dungeon and raid source,
        # whatever the filters say
        for x in found:
            if _inside(x):
                in_dungeons.append((item, slot, gain, x, srcs[0] if srcs else None))
        if not srcs:
            continue
        cands.append(Candidate(item, slot, gain, base, rep, srcs, note,
                               set_info(char, item, slot, weights)))

    cands.sort(key=lambda c: -c.efficiency)
    total = (sum(G.score(it.stats, weights, sl) for sl, it in char.gear.items())
             + G.set_score(char.gear, weights))
    worn_total = (sum(G.score(it.stats, weights, sl) for sl, it in worn_char.gear.items())
                  + G.set_score(worn_char.gear, weights))
    slots = []
    for sl in G.SLOTS:
        cur = char.gear.get(sl)
        mine = [c for c in cands if c.slot == sl or
                (sl in ("FINGER_1", "FINGER_2") and c.slot.startswith("FINGER") and
                 c.replaces == (cur.name if cur else None)) or
                (sl in ("TRINKET_1", "TRINKET_2") and c.slot.startswith("TRINKET") and
                 c.replaces == (cur.name if cur else None))]
        seen_ids, uniq = set(), []
        for c in mine:
            if c.item.id not in seen_ids:
                seen_ids.add(c.item.id)
                uniq.append(c)
        slots.append({
            "slot": sl, "slot_name": G.SLOT_NAMES[sl],
            "current": ({**cur.as_dict(), "score": round(G.score(cur.stats, weights, sl), 1),
                         "ilvl": (fdb.item(cur.id) or [None] * 4)[3]} if cur else None),
            "best_value": [c.as_dict(weights) for c in uniq[:3]],
            "biggest": [c.as_dict(weights) for c in sorted(uniq, key=lambda c: -c.gain)[:3]],
        })
    return {
        "character": char.summary(), "role": role, "role_label": G.ROLE_LABELS.get(role, role),
        "roles": G.ROLE_LABELS,
        "weights": {k: round(v, 3) for k, v in sorted(weights.items(), key=lambda kv: -kv[1])},
        "total_score": round(total, 1),
        "owned": {"items": len(owned), "worn_score": round(worn_total, 1),
                  "best_score": round(total, 1),
                  "swaps": (_swaps(worn_char, best_gear, weights)
                            if best_gear is not None else [])},
        "worn": {sl: {**it.as_dict(), "score": round(G.score(it.stats, weights, sl), 1)}
                 for sl, it in worn_char.gear.items()},
        "_gear": char.gear, "_pool": owned,
        "ranked": [c.as_dict(weights) for c in cands[:60]],
        "set_held": sorted(held, key=lambda h: -h["alone"])[:12],
        "biggest": [c.as_dict(weights) for c in sorted(cands, key=lambda c: -c.gain)[:20]],
        "slots": slots,
        "dungeons": dungeon_plan([e for e in in_dungeons if _dungeon(e[3])], s),
        "instances": instance_loot(in_dungeons, s),
        "places": [{"kind": k, "name": n, **({"off": True} if n in s.off else {})}
                   for k, n in all_places()],
        "owned_gear": _owned_rows(char, [it for it in worn_char.gear.values() if it is not None]
                                  + list(owned or []), weights),
        "pinned": _pinned_rows(fdb, char, worn_char, cache, market, finder, weights,
                               pinned or [], owned if have is None else have,
                               {c.item.id for c in cands}, api),
        "settings": asdict(s),
        "meta": {"candidates": len(ids), "upgrades": len(cands), "not_fetched": not_fetched,
                 "foreverdb": fdb.build, "ah_last_scan": market.last_scan,
                 "unscored_stats": sorted(unscored)},
    }
