"""Gear rules and stat scoring: slots, what each class can wear, and stat
weights per role.

A score is a weighted sum of an item's stats ("points"). Weights are relative
to the role's main stat (= 1.0). WoW Forever gives hit and crit as *ratings*:
weights for those are written per 1 % and turned into per-rating values with
the character's conversion (Forever at 60: 10 hit rating = 1 %, 14 crit
rating = 1 %; set in config [gear]).

These are starting points, not simulation results. Edit them in config.toml
([gear.weights.<role>]) to match your own priorities.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# -- equipment slots --------------------------------------------------------
# Blizzard equipment slot types we score (shirt and tabard are cosmetic).
SLOTS = ["HEAD", "NECK", "SHOULDER", "BACK", "CHEST", "WRIST", "HANDS", "WAIST", "LEGS",
         "FEET", "FINGER_1", "FINGER_2", "TRINKET_1", "TRINKET_2", "MAIN_HAND", "OFF_HAND",
         "RANGED"]
SLOT_NAMES = {"HEAD": "Head", "NECK": "Neck", "SHOULDER": "Shoulders", "BACK": "Back",
              "CHEST": "Chest", "WRIST": "Wrists", "HANDS": "Hands", "WAIST": "Waist",
              "LEGS": "Legs", "FEET": "Feet", "FINGER_1": "Ring 1", "FINGER_2": "Ring 2",
              "TRINKET_1": "Trinket 1", "TRINKET_2": "Trinket 2", "MAIN_HAND": "Main hand",
              "OFF_HAND": "Off hand", "RANGED": "Ranged / relic"}

# ForeverDB / client inventory types -> what kind of slot they go in
INV = {1: "HEAD", 2: "NECK", 3: "SHOULDER", 5: "CHEST", 20: "CHEST", 6: "WAIST", 7: "LEGS",
       8: "FEET", 9: "WRIST", 10: "HANDS", 11: "FINGER", 12: "TRINKET", 16: "BACK",
       13: "ONE_HAND", 21: "MAIN_HAND_ONLY", 17: "TWO_HAND", 14: "OFF_HAND", 22: "OFF_HAND_WEAPON",
       23: "OFF_HAND", 15: "RANGED", 25: "RANGED", 26: "RANGED", 28: "RANGED"}
# Blizzard's inventory_type.type strings -> the same kinds
BLIZZ_INV = {"HEAD": "HEAD", "NECK": "NECK", "SHOULDER": "SHOULDER", "CHEST": "CHEST",
             "ROBE": "CHEST", "WAIST": "WAIST", "LEGS": "LEGS", "FEET": "FEET", "WRIST": "WRIST",
             "HAND": "HANDS", "FINGER": "FINGER", "TRINKET": "TRINKET", "CLOAK": "BACK",
             "WEAPON": "ONE_HAND", "WEAPONMAINHAND": "MAIN_HAND_ONLY", "TWOHWEAPON": "TWO_HAND",
             "SHIELD": "OFF_HAND", "HOLDABLE": "OFF_HAND", "WEAPONOFFHAND": "OFF_HAND_WEAPON",
             "RANGED": "RANGED", "RANGEDRIGHT": "RANGED", "THROWN": "RANGED", "RELIC": "RANGED"}

# -- classes ------------------------------------------------------------------
CLASS_IDS = {"Warrior": 1, "Paladin": 2, "Hunter": 3, "Rogue": 4, "Priest": 5, "Shaman": 7,
             "Mage": 8, "Warlock": 9, "Druid": 11}
# item class 4 (armor) subclasses: 0 misc (jewelry, cloaks...), 1 cloth, 2 leather,
# 3 mail, 4 plate, 6 shield, 7 libram, 8 idol, 9 totem
ARMOR = {
    1: {0, 1, 2, 3, 4, 6}, 2: {0, 1, 2, 3, 4, 6, 7}, 3: {0, 1, 2, 3}, 4: {0, 1, 2},
    5: {0, 1}, 7: {0, 1, 2, 3, 6, 9}, 8: {0, 1}, 9: {0, 1}, 11: {0, 1, 2, 8},
}
# item class 2 (weapons) subclasses: 0 1h axe, 1 2h axe, 2 bow, 3 gun, 4 1h mace,
# 5 2h mace, 6 polearm, 7 1h sword, 8 2h sword, 10 staff, 13 fist, 15 dagger,
# 16 thrown, 18 crossbow, 19 wand
WEAPONS = {
    1: {0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 13, 15, 16, 18},
    2: {0, 1, 4, 5, 6, 7, 8},
    3: {0, 1, 2, 3, 6, 7, 8, 10, 13, 15, 16, 18},
    4: {2, 3, 4, 7, 13, 15, 16, 18},
    5: {4, 10, 15, 19},
    7: {0, 1, 4, 5, 10, 13, 15},
    8: {7, 10, 15, 19},
    9: {7, 10, 15, 19},
    11: {4, 5, 10, 13, 15},
}
DUAL_WIELD = {1, 3, 4}

# -- roles and weights ----------------------------------------------------------
# Keys are Blizzard stat types, plus ARMOR, WEAPON_DPS (melee weapons; off hand
# counts half), RANGED_DPS (ranged slot) and hit_pct / crit_pct (per 1 %).
ROLE_WEIGHTS: dict[str, dict[str, float]] = {
    "caster": {"SPELL_POWER": 1.0, "SPELL_DAMAGE_DONE": 1.0, "INTELLECT": 0.4, "SPIRIT": 0.1,
               "STAMINA": 0.05, "MANA_REGENERATION": 0.7, "SPELL_PENETRATION": 0.25,
               "hit_pct": 12, "crit_pct": 10},
    "healer": {"SPELL_HEALING_DONE": 1.0, "SPELL_POWER": 1.0, "INTELLECT": 0.55, "SPIRIT": 0.35,
               "MANA_REGENERATION": 1.6, "STAMINA": 0.05, "crit_pct": 8},
    "melee_str": {"STRENGTH": 1.0, "AGILITY": 0.65, "ATTACK_POWER": 0.5, "STAMINA": 0.1,
                  "ARMOR": 0.005, "WEAPON_DPS": 6, "hit_pct": 15, "crit_pct": 13},
    "melee_agi": {"AGILITY": 1.0, "STRENGTH": 0.55, "ATTACK_POWER": 0.5, "STAMINA": 0.1,
                  "ARMOR": 0.005, "WEAPON_DPS": 6, "hit_pct": 16, "crit_pct": 14},
    "hunter": {"AGILITY": 1.0, "RANGED_ATTACK_POWER": 0.45, "ATTACK_POWER": 0.05,
               "INTELLECT": 0.2, "STAMINA": 0.1, "RANGED_DPS": 8, "WEAPON_DPS": 1,
               "hit_pct": 15, "crit_pct": 14},
    "feral": {"STRENGTH": 1.2, "AGILITY": 1.0, "ATTACK_POWER": 0.5, "STAMINA": 0.2,
              "ARMOR": 0.02, "hit_pct": 15, "crit_pct": 14},
    "tank": {"STAMINA": 1.0, "ARMOR": 0.06, "AGILITY": 0.5, "STRENGTH": 0.4,
             "DEFENSE_SKILL_RATING": 1.2, "DODGE_RATING": 1.0, "PARRY_RATING": 0.9,
             "BLOCK_RATING": 0.4, "BLOCK_VALUE": 0.2, "WEAPON_DPS": 2, "hit_pct": 8},
}
ROLE_LABELS = {"caster": "Caster damage", "healer": "Healer", "melee_str": "Melee (strength)",
               "melee_agi": "Melee (agility)", "hunter": "Hunter (ranged)",
               "feral": "Feral cat damage", "tank": "Tank"}

# (class, spec name) -> role. Spec names come from Blizzard's talent trees.
SPEC_ROLE = {
    ("Warrior", "Arms"): "melee_str", ("Warrior", "Fury"): "melee_str",
    ("Warrior", "Protection"): "tank",
    ("Paladin", "Holy"): "healer", ("Paladin", "Protection"): "tank",
    ("Paladin", "Retribution"): "melee_str",
    ("Hunter", "*"): "hunter",
    ("Rogue", "*"): "melee_agi",
    ("Priest", "Shadow"): "caster", ("Priest", "*"): "healer",
    ("Shaman", "Elemental"): "caster", ("Shaman", "Enhancement"): "melee_str",
    ("Shaman", "Restoration"): "healer",
    ("Mage", "*"): "caster", ("Warlock", "*"): "caster",
    ("Druid", "Balance"): "caster", ("Druid", "Restoration"): "healer",
    ("Druid", "Feral"): "feral", ("Druid", "Feral Combat"): "feral",
    ("Druid", "Guardian"): "tank",
}
# The specs each class can pick from, as (role, label). The role picks the stat
# weights and the WoWSims spec.
CLASS_SPECS = {
    "Druid": [("caster", "Balance"), ("feral", "Feral (cat)"), ("tank", "Feral (bear tank)"),
              ("healer", "Restoration")],
    "Paladin": [("healer", "Holy"), ("tank", "Protection"), ("melee_str", "Retribution")],
    "Shaman": [("caster", "Elemental"), ("melee_str", "Enhancement"), ("healer", "Restoration")],
    "Priest": [("caster", "Shadow"), ("healer", "Holy / Discipline")],
    "Warrior": [("melee_str", "Arms / Fury"), ("tank", "Protection")],
    "Hunter": [("hunter", "Hunter")], "Rogue": [("melee_agi", "Rogue")],
    "Mage": [("caster", "Mage")], "Warlock": [("caster", "Warlock")],
}


def spec_options(cls: str) -> list[dict]:
    return [{"role": r, "label": lbl} for r, lbl in CLASS_SPECS.get(cls, [])]


def role_from_spec(cls: str, text: str) -> str | None:
    """--spec balance / feral / bear / resto ... -> role, for this class."""
    t = text.lower().strip()
    aliases = {"bear": "tank", "cat": "feral", "resto": "healer", "tank": "tank"}
    for role, label in CLASS_SPECS.get(cls, []):
        if t == role or label.lower().startswith(t) or t in label.lower().split():
            return role
    return aliases.get(t)


CLASS_DEFAULT_ROLE = {"Warrior": "melee_str", "Paladin": "healer", "Hunter": "hunter",
                      "Rogue": "melee_agi", "Priest": "healer", "Shaman": "healer",
                      "Mage": "caster", "Warlock": "caster", "Druid": "caster"}


# Spell-school damage ("+20 Nature Damage") is worth part of plain spell damage,
# depending on which schools the class's damage spells use.
SCHOOL_WEIGHTS = {
    "Druid": {"NATURE": 0.6, "ARCANE": 0.45},
    "Mage": {"FIRE": 0.6, "FROST": 0.6, "ARCANE": 0.3},
    "Warlock": {"SHADOW": 0.85, "FIRE": 0.3},
    "Priest": {"SHADOW": 0.95, "HOLY": 0.05},
    "Shaman": {"NATURE": 0.8, "FIRE": 0.25, "FROST": 0.1},
    "Paladin": {"HOLY": 0.5},
}


def role_for(cls: str, spec: str | None) -> str:
    if spec:
        for key in ((cls, spec), (cls, "*")):
            if key in SPEC_ROLE:
                return SPEC_ROLE[key]
    return CLASS_DEFAULT_ROLE.get(cls, "caster")


@dataclass
class Ratings:
    hit: float = 10.0     # rating per 1 % hit
    crit: float = 14.0    # rating per 1 % crit


def weights_for(role: str, ratings: Ratings | None = None,
                overrides: dict | None = None, cls: str | None = None) -> dict[str, float]:
    """Per-point weights for a role, with hit / crit turned into per-rating values."""
    ratings = ratings or Ratings()
    w = dict(ROLE_WEIGHTS.get(role, ROLE_WEIGHTS["caster"]))
    spell_dmg = w.get("SPELL_DAMAGE_DONE", 0)
    if spell_dmg and cls in SCHOOL_WEIGHTS:
        for school, share in SCHOOL_WEIGHTS[cls].items():
            w[f"BONUS_STAT_{school}_DAMAGE_DONE"] = round(spell_dmg * share, 3)
    w.update(overrides or {})
    out = {k: float(v) for k, v in w.items() if k not in ("hit_pct", "crit_pct")}
    if w.get("hit_pct"):
        out["HIT_RATING"] = out.get("HIT_RATING", 0) + w["hit_pct"] / ratings.hit
        out.setdefault("SPELL_HIT_RATING", w["hit_pct"] / ratings.hit)
    if w.get("crit_pct"):
        out["CRIT_RATING"] = out.get("CRIT_RATING", 0) + w["crit_pct"] / ratings.crit
        out.setdefault("SPELL_CRIT_RATING", w["crit_pct"] / ratings.crit)
    # "+1 % crit" text (set bonuses, some older items): spell or physical, by role
    spells = role in ("caster", "healer")
    for kind in ("hit", "crit"):
        pct = float(w.get(f"{kind}_pct") or 0)
        out[f"SPELL_{kind.upper()}_PCT"] = pct if spells else 0.0
        out[f"{kind.upper()}_PCT"] = 0.0 if spells else pct
    out["DODGE_PCT"] = out.get("DODGE_RATING", 0) * 12     # ~12 dodge rating per 1 %
    return out


# The stat measured weights are scaled by, so points keep the size they have with the
# standard weights (one point of it is worth what the standard weights say).
WEIGHT_ANCHOR = {"caster": "SPELL_DAMAGE_DONE", "melee_str": "STRENGTH", "melee_agi": "AGILITY",
                 "hunter": "AGILITY", "feral": "AGILITY", "tank": "STAMINA"}
AP_PER_WEAPON_DPS = 14      # 14 attack power is one point of weapon DPS


def measured_overrides(role: str, per_point: dict[str, float],
                       ratings: Ratings | None = None) -> dict[str, float] | None:
    """Weight overrides (for weights_for) from measured per-point values: scaled so the
    role's anchor stat keeps its standard weight. None if the anchor didn't measure."""
    ratings = ratings or Ratings()
    anchor = WEIGHT_ANCHOR.get(role)
    std = ROLE_WEIGHTS.get(role, {})
    m = per_point.get(anchor) if anchor else None
    if not m or m <= 0 or not std.get(anchor):
        return None
    scale = std[anchor] / m
    out: dict[str, float] = {}
    for k, v in per_point.items():
        w = round(max(0.0, v * scale), 4)     # a stat can't make you worse: noise
        if k == "HIT_RATING":
            out["hit_pct"] = round(w * ratings.hit, 3)
        elif k == "CRIT_RATING":
            out["crit_pct"] = round(w * ratings.crit, 3)
        else:
            out[k] = w
    if role == "caster" and "SPELL_DAMAGE_DONE" in out:
        out["SPELL_POWER"] = out["SPELL_DAMAGE_DONE"]          # damage and healing
    if "ATTACK_POWER" in out and role in ("melee_str", "melee_agi", "tank"):
        out["WEAPON_DPS"] = round(out["ATTACK_POWER"] * AP_PER_WEAPON_DPS, 3)
    if role == "feral" and "ATTACK_POWER" in out:
        out["FERAL_ATTACK_POWER"] = out["ATTACK_POWER"]
    if role == "hunter" and "RANGED_ATTACK_POWER" in out:
        out["RANGED_DPS"] = round(out["RANGED_ATTACK_POWER"] * AP_PER_WEAPON_DPS, 3)
    return out


# -- items ----------------------------------------------------------------------
@dataclass
class Item:
    id: int
    name: str
    quality: str = ""
    kind: str = ""                  # HEAD ... / ONE_HAND / TWO_HAND / OFF_HAND / RANGED ...
    item_class: int = -1
    subclass: int = -1
    level: int = 0                  # item level
    req_level: int = 0
    stats: dict[str, float] = field(default_factory=dict)
    effects: list[str] = field(default_factory=list)   # use / equip / set text we can't score
    unique: bool = False
    bonus: list | None = None       # random suffix / bonus ids (equipped items)
    enchant: int = 0                # permanent enchant id
    where: str = ""                 # equipped / bags / bank, for gear you own
    set_id: int = 0                 # the item set it's part of (0: none)
    set_name: str = ""
    set_size: int = 0
    set_items: list = field(default_factory=list)    # every piece's item id
    # the set's bonuses: [{"count": pieces needed, "stats": scorable part, "text": all of it,
    #                      "left": the part we can't score ("" when all of it scores)}]
    set_bonuses: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "quality": self.quality, "kind": self.kind,
                "level": self.level, "req_level": self.req_level, "stats": self.stats,
                "effects": self.effects, "unique": self.unique, "where": self.where,
                "enchant": self.enchant, "item_class": self.item_class, "subclass": self.subclass,
                **({"set": {"id": self.set_id, "name": self.set_name, "size": self.set_size}}
                   if self.set_id else {})}


def _name(v):
    if isinstance(v, dict):
        return v.get("en_US") or next(iter(v.values()), "")
    return v or ""


# "Equip:" lines that are plain stats. Blizzard lists many classic items' spell
# power and healing only as this text.
EQUIP_STATS = [
    (r"Increases damage and healing done by magical spells and effects by up to (\d+)\.",
     lambda m: {"SPELL_POWER": int(m[1])}),
    (r"Increases healing done by (?:magical )?spells and effects by up to (\d+)\.",
     lambda m: {"SPELL_HEALING_DONE": int(m[1])}),
    (r"Increases damage done by (Arcane|Fire|Frost|Holy|Nature|Shadow) spells and effects by up to (\d+)\.",
     lambda m: {f"BONUS_STAT_{m[1].upper()}_DAMAGE_DONE": int(m[2])}),
    (r"Restores (\d+) mana per 5 sec\.", lambda m: {"MANA_REGENERATION": int(m[1])}),
    (r"\+(\d+) Attack Power\.", lambda m: {"ATTACK_POWER": int(m[1])}),
    (r"\+(\d+) ranged Attack Power\.", lambda m: {"RANGED_ATTACK_POWER": int(m[1])}),
    (r"Increases attack power by (\d+) in Cat, Bear, Dire Bear, and Moonkin forms only\.",
     lambda m: {"FERAL_ATTACK_POWER": int(m[1])}),
    # healing and damage given separately (set bonuses word it two ways)
    (r"Increases healing done by (?:spells and effects by )?up to (\d+) and damage done by "
     r"(?:spells and effects by )?up to (\d+)(?: for all magical spells and effects)?\.",
     lambda m: {"SPELL_HEALING_DONE": int(m[1]), "SPELL_DAMAGE_DONE": int(m[2])}),
    # hybrid bonus (Feralheart Raiment)
    (r"\+(\d+) Attack Power, up to (\d+) increased damage from spells, and up to (\d+) "
     r"increased healing from spells\.",
     lambda m: {"ATTACK_POWER": int(m[1]), "SPELL_DAMAGE_DONE": int(m[2]),
                "SPELL_HEALING_DONE": int(m[3])}),
    # percentages: weights_for() prices them from the role's value of 1 %
    (r"Improves your chance to get a critical strike with spells by ([\d.]+)%\.",
     lambda m: {"SPELL_CRIT_PCT": float(m[1])}),
    (r"Improves your chance to get a critical strike(?: with melee attacks)? by ([\d.]+)%\.",
     lambda m: {"CRIT_PCT": float(m[1])}),
    (r"Improves your chance to hit with spells by ([\d.]+)%\.",
     lambda m: {"SPELL_HIT_PCT": float(m[1])}),
    (r"Improves your chance to hit by ([\d.]+)%\.", lambda m: {"HIT_PCT": float(m[1])}),
    (r"Increases your chance to dodge an attack by ([\d.]+)%\.",
     lambda m: {"DODGE_PCT": float(m[1])}),
    (r"Increased Defense \+(\d+)\.", lambda m: {"DEFENSE_SKILL_RATING": int(m[1])}),
    # plain stats, as set bonuses write them ("+10 Spirit.")
    (r"\+(\d+) (Stamina|Intellect|Spirit|Agility|Strength)\.",
     lambda m: {m[2].upper(): int(m[1])}),
    (r"\+(\d+) Armor\.", lambda m: {"ARMOR": int(m[1])}),
    (r"\+(\d+) All Resistances\.",
     lambda m: {f"{r}_RESISTANCE": int(m[1]) for r in ("FIRE", "FROST", "NATURE", "SHADOW", "ARCANE")}),
    (r"\+(\d+) (Fire|Frost|Nature|Shadow|Arcane) Resistance\.",
     lambda m: {f"{m[2].upper()}_RESISTANCE": int(m[1])}),
]


def equip_stats(effects: list[str]) -> tuple[dict[str, float], list[str]]:
    """(stats, the effects left). A line whose stat comes with a condition
    ("tripled in Forest areas") counts the base stat and keeps its text."""
    stats: dict[str, float] = {}
    left = []
    for e in effects:
        text = re.sub(r"^Equip:\s*", "", e or "")
        for pat, fn in EQUIP_STATS:
            m = re.match(pat, text)
            if m:
                for k, v in fn(m).items():
                    stats[k] = stats.get(k, 0) + v
                if text[m.end():].strip():
                    left.append(e)
                break
        else:
            left.append(e)
    return stats, left


def parse_item(d: dict, fallback_id: int | None = None) -> Item:
    """From a Blizzard item (its preview_item) or an equipped item."""
    p = d.get("preview_item") or d
    stats: dict[str, float] = {}
    for s in p.get("stats") or []:
        t = (s.get("type") or {}).get("type")
        if t:
            t = t.rstrip(",")       # Blizzard sends a few types with a stray comma
            stats[t] = stats.get(t, 0) + (s.get("value") or 0)
    armor = (p.get("armor") or {}).get("value")
    if armor:
        stats["ARMOR"] = armor
    if "EXTRA_ARMOR" in stats:      # "+N Armor" bonus on top of the base value
        stats["ARMOR"] = stats.get("ARMOR", 0) + stats.pop("EXTRA_ARMOR")
    wpn = p.get("weapon") or {}
    dps = (wpn.get("dps") or {}).get("value")
    if dps:
        stats["DPS"] = round(float(dps), 1)
    effects = [s.get("description") for s in p.get("spells") or [] if s.get("description")]
    more, effects = equip_stats(effects)
    for k, v in more.items():
        stats[k] = stats.get(k, 0) + v
    st = p.get("set") or d.get("set") or {}
    set_id, set_name, set_size, bonuses, set_items = 0, "", 0, [], []
    if st.get("item_set"):
        set_id = int(st["item_set"].get("id") or 0)
        set_name = _name(st["item_set"].get("name"))
        set_items = [int((x.get("item") or {}).get("id") or 0) for x in st.get("items") or []]
        set_items = [i for i in set_items if i]
        set_size = len(st.get("items") or [])
        bonuses = set_bonuses(st.get("effects") or [])
    item_id = ((p.get("item") or {}).get("id") or d.get("id") or
               (d.get("item") or {}).get("id") or fallback_id)
    inv = (p.get("inventory_type") or d.get("inventory_type") or {}).get("type", "")
    unique = "unique" in str((p.get("unique_equipped") or "")).lower() or bool(p.get("unique_equipped"))
    lvl = d.get("level")
    return Item(
        id=int(item_id or 0), name=_name(p.get("name") or d.get("name")),
        quality=((p.get("quality") or d.get("quality") or {}).get("type") or ""),
        kind=BLIZZ_INV.get(inv, inv),
        item_class=(p.get("item_class") or d.get("item_class") or {}).get("id", -1),
        subclass=(p.get("item_subclass") or d.get("item_subclass") or {}).get("id", -1),
        level=lvl if isinstance(lvl, int) else 0,
        req_level=d.get("required_level") or 0,
        stats=stats, effects=effects, unique=unique,
        bonus=d.get("bonus_list"), set_id=set_id, set_name=set_name, set_size=set_size,
        set_items=set_items, set_bonuses=bonuses)


def set_bonuses(effects: list[dict]) -> list[dict]:
    """Blizzard's set effects ("(3) Set: +10 Spirit.") as scorable bonuses."""
    out = []
    for e in effects:
        text = re.sub(r"^(?:\(\d+\)\s*)?Set:\s*", "", e.get("display_string") or "").strip()
        count = e.get("required_count") or 0
        if not text or not count:
            continue
        stats, left = equip_stats([text])
        out.append({"count": int(count), "stats": stats, "text": text,
                    "left": left[0] if left else ""})
    return sorted(out, key=lambda b: b["count"])


def set_counts(gear) -> dict[int, int]:
    """Pieces worn of each set (each item once: two of the same ring are one piece)."""
    seen: dict[int, set] = {}
    for it in (gear.values() if isinstance(gear, dict) else gear):
        if it is not None and it.set_id:
            seen.setdefault(it.set_id, set()).add(it.id)
    return {k: len(v) for k, v in seen.items()}


def active_set_bonuses(gear) -> list[tuple[int, dict]]:
    """[(set id, bonus)] for every set bonus this gear turns on."""
    counts = set_counts(gear)
    bonuses: dict[int, list] = {}
    for it in (gear.values() if isinstance(gear, dict) else gear):
        if it is not None and it.set_id and it.set_bonuses and it.set_id not in bonuses:
            bonuses[it.set_id] = it.set_bonuses
    return [(sid, b) for sid, bs in bonuses.items() for b in bs if counts[sid] >= b["count"]]


def set_score(gear, weights: dict[str, float]) -> float:
    """What the active set bonuses are worth (the part of them we can score)."""
    return sum(score(b["stats"], weights) for _, b in active_set_bonuses(gear))


def set_change(before, after, weights: dict[str, float]) -> dict | None:
    """How set bonuses change between two gear sets: {"score", "gained", "lost", "sets"}
    (None when no bonus turns on or off)."""
    key = lambda sid, b: (sid, b["count"])  # noqa: E731
    was = {key(*x): x for x in active_set_bonuses(before)}
    now = {key(*x): x for x in active_set_bonuses(after)}
    gained = [now[k] for k in now if k not in was]
    lost = [was[k] for k in was if k not in now]
    if not gained and not lost:
        return None
    names = {}
    for it in list(before.values()) + list(after.values()):
        if it is not None and it.set_id:
            names[it.set_id] = (it.set_name, it.set_size)
    cb, ca = set_counts(before), set_counts(after)
    fmt = lambda sid, b: {"set": names.get(sid, ("", 0))[0], "count": b["count"],  # noqa: E731
                          "text": b["text"], "scored": not b["left"],
                          "score": round(score(b["stats"], weights), 1)}
    return {"score": round(sum(score(b["stats"], weights) for _, b in gained)
                           - sum(score(b["stats"], weights) for _, b in lost), 2),
            "gained": [fmt(*x) for x in gained], "lost": [fmt(*x) for x in lost],
            "sets": [{"name": names[sid][0], "size": names[sid][1], "before": cb.get(sid, 0),
                      "after": ca.get(sid, 0)}
                     for sid in sorted(set(cb) | set(ca)) if cb.get(sid, 0) != ca.get(sid, 0)
                     and sid in names]}


def score(stats: dict[str, float], weights: dict[str, float], slot: str = "") -> float:
    total = 0.0
    for k, v in stats.items():
        if k == "DPS":
            if slot == "RANGED":
                total += v * weights.get("RANGED_DPS", 0)
            elif slot == "OFF_HAND":
                total += v * weights.get("WEAPON_DPS", 0) * 0.5
            else:
                total += v * weights.get("WEAPON_DPS", 0)
        else:
            total += v * weights.get(k, 0)
    return total


def can_use(cls_id: int, item_class: int, subclass: int) -> bool:
    if item_class == 4:
        return subclass in ARMOR.get(cls_id, {0, 1})
    if item_class == 2:
        return subclass in WEAPONS.get(cls_id, set())
    return False


def class_allowed(cls_id: int, mask) -> bool:
    if mask in (None, -1, 0) or mask < 0:
        return True
    return bool(mask & (1 << (cls_id - 1)))


def target_slots(kind: str, cls_id: int) -> list[str]:
    """Equipment slots an item of this kind can go in for this class."""
    return {
        "FINGER": ["FINGER_1", "FINGER_2"], "TRINKET": ["TRINKET_1", "TRINKET_2"],
        "ONE_HAND": ["MAIN_HAND"] + (["OFF_HAND"] if cls_id in DUAL_WIELD else []),
        "MAIN_HAND_ONLY": ["MAIN_HAND"], "TWO_HAND": ["MAIN_HAND"],
        "OFF_HAND": ["OFF_HAND"],
        "OFF_HAND_WEAPON": ["OFF_HAND"] if cls_id in DUAL_WIELD else [],
        "RANGED": ["RANGED"],
    }.get(kind, [kind] if kind in SLOTS else [])
