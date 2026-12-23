"""Enchant planner rules: which enchants fit which gear, scoring, recipe lookup."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from gearfinder import enchants as E
from gearfinder import gear as G

INFO = {
    "1": {"n": "Enchant Weapon - Spell Power", "t": 13, "q": 3, "lvl": 60, "st": {"4": 30, "5": 30}, "item": 500},
    "2": {"n": "Enchant 2H Weapon - Spellblasting", "t": 13, "et": 1, "q": 3, "lvl": 60, "st": {"4": 65, "5": 65}},
    "3": {"n": "Enchant Shield - Stamina", "t": 13, "et": 2, "q": 2, "lvl": 50, "st": {"2": 7}},
    "4": {"n": "Enchant Off-Hand - Intellect", "t": 13, "et": 5, "q": 2, "lvl": 50, "st": {"3": 9}},
    "5": {"n": "Enchant Weapon - Crusader", "t": 13, "q": 3, "lvl": 60, "fx": 1},
    "6": {"n": "Arcanum of Focus", "t": 1, "x": [9], "q": 3, "lvl": 50, "st": {"4": 8, "5": 8}, "item": 600},
    "7": {"n": "Druid Only Helm", "t": 1, "q": 3, "lvl": 60, "ca": [11], "st": {"3": 50}},
    "8": {"n": "Too High", "t": 1, "q": 3, "lvl": 70, "st": {"3": 50}},
    "9": {"n": "Deadly Scope", "t": 14, "q": 2, "lvl": 50, "wd": 7},
    "10": {"n": "Enchant Weapon - Revelation", "t": 13, "q": 2, "lvl": 28, "fx": 1},
}
SD = SimpleNamespace(enchant_info=INFO)
CASTER = {"SPELL_POWER": 1.0, "INTELLECT": 0.4}
MELEE = {"STRENGTH": 1.0, "STAMINA": 0.1}


def names(opts):
    return [o["name"] for o in opts]


class EnchantTest(unittest.TestCase):
    def test_weapon_kinds(self):
        staff = G.Item(1, "Staff", kind="TWO_HAND", item_class=2, subclass=10)
        rod = G.Item(2, "Rod", kind="ONE_HAND", item_class=2, subclass=4)
        self.assertEqual(names(E.options(SD, "MAIN_HAND", staff, 11, 60, CASTER)),
                         ["Enchant 2H Weapon - Spellblasting", "Enchant Weapon - Spell Power",
                          "Enchant Weapon - Revelation"])
        self.assertEqual(names(E.options(SD, "MAIN_HAND", rod, 11, 60, CASTER)),
                         ["Enchant Weapon - Spell Power", "Enchant Weapon - Revelation"])
        shield = G.Item(3, "Shield", kind="OFF_HAND", item_class=4, subclass=6)
        orb = G.Item(4, "Orb", kind="OFF_HAND", item_class=4, subclass=0)
        self.assertEqual(names(E.options(SD, "OFF_HAND", shield, 2, 60, {"STAMINA": 1})),
                         ["Enchant Shield - Stamina"])
        self.assertEqual(names(E.options(SD, "OFF_HAND", orb, 11, 60, CASTER)),
                         ["Enchant Off-Hand - Intellect"])

    def test_effects_only_for_physical(self):
        sword = G.Item(5, "Sword", kind="ONE_HAND", item_class=2, subclass=7)
        self.assertIn("Enchant Weapon - Crusader", names(E.options(SD, "MAIN_HAND", sword, 1, 60, MELEE)))
        self.assertNotIn("Enchant Weapon - Crusader", names(E.options(SD, "MAIN_HAND", sword, 11, 60, CASTER)))

    def test_spell_procs_for_casters(self):
        staff = G.Item(1, "Staff", kind="TWO_HAND", item_class=2, subclass=10)
        rev = "Enchant Weapon - Revelation"
        opts = E.options(SD, "MAIN_HAND", staff, 11, 60, CASTER)
        self.assertIn(rev, names(opts))
        self.assertIn("+100% crit chance", next(o for o in opts if o["name"] == rev)["text"])
        self.assertNotIn(rev, names(E.options(SD, "MAIN_HAND", staff, 1, 60, MELEE)))

    def test_class_level_and_extra_slots(self):
        helm = G.Item(6, "Helm", kind="HEAD")
        druid = names(E.options(SD, "HEAD", helm, 11, 60, CASTER))
        self.assertEqual(druid, ["Druid Only Helm", "Arcanum of Focus"])
        self.assertEqual(names(E.options(SD, "HEAD", helm, 8, 60, CASTER)), ["Arcanum of Focus"])
        legs = G.Item(7, "Legs", kind="LEGS")
        self.assertEqual(names(E.options(SD, "LEGS", legs, 8, 60, CASTER)), ["Arcanum of Focus"])
        o = E.options(SD, "HEAD", helm, 8, 60, CASTER)[0]
        self.assertEqual((o["points"], o["text"]), (8.0, "+8 Spell power"))

    def test_scopes_only_on_bows_guns_crossbows(self):
        bow = G.Item(8, "Bow", kind="RANGED", item_class=2, subclass=2)
        idol = G.Item(9, "Idol", kind="RANGED", item_class=4, subclass=8)
        hunter = {"AGILITY": 1.0, "RANGED_ATTACK_POWER": 0.5}
        self.assertEqual(names(E.options(SD, "RANGED", bow, 3, 60, hunter)), ["Deadly Scope"])
        self.assertEqual(E.options(SD, "RANGED", idol, 11, 60, hunter), [])

    def test_recipe_lookup(self):
        recipes = {"900": {"s": 333, "i": [500], "re": {"1": 2}, "l": 300},
                   "901": {"s": 165, "i": [600]}}
        fdb = SimpleNamespace(t=lambda name: recipes, recipe_spells_by_name=lambda: {})
        idx = E.recipe_index(fdb)
        self.assertEqual(idx, {500: "900"})
        self.assertEqual(E.enchanting_spell(fdb, idx, {"item": 500, "name": "x"}), "900")
        self.assertIsNone(E.enchanting_spell(fdb, idx, {"item": 600, "name": "Arcanum"}))


if __name__ == "__main__":
    unittest.main()
