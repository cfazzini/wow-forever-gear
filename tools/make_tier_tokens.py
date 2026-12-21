"""Build gearfinder/tier_tokens.json: WoW Forever's tier tokens and the set pieces
each one is traded for.

Neither ForeverDB nor Blizzard's item API says which piece a token buys, so it's
pieced together from:
  - WoWSims' db.json (https://github.com/wowsims/forever, MIT): the tier sets, one
    class each, six pieces (head, shoulders, chest, hands, legs, feet), none of them
    with a source of their own;
  - Wowhead's tooltips for the tokens: the classes each one is for, who drops it and
    how often.

Run it again when Forever adds tokens or sets:
    python tools/make_tier_tokens.py path/to/wowsims/db.json [ForeverDB slim.json.gz]
"""
import gzip
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

UA = "gearfinder (personal WoW Forever upgrade finder)"
TIP = "https://nether.wowhead.com/forever/tooltip/{kind}/{id}"
OUT = Path(__file__).resolve().parent.parent / "gearfinder" / "tier_tokens.json"

CLASS_IDS = {"Warrior": 1, "Paladin": 2, "Hunter": 3, "Rogue": 4, "Priest": 5,
             "Shaman": 7, "Mage": 8, "Warlock": 9, "Druid": 11}
# the word in a token's name -> WoWSims item type and our slot
SLOTS = {"Helm": (1, "HEAD"), "Pauldrons": (3, "SHOULDER"), "Chestguard": (5, "CHEST"),
         "Gloves": (7, "HANDS"), "Leggings": (9, "LEGS"), "Boots": (10, "FEET")}
TOKEN_NAME = re.compile(r"^Corrupted (\w+) of the (\w+)$")
# where Forever's bosses are (Wowhead's guides; ForeverDB has no spawns for its own raids)
BOSS_PLACES = {"Onyxia": "Onyxia's Lair", "Kathris": "Hyjal Summit",
               "Tracker Stillwind": "Hyjal Summit", "Valdrus Blackthorne": "Hyjal Summit",
               "Ravus": "The Barrow Deeps"}


def tooltip(kind, iid):
    req = urllib.request.Request(TIP.format(kind=kind, id=iid), headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.load(r)
    time.sleep(1)                          # one at a time, gently
    tip = re.sub(r"\s*\|+\s*", "|", re.sub(r"<[^>]+>", "|", d.get("tooltip") or ""))
    return d.get("name") or "", tip, d.get("icon") or ""


def main(db_path, fdb_path=None):
    db = json.load(open(db_path, encoding="utf-8"))
    fdb = json.load(gzip.open(fdb_path, "rt", encoding="utf-8")) if fdb_path else {}
    sets = {}
    for i in db["items"]:
        if i.get("setId") and i.get("quality") == 4 and i.get("reqLvl") == 60:
            sets.setdefault(i["setId"], []).append(i)
    pieces = {}
    for sid, items in sets.items():
        # a set's crafted versions have sources; the token versions have none
        items = [i for i in items if not i.get("sources")]
        classes = {tuple(i.get("classAllowlist") or []) for i in items}
        types = sorted(i.get("type") for i in items)
        if len(classes) == 1 and len(next(iter(classes))) == 1 and types == [1, 3, 5, 7, 9, 10]:
            for i in items:
                pieces[i["id"]] = {"name": i["name"], "set": i.get("setName", ""),
                                   "cls": i["classAllowlist"][0], "type": i["type"],
                                   "quality": 4}
    tokens = {}
    for iid, row in (fdb.get("item") or {}).items():
        m = TOKEN_NAME.match((row or [""])[0] or "")
        if not m or m.group(1) not in SLOTS:
            continue
        name, tip, icon = tooltip("item", iid)
        cls = re.search(r"Classes:\|(.*?)\|Requires", tip)
        classes = [CLASS_IDS[c] for c in (cls.group(1).split("|") if cls else []) if c in CLASS_IDS]
        boss = re.search(r"Dropped by: ?\|?([^|]+)", tip)
        rate = re.search(r"Drop Chance: ?\|?([\d.]+)%", tip)
        boss = boss.group(1).strip() if boss else None
        if not boss:                       # ForeverDB's dropper, named by Wowhead
            for npc, _ in (fdb.get("drop") or {}).get(iid) or []:
                boss = tooltip("npc", npc)[0] or None
                break
        slot_type, slot = SLOTS[m.group(1)]
        tokens[iid] = {"name": row[0], "icon": icon, "slot": slot, "family": m.group(2), "classes": classes,
                       "drops": ([{"boss": boss, "place": BOSS_PLACES[boss], "kind": "raid",
                                   "chance": round(float(rate.group(1)) / 100, 4) if rate else None}]
                                 if boss in BOSS_PLACES else [])}
        print(iid, row[0], classes, boss, rate.group(1) if rate else "-", file=sys.stderr)
        for pid, p in pieces.items():
            if p["type"] == slot_type and p["cls"] in classes:
                p["token"] = int(iid)
    for pid, p in pieces.items():           # Blizzard has no icons for them
        if p.get("token"):
            p["icon"] = tooltip("item", pid)[2]
    out = {"about": "WoW Forever tier tokens and what they're traded for. Made by "
                    "tools/make_tier_tokens.py from WoWSims' item data and Wowhead's tooltips.",
           "tokens": dict(sorted(tokens.items())),
           "pieces": {str(k): {x: v for x, v in p.items() if x != "type"}
                      for k, p in sorted(pieces.items()) if p.get("token")}}
    OUT.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(f"{len(tokens)} tokens, {len(out['pieces'])} pieces -> {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main(*sys.argv[1:3])
