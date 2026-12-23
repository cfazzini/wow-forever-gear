"""Enchant planner: which enchants each piece of gear can take, what they're worth
by stat weights, and how you'd get them (an enchanter and the materials, or an item
such as an arcanum, libram or armor kit). WoWSims sims them; see web.App.enchants."""
from __future__ import annotations

from . import gear as G
from . import wowsims as W

# WoWSims' item types for enchants
SLOT_TYPES = {"HEAD": 1, "NECK": 2, "SHOULDER": 3, "BACK": 4, "CHEST": 5, "WRIST": 6,
              "HANDS": 7, "WAIST": 8, "LEGS": 9, "FEET": 10, "FINGER_1": 11, "FINGER_2": 11,
              "TRINKET_1": 12, "TRINKET_2": 12, "MAIN_HAND": 13, "OFF_HAND": 13, "RANGED": 14}
TWO_HAND, SHIELD, OFF_HAND = 1, 2, 5          # WoWSims' enchantType
ENCHANTING = 333
SCOPE_WEAPONS = {2, 3, 18}                     # bows, guns, crossbows

# WoW Forever's weapon enchants whose effect helps spellcasters, not melee (WoWSims only
# says they have an effect): name -> what it does, from the formula's text in ForeverDB
CASTER_EFFECTS = {
    "Enchant Weapon - Revelation": "chance when a spell doesn't crit: your next spell "
                                   "gets +100% crit chance",
    "Enchant Weapon - Insight": "chance when you cast a spell: +100% Spirit for 10 sec",
}
CASTER_STATS = ("SPELL_POWER", "SPELL_DAMAGE_DONE", "SPELL_HEALING_DONE", "INTELLECT",
                "MANA_REGENERATION")


def enchant_stats(row: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    for idx, v in (row.get("st") or {}).items():
        stat = W.PROTO_STATS.get(int(idx))
        if stat:
            out[stat] = out.get(stat, 0) + v
    return W._spell_power(out)


def fits(row: dict, slot: str, item: G.Item, cls_id: int, level: int) -> bool:
    """Can this enchant go on this item, for this character?"""
    want = SLOT_TYPES.get(slot)
    if want is None or (row.get("t") != want and want not in (row.get("x") or [])):
        return False
    if row.get("ca") and cls_id not in row["ca"]:
        return False
    if (row.get("lvl") or 0) > level:
        return False
    et = row.get("et") or 0
    if want == 13:
        if slot == "MAIN_HAND":
            two = item.kind == "TWO_HAND"
            return et == 0 or (et == TWO_HAND and two)
        shield = item.item_class == 4 and item.subclass == 6
        if item.kind == "OFF_HAND_WEAPON":
            return et == 0
        return (et == SHIELD and shield) or (et == OFF_HAND and not shield)
    if want == 14:
        return item.item_class == 2 and item.subclass in SCOPE_WEAPONS
    return True


STAT_WORDS = {"SPELL_POWER": "Spell power", "SPELL_DAMAGE_DONE": "Spell damage",
              "SPELL_HEALING_DONE": "Healing", "MANA_REGENERATION": "Mana per 5 sec",
              "HIT_RATING": "Hit", "CRIT_RATING": "Crit", "DEFENSE_SKILL_RATING": "Defense"}


def stat_word(k: str) -> str:
    return STAT_WORDS.get(k) or k.replace("BONUS_STAT_", "").replace("_", " ").capitalize()


def describe(row: dict) -> str:
    """"+30 Spell power, +2 weapon damage" or "chance on hit or special effect"."""
    parts = [f"+{v:g} {stat_word(k)}" for k, v in enchant_stats(row).items()]
    if row.get("wd"):
        parts.append(f"+{row['wd']} weapon damage")
    if row.get("fx") and not parts:
        parts.append(CASTER_EFFECTS.get(row.get("n"), "chance on hit or special effect"))
    return ", ".join(parts) or "no stats"


def options(sd: W.SimData, slot: str, item: G.Item, cls_id: int, level: int,
            weights: dict[str, float], keep: int = 6) -> list[dict]:
    """The enchants worth looking at for this item, best by stat weights first.
    Enchants whose worth is an effect (Crusader, Fiery Weapon...) are kept too:
    only the sim can say what they're worth."""
    seen_names: dict[str, dict] = {}
    for eid, row in sd.enchant_info.items():
        if not fits(row, slot, item, cls_id, level):
            continue
        stats = enchant_stats(row)
        pts = G.score(stats, weights, slot)
        effect = bool(row.get("fx") or row.get("wd"))
        if pts <= 0 and not effect:
            continue
        opt = {"id": int(eid), "name": row["n"], "points": round(pts, 1), "stats": stats,
               "text": describe(row), "effect": effect, "quality": row.get("q", 0),
               "item": row.get("item"), "icon": row.get("ic")}
        # the same enchant can be listed twice (scroll and spell): keep the better row
        had = seen_names.get(row["n"])
        if had is None or (opt["points"], opt["quality"]) > (had["points"], had["quality"]):
            seen_names[row["n"]] = opt
    opts = sorted(seen_names.values(), key=lambda o: (-o["points"], -o["quality"]))
    scored = [o for o in opts if o["points"] > 0][:keep]
    # on-hit effects (Crusader, Fiery Weapon...) are for melee and hunters; spell
    # procs (Revelation, Insight) for casters and healers
    physical = any(weights.get(k, 0) > 0 for k in ("ATTACK_POWER", "STRENGTH", "AGILITY",
                                                  "RANGED_ATTACK_POWER", "FERAL_ATTACK_POWER"))
    caster = any(weights.get(k, 0) > 0 for k in CASTER_STATS)
    effects = [o for o in opts if o["points"] <= 0 and o["effect"]
               and (caster if o["name"] in CASTER_EFFECTS else physical)]
    effects.sort(key=lambda o: -o["quality"])
    return scored + effects[:3]


def recipe_index(fdb) -> dict[int, str]:
    """Enchanting formula item -> its recipe spell, from ForeverDB."""
    idx = {}
    for spell, r in fdb.t("recipe").items():
        if r.get("s") == ENCHANTING:
            for it in r.get("i") or []:
                idx[it] = spell
    return idx


def enchanting_spell(fdb, ridx: dict[int, str], opt: dict) -> str | None:
    if opt.get("item") in ridx:
        return ridx[opt["item"]]
    for sp in fdb.recipe_spells_by_name().get(opt["name"].lower(), []):
        r = fdb.t("recipe").get(str(sp)) or {}
        if r.get("s") == ENCHANTING:
            return str(sp)
    return None


def how_to_get(finder, fdb, ridx: dict[int, str], opt: dict) -> dict:
    """{"way", "where", "gold", "hours", "flags", "yours"}: an enchanter and the
    materials, or the item that applies it."""
    s = finder.s
    spell = enchanting_spell(fdb, ridx, opt)
    if spell:
        r = fdb.t("recipe").get(spell) or {}
        gold, notes, mat_hours, _ = finder._mats(r.get("re") or {})
        flags = list(notes)
        mine = finder.char.professions.get(ENCHANTING)
        yours = bool(mine) and spell in finder._known_spells()
        hours = finder.gold_hours(gold) + mat_hours + (0.05 if yours else s.crafter_hours)
        mats = ", ".join(f"{n}x {fdb.item_name(int(i))}" for i, n in (r.get("re") or {}).items())
        teach = r.get("i") or []
        if teach and not yours:
            ways = finder.find(teach[0], None, depth=1)
            if ways:
                w = min(ways, key=lambda x: x.hours)
                rare = w.type in ("drop", "object", "container", "world") or "reputation" in w.detail
                flags.append(f"formula: {w.type} · {w.where}"
                             + (" (rare: ask around for an enchanter who has it)" if rare else ""))
        where = ("you can enchant it yourself" if yours else
                 f"an enchanter (Enchanting {r.get('l') or '?'})")
        return {"way": "enchanter", "where": where, "detail": mats, "gold": gold,
                "hours": round(hours, 2), "flags": flags, "yours": yours}
    if opt.get("item"):
        iid = opt["item"]
        ways = finder.find(iid, finder.market.lookup(iid))
        if ways:
            w = min(ways, key=lambda x: x.hours)
            return {"way": w.type, "where": w.where, "detail": f"{fdb.item_name(iid)}: {w.detail}",
                    "gold": w.gold, "hours": None if w.raid else round(w.hours, 2),
                    "flags": list(w.flags), "yours": False, "raid": w.raid}
        return {"way": "item", "where": fdb.item_name(iid) or f"item {iid}",
                "detail": "no source found", "gold": 0, "hours": None, "flags": [], "yours": False}
    return {"way": "unknown", "where": "source unknown", "detail": "", "gold": 0, "hours": None,
            "flags": [], "yours": False}
