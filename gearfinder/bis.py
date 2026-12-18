"""Best-in-slot lists from Wowhead's WoW: Forever class guides.

For specs WoWSims can't sim (healers, and others it has no setup for), these are
the next best check on stat weights. A guide page is fetched only when you ask
for that spec's list, then kept for a week, so Wowhead sees about one request
per spec per week. The page's own markup carries the item ids:

    [tab name="Phase 1 BiS"] ... [tr][td]Head[/td][td][item=280977][/td] ...
    [h3 toc="Head"] ... [tr][td]BiS[/td][td][item=280977] ([item=279031])[/td] ...
"""
from __future__ import annotations

import html
import json
import re
import time
from pathlib import Path

import requests

SITE = "https://www.wowhead.com/forever/guide/classes/"
UA = "gearfinder (personal WoW Forever upgrade finder)"
TTL = 7 * 86400

# (class, role) -> guide paths to try, in order. Wowhead's URLs differ a little by
# spec (bis-gear, bis-gear-dps ...); the first that holds a BiS table is used.
PAGES = {
    ("Druid", "caster"): ["druid/balance/bis-gear"],
    ("Druid", "feral"): ["druid/feral/bis-gear-dps", "druid/feral/bis-gear"],
    ("Druid", "tank"): ["druid/feral/bis-gear-tank", "druid/feral/bis-gear-tanking",
                        "druid/guardian/bis-gear"],
    ("Druid", "healer"): ["druid/restoration/bis-gear"],
    ("Paladin", "healer"): ["paladin/holy/bis-gear"],
    ("Paladin", "tank"): ["paladin/protection/bis-gear", "paladin/protection/bis-gear-tank"],
    ("Paladin", "melee_str"): ["paladin/retribution/bis-gear"],
    ("Shaman", "caster"): ["shaman/elemental/bis-gear"],
    ("Shaman", "melee_str"): ["shaman/enhancement/bis-gear"],
    ("Shaman", "healer"): ["shaman/restoration/bis-gear"],
    ("Priest", "caster"): ["priest/shadow/bis-gear"],
    ("Priest", "healer"): ["priest/holy/bis-gear", "priest/discipline/bis-gear"],
    ("Warrior", "melee_str"): ["warrior/fury/bis-gear", "warrior/arms/bis-gear"],
    ("Warrior", "tank"): ["warrior/protection/bis-gear"],
    ("Hunter", "hunter"): ["hunter/marksmanship/bis-gear", "hunter/beast-mastery/bis-gear",
                           "hunter/survival/bis-gear"],
    ("Rogue", "melee_agi"): ["rogue/combat/bis-gear", "rogue/assassination/bis-gear",
                             "rogue/subtlety/bis-gear"],
    ("Mage", "caster"): ["mage/frost/bis-gear", "mage/arcane/bis-gear", "mage/fire/bis-gear"],
    ("Warlock", "caster"): ["warlock/affliction/bis-gear", "warlock/destruction/bis-gear",
                            "warlock/demonology/bis-gear"],
}

# the guide's slot names -> our slots (set tables) and slot groups (ranked sections)
SET_SLOTS = {"head": "HEAD", "neck": "NECK", "shoulder": "SHOULDER", "shoulders": "SHOULDER",
             "back": "BACK", "cloak": "BACK", "chest": "CHEST", "wrist": "WRIST",
             "wrists": "WRIST", "hands": "HANDS", "gloves": "HANDS", "waist": "WAIST",
             "belt": "WAIST", "legs": "LEGS", "feet": "FEET", "boots": "FEET",
             "ring 1": "FINGER_1", "ring 2": "FINGER_2", "trinket 1": "TRINKET_1",
             "trinket 2": "TRINKET_2", "main hand": "MAIN_HAND", "main-hand": "MAIN_HAND",
             "two-hand": "MAIN_HAND", "two hand": "MAIN_HAND", "weapon": "MAIN_HAND",
             "off hand": "OFF_HAND", "off-hand": "OFF_HAND", "offhand": "OFF_HAND",
             "ranged": "RANGED", "relic": "RANGED", "idol": "RANGED", "libram": "RANGED",
             "totem": "RANGED", "wand": "RANGED"}
SECTION_SLOTS = {"head": ["HEAD"], "neck": ["NECK"], "shoulders": ["SHOULDER"],
                 "shoulder": ["SHOULDER"], "back": ["BACK"], "cloak": ["BACK"],
                 "chest": ["CHEST"], "wrists": ["WRIST"], "wrist": ["WRIST"],
                 "hands": ["HANDS"], "waist": ["WAIST"], "legs": ["LEGS"], "feet": ["FEET"],
                 "rings": ["FINGER_1", "FINGER_2"], "trinkets": ["TRINKET_1", "TRINKET_2"],
                 "1h weapons": ["MAIN_HAND"], "main hands": ["MAIN_HAND"],
                 "2h weapons": ["MAIN_HAND"], "weapons": ["MAIN_HAND"],
                 "offhands": ["OFF_HAND"], "off hands": ["OFF_HAND"], "shields": ["OFF_HAND"],
                 "idols": ["RANGED"], "librams": ["RANGED"], "totems": ["RANGED"],
                 "wands": ["RANGED"], "ranged": ["RANGED"], "ranged weapons": ["RANGED"],
                 "relics": ["RANGED"]}
RANKS = ["bis", "great", "good", "optional"]

# Wowhead's item data ("jsonequip") -> our stat names. splpwr is "damage and
# healing", spldmg damage only, splheal the healing on top: Living Crown is
# splpwr 25 + splheal 48 = +25 damage, +73 healing, as Blizzard has it.
WH_STATS = {"str": "STRENGTH", "agi": "AGILITY", "sta": "STAMINA", "int": "INTELLECT",
            "spi": "SPIRIT", "armor": "ARMOR", "armorbonus": "ARMOR",
            "manargn": "MANA_REGENERATION", "critstrkrtng": "CRIT_RATING",
            "hitrtng": "HIT_RATING", "hastertng": "HASTE_RATING", "atkpwr": "ATTACK_POWER",
            "feratkpwr": "FERAL_ATTACK_POWER", "rgdatkpwr": "RANGED_ATTACK_POWER",
            "defrtng": "DEFENSE_SKILL_RATING", "dodgertng": "DODGE_RATING",
            "parryrtng": "PARRY_RATING", "blockrtng": "BLOCK_RATING", "block": "BLOCK_VALUE",
            "splpen": "SPELL_PENETRATION", "arcres": "ARCANE_RESISTANCE",
            "firres": "FIRE_RESISTANCE", "frores": "FROST_RESISTANCE",
            "natres": "NATURE_RESISTANCE", "shares": "SHADOW_RESISTANCE",
            "healthrgn": "HEALTH_REGENERATION"}
QUALITY = {0: "POOR", 1: "COMMON", 2: "UNCOMMON", 3: "RARE", 4: "EPIC", 5: "LEGENDARY"}


def wh_stats(eq: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, name in WH_STATS.items():
        if eq.get(k):
            out[name] = out.get(name, 0) + eq[k]
    dmg = (eq.get("splpwr") or 0) + (eq.get("spldmg") or 0)
    heal = (eq.get("splpwr") or 0) + (eq.get("splheal") or 0)
    if dmg and dmg == heal:
        out["SPELL_POWER"] = dmg
    else:
        if dmg:
            out["SPELL_DAMAGE_DONE"] = dmg
        if heal:
            out["SPELL_HEALING_DONE"] = heal
    if eq.get("dps"):
        out["DPS"] = round(float(eq["dps"]), 1)
    return out


def _item_data(page: str) -> dict[str, dict]:
    """Wowhead's own data for the items on the page: name, quality, icon, stats."""
    out = {}
    for m in re.finditer(r"WH\.Gatherer\.addData\(\s*3\s*,\s*\d+\s*,\s*", page):
        try:
            obj, _ = json.JSONDecoder().raw_decode(page[m.end():])
        except ValueError:
            continue
        for iid, v in obj.items():
            if not isinstance(v, dict) or not v.get("name_enus"):
                continue
            eq = v.get("jsonequip") or {}
            out[str(iid)] = {"name": v["name_enus"], "quality": QUALITY.get(v.get("quality"), ""),
                             "icon": v.get("icon") or "", "stats": wh_stats(eq),
                             "inv": eq.get("slotbak"), "req": eq.get("reqlevel") or 0}
    return out


class BisError(Exception):
    pass


def _markup(page: str) -> str:
    """The guide text: Wowhead ships it as escaped markup inside the page."""
    return page.replace("\\/", "/").replace('\\"', '"').replace("\\r\\n", "\n").replace("\\n", "\n")


def _first_item(cell: str) -> int | None:
    m = re.search(r"\[item=(\d+)", cell)
    return int(m.group(1)) if m else None


def _rows(table: str) -> list[list[str]]:
    return [re.findall(r"\[td[^\]]*\](.*?)\[/td\]", row, re.S)
            for row in re.findall(r"\[tr[^\]]*\](.*?)\[/tr\]", table, re.S)]


def parse(page: str) -> dict:
    """{"sets": {name: {slot: item}}, "ranked": {group: [{"rank", "item", "slots"}]},
    "title"}. Raises BisError when the page holds no BiS tables."""
    text = _markup(page)
    title = re.search(r"<title>(.*?)</title>", page, re.S)
    sets: dict[str, dict[str, int]] = {}
    # gear set tabs. Two layouts are in use:
    #   [tab name="Phase 1 BiS"] [tabs] [tab name=Gear] [table] Slot | Item ... (Resto)
    #   [tab name="Active BiS"] text [gear-planner] [table] Slot | Item ...   (Balance)
    # so each tab's own text (up to the next tab) is searched for a slot table;
    # a "Gear" sub-tab counts for the set around it, "Enchants" ones are skipped.
    tabs = list(re.finditer(r'\[tab name="?([^"\]]+)"?\]', text))
    current = None
    for i, t in enumerate(tabs):
        name = t.group(1).strip()
        if name.lower() == "enchants":
            continue
        if name.lower() != "gear":
            current = name
        end = tabs[i + 1].start() if i + 1 < len(tabs) else len(text)
        seg = text[t.end():end]
        stop = seg.find("[/tabs]")
        if stop >= 0:
            seg = seg[:stop]
        got = {}
        for table in re.findall(r"\[table[^\]]*\](.*?)\[/table\]", seg, re.S):
            rows = _rows(table)
            if not rows or "slot" not in re.sub(r"\[.*?\]", "", rows[0][0] if rows[0] else "").lower():
                continue
            for cells in rows[1:]:
                if len(cells) >= 2:
                    slot = SET_SLOTS.get(re.sub(r"\[.*?\]", "", cells[0]).strip().lower())
                    iid = _first_item(cells[1])
                    if slot and iid and slot not in got:
                        got[slot] = iid
        if got and current:
            sets.setdefault(current, {}).update(got)
    # ranked lists per slot group: [h3 toc="Head"] ... [table] rank | item | source
    ranked: dict[str, list[dict]] = {}
    heads = list(re.finditer(r'\[h3 toc="([^"]+)"\]', text))
    for i, h in enumerate(heads):
        group = h.group(1).strip()
        slots = SECTION_SLOTS.get(group.lower())
        if not slots:
            continue
        body = text[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        rows = []
        for table in re.findall(r"\[table[^\]]*\](.*?)\[/table\]", body, re.S):
            for cells in _rows(table):
                if len(cells) < 2:
                    continue
                rank = re.sub(r"\[.*?\]", "", cells[0]).strip()
                iid = _first_item(cells[1])
                if iid and rank and rank.lower() not in ("rank", "slot"):
                    rows.append({"rank": rank, "item": iid, "slots": slots})
        if rows:
            ranked.setdefault(group, []).extend(rows)
    if not sets and not ranked:
        raise BisError("no BiS tables on the page")
    # where each item comes from, as the guide's rendered tables say it
    sources: dict[str, str] = {}
    for m in re.finditer(r'<td><a href="/forever/item=(\d+)[^"]*">[^<]*</a>(?:\s*\(<a [^>]*>[^<]*</a>\))?'
                         r'</td><td>(.*?)</td></tr>', page, re.S):
        src = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        src = re.sub(r"\s+", " ", src)
        if src and src.lower() != "unknown":
            sources.setdefault(m.group(1), src[:160])
    used = {str(r["item"]) for rows in ranked.values() for r in rows} | \
           {str(i) for got in sets.values() for i in got.values()}
    items = {k: v for k, v in _item_data(page).items() if k in used}
    return {"title": re.sub(r"\s+", " ", title.group(1)).strip() if title else "",
            "sets": sets, "ranked": ranked, "items": items,
            "sources": {k: v for k, v in sources.items() if k in used}}


class Wowhead:
    def __init__(self, folder: str | Path, session=None, timeout: int = 30):
        self.folder = Path(folder)
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = UA
        self.timeout = timeout

    def _cache_path(self, cls: str, role: str) -> Path:
        return self.folder / f"{cls.lower()}_{role}.json"

    def cached(self, cls: str, role: str) -> dict | None:
        try:
            return json.loads(self._cache_path(cls, role).read_text())
        except (OSError, ValueError):
            return None

    def get(self, cls: str, role: str, refresh: bool = False) -> dict:
        """The spec's BiS lists, from the cache when under a week old."""
        paths = PAGES.get((cls, role))
        if not paths:
            raise BisError(f"no Wowhead BiS guide is known for {cls} {role}")
        hit = self.cached(cls, role)
        if hit and not refresh and time.time() - hit.get("fetched", 0) < TTL:
            if hit.get("error"):
                raise BisError(hit["error"])
            return hit
        last = "not found"
        for path in paths:
            url = SITE + path
            try:
                r = self.session.get(url, timeout=self.timeout)
            except requests.RequestException as e:
                raise BisError(f"Wowhead unreachable: {e}") from None
            if r.status_code == 404:
                continue
            if r.status_code != 200:
                raise BisError(f"Wowhead {url}: HTTP {r.status_code}")
            try:
                out = {"url": url, "fetched": time.time(), **parse(r.text)}
            except BisError as e:
                last = str(e)
                continue
            self._save(cls, role, out)
            return out
        # remember the miss too, so it isn't asked again for a week
        miss = {"fetched": time.time(), "error": f"Wowhead has no WoW: Forever BiS guide "
                                                  f"for this spec ({last})"}
        self._save(cls, role, miss)
        raise BisError(miss["error"])

    def _save(self, cls, role, data):
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            self._cache_path(cls, role).write_text(json.dumps(data))
        except OSError:
            pass
