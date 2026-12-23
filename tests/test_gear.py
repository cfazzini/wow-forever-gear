"""Upgrade finder tests: a tiny hand-made ForeverDB and character, no network.

Run with:  python -m unittest discover tests
"""
from __future__ import annotations

from types import SimpleNamespace

import math
import tempfile
import unittest

from gearfinder import gear as G
from gearfinder import upgrades as U
from gearfinder.foreverdb import ForeverDB


def item_row(name, quality=3, req=55, ilvl=60, cls=4, sub=2, inv=1, fac=0, rep=0):
    return [name, quality, req, ilvl, cls, sub, inv, 0, -1, 0, 0, -1, fac, rep]


def blizz_item(iid, name, inv, stats, cls=4, sub=2, armor=0, dps=None):
    p = {"item": {"id": iid}, "name": name, "quality": {"type": "RARE"},
         "inventory_type": {"type": inv}, "item_class": {"id": cls},
         "item_subclass": {"id": sub},
         "stats": [{"type": {"type": k}, "value": v} for k, v in stats.items()]}
    if armor:
        p["armor"] = {"value": armor}
    if dps:
        p["weapon"] = {"dps": {"value": dps}}
    return {"id": iid, "preview_item": p, "required_level": 50}


FDB = {
    "item": {
        "1": item_row("Old Hat", ilvl=55),
        "2": item_row("Boss Hat", ilvl=62),
        "3": item_row("Raid Hat", ilvl=70, quality=4),
        "4": item_row("Vendor Hat", ilvl=60, fac=5, rep=5),       # needs Honored
        "5": item_row("Alliance Hat", ilvl=63, fac=509, rep=4),   # League of Arathor
        "6": item_row("Crafted Hat", ilvl=61),
        "7": item_row("Quest Hat", ilvl=64),
        "8": item_row("World Hat", ilvl=62),
        "9": item_row("Plate Hat", ilvl=80, sub=4),               # druids can't wear plate
        "50": item_row("Leather", quality=1, cls=7, sub=0, inv=0),
        "51": item_row("Dragon Head", quality=4, cls=12, sub=0, inv=0),
    },
    "npc": {"100": ["Boss A", None, 58, 58, 1], "101": ["Boss B", None, 58, 58, 1],
            "102": ["Raid Boss", None, 63, 63, 3], "103": ["Quartermaster", "Supplies", 55, 55, 1],
            **{str(200 + i): [f"Mob {i}", None, 55, 56, 0] for i in range(12)}},
    "drop": {"2": [[100, 1000], [101, 1000]], "3": [[102, 2000]],
             "4": [[103, 0]], "51": [[102, 10000]],
             "8": [[200 + i, 0] for i in range(12)]},
    "vend": {"4": [103], "50": [103]},
    "nfac": {"103": "AH"},
    "iprice": {"4": [100000, 20000], "50": [5000, 1000]},
    "vp": {},
    "rew": {"7": [700]},
    "quest": {"700": ["Slay the Dragon", 60, 58], "699": ["Find the Head", 60, 58]},
    "qx": {"700": [0, None, [699], None, None, None, 0, None, None, None],
           "699": [0, None, None, None, None, None, 0, None, 51, None]},
    "qflag": {}, "qwk": {}, "qstart": {}, "seen": {}, "rarenpc": {}, "nyi": {},
    "recipe": {"9000": {"s": 165, "l": 250, "m": 6, "re": {"50": 4}}},
    "rmade": {"6": [9000]}, "rname": {"9000": "Crafted Hat"},
    "world": {}, "odrop": {}, "idrop": {}, "obj": {}, "dng": {}, "area": {}, "umap": {},
    "bond": {"2": 1, "3": 1, "6": 2},
    "rfac": {"5": "Friends", "509": "The League of Arathor"},
    "fside": {"5": "b", "509": "a"},
    "loc": {"c100": ["map", 229], "c101": ["map", 229], "c102": ["map", 409],
            "c103": ["ui", 1]},
    "meta": {"build": "2026-12-14"},
}


def character(**kw):
    raw = {"slug": "test-char", "fetched": 0,
           "profile": {"name": "Test", "surname": "Char", "level": 60,
                       "character_class": {"name": "Druid"}, "race": {"name": "Tauren", "id": 6},
                       "faction": {"type": "HORDE"}},
           "equipment": {"equipped_items": [
               {"slot": {"type": "HEAD"}, **blizz_item(1, "Old Hat", "HEAD",
                                                       {"INTELLECT": 10})}]},
           "specializations": {"specialization_groups": [
               {"is_active": True, "specializations": [
                   {"specialization": {"name": "Balance"}, "spent_points": 31}]}]},
           "professions": {"primaries": [
               {"profession": {"id": 165, "name": "Leatherworking"},
                "tiers": [{"skill_points": 300, "max_skill_points": 300,
                           "known_recipes": [{"name": "Crafted Hat"}]}]}]},
           "reputations": {"reputations": [
               {"faction": {"id": 5, "name": "Friends"}, "standing": {"tier": 4}}]},
           "quests_completed": {"quests": []}}
    raw.update(kw)
    return U.parse_character(raw)


class Basics(unittest.TestCase):
    def test_slugify(self):
        self.assertEqual(U.slugify("Fuzz Dio"), "fuzz-dio")
        self.assertEqual(U.slugify(" fuzz-Dio "), "fuzz-dio")

    def test_parse_item_cleans_stats(self):
        d = blizz_item(9, "X", "HEAD", {"EXTRA_ARMOR": 40, "BONUS_STAT_SPELL_DAMAGE_VS_UNDEAD,": 5},
                       armor=100)
        it = G.parse_item(d)
        self.assertEqual(it.stats["ARMOR"], 140)
        self.assertIn("BONUS_STAT_SPELL_DAMAGE_VS_UNDEAD", it.stats)

    def test_ratings_turn_percent_weights_into_rating_weights(self):
        w = G.weights_for("caster", G.Ratings(hit=10, crit=14), cls="Druid")
        self.assertAlmostEqual(w["HIT_RATING"], 1.2)          # 12 per 1 % / 10 rating
        self.assertAlmostEqual(w["CRIT_RATING"], 10 / 14)
        self.assertAlmostEqual(w["BONUS_STAT_NATURE_DAMAGE_DONE"], 0.6)
        self.assertNotIn("SPELL_HEALING_DONE", w)

    def test_role_from_spec(self):
        self.assertEqual(G.role_for("Druid", "Restoration"), "healer")
        self.assertEqual(G.role_for("Rogue", "Combat"), "melee_agi")
        self.assertEqual(G.role_for("Priest", "Shadow"), "caster")

    def test_proficiency(self):
        self.assertTrue(G.can_use(11, 4, 2))     # druid, leather
        self.assertFalse(G.can_use(11, 4, 4))    # druid, plate
        self.assertFalse(G.can_use(11, 2, 7))    # druid, sword

    def test_character(self):
        c = character()
        self.assertEqual((c.cls, c.cls_id, c.faction, c.spec), ("Druid", 11, "H", "Balance"))
        self.assertIn("crafted hat", c.professions[165]["recipes"])


class Gains(unittest.TestCase):
    def setUp(self):
        self.w = G.weights_for("caster")

    def _char(self, gear):
        c = character()
        c.gear = gear
        return c

    def test_ring_replaces_the_weaker_one(self):
        good = G.Item(1, "Good", stats={"SPELL_POWER": 20}, kind="FINGER")
        weak = G.Item(2, "Weak", stats={"SPELL_POWER": 5}, kind="FINGER")
        new = G.Item(3, "New", stats={"SPELL_POWER": 12}, kind="FINGER")
        c = self._char({"FINGER_1": good, "FINGER_2": weak})
        gain, base, rep, _ = U._gain(c, new, self.w, "FINGER_1")
        self.assertEqual((gain, rep), (7, "Weak"))
        gain, *_ = U._gain(c, good, self.w, "FINGER_1")       # already wearing it
        self.assertEqual(gain, -math.inf)

    def test_two_hander_replaces_both_hands(self):
        mh = G.Item(1, "Rod", stats={"SPELL_POWER": 10}, kind="ONE_HAND")
        oh = G.Item(2, "Orb", stats={"SPELL_POWER": 8}, kind="OFF_HAND")
        staff = G.Item(3, "Staff", stats={"SPELL_POWER": 30}, kind="TWO_HAND")
        c = self._char({"MAIN_HAND": mh, "OFF_HAND": oh})
        gain, base, rep, _ = U._gain(c, staff, self.w, "MAIN_HAND")
        self.assertEqual((gain, base), (12, 18))
        # an off hand can't go with a two-hander
        c = self._char({"MAIN_HAND": staff})
        self.assertEqual(U._gain(c, oh, self.w, "OFF_HAND")[0], -math.inf)


    # -- set bonuses ------------------------------------------------------------------
    def _set_piece(self, iid, name, kind, sp, ids=(101, 102, 103)):
        bonuses = G.set_bonuses([
            {"display_string": "(2) Set: Increases damage and healing done by magical spells "
                               "and effects by up to 20.", "required_count": 2},
            {"display_string": "(3) Set: Reduces the cooldown of Rebirth by 10 minutes.",
             "required_count": 3}])
        return G.Item(iid, name, kind=kind, stats={"SPELL_POWER": sp}, set_id=7,
                      set_name="Feather", set_size=3, set_items=list(ids), set_bonuses=bonuses)

    def test_set_bonus_text_parses(self):
        b = G.set_bonuses([{"display_string": "(3) Set: +10 Spirit.", "required_count": 3},
                           {"display_string": "Set: +8 All Resistances.", "required_count": 2},
                           {"display_string": "(4) Set: Improves your chance to get a critical "
                                              "strike with spells by 1%.", "required_count": 4},
                           {"display_string": "(6) Set: Your finishing moves refund 5 energy.",
                            "required_count": 6}])
        self.assertEqual([x["count"] for x in b], [2, 3, 4, 6])
        self.assertEqual(b[0]["stats"]["NATURE_RESISTANCE"], 8)
        self.assertEqual(b[1]["stats"], {"SPIRIT": 10})
        self.assertEqual(b[2]["stats"], {"SPELL_CRIT_PCT": 1.0})
        self.assertEqual((b[3]["stats"], b[3]["left"]), ({}, "Your finishing moves refund 5 energy."))
        hy = G.set_bonuses([{"display_string": "(2) Set: +40 Attack Power, up to 23 increased damage "
                             "from spells, and up to 44 increased healing from spells.", "required_count": 2}])
        self.assertEqual(hy[0]["stats"], {"ATTACK_POWER": 40, "SPELL_DAMAGE_DONE": 23,
                                          "SPELL_HEALING_DONE": 44})
        caster = G.weights_for("caster")
        self.assertEqual(G.score({"SPELL_CRIT_PCT": 1}, caster), 10)   # the caster's 1 % crit
        self.assertEqual(G.score({"CRIT_PCT": 1}, caster), 0)          # melee crit: nothing

    def test_breaking_a_set_bonus_costs_it(self):
        head, chest = self._set_piece(101, "Feather Hat", "HEAD", 10), self._set_piece(102, "Feather Vest", "CHEST", 10)
        c = self._char({"HEAD": head, "CHEST": chest})
        vest = G.Item(5, "Better Vest", kind="CHEST", stats={"SPELL_POWER": 25})
        gain, *_ = U._gain(c, vest, self.w, "CHEST")
        self.assertEqual(gain, 25 - 10 - 20)                  # +15 alone, -20 for the bonus
        info = U.set_info(c, vest, "CHEST", self.w)
        self.assertEqual([(x["set"], x["count"]) for x in info["lost"]], [("Feather", 2)])
        self.assertEqual(info["sets"], [{"name": "Feather", "size": 3, "before": 2, "after": 1}])

    def test_completing_a_set_bonus_counts_it(self):
        head = self._set_piece(101, "Feather Hat", "HEAD", 10)
        c = self._char({"HEAD": head, "CHEST": G.Item(5, "Robe", kind="CHEST", stats={"SPELL_POWER": 12})})
        vest = self._set_piece(102, "Feather Vest", "CHEST", 8)
        gain, *_ = U._gain(c, vest, self.w, "CHEST")
        self.assertEqual(gain, 8 - 12 + 20)
        info = U.set_info(c, vest, "CHEST", self.w)
        self.assertEqual(info["gained"][0]["score"], 20)
        # the same item twice (two of a ring) is still one piece
        self.assertEqual(G.set_counts([head, head]), {7: 1})

    def test_best_owned_set_keeps_a_set_bonus(self):
        head, chest = self._set_piece(101, "Feather Hat", "HEAD", 10), self._set_piece(102, "Feather Vest", "CHEST", 10)
        c = self._char({"HEAD": head, "CHEST": chest})
        robe = G.Item(5, "Robe", kind="CHEST", stats={"SPELL_POWER": 25}, where="bags")
        best = U.best_set(c, [robe], self.w)
        self.assertIs(best["CHEST"], chest)                   # 10 + 20 bonus beats 25
        robe2 = G.Item(6, "Big Robe", kind="CHEST", stats={"SPELL_POWER": 35}, where="bags")
        self.assertIs(U.best_set(c, [robe2], self.w)["CHEST"], robe2)


class Sources(unittest.TestCase):
    def setUp(self):
        self.fdb = ForeverDB(FDB)
        self.char = character()
        self.market = U.Market()
        self.s = U.Settings()
        self.f = U.SourceFinder(self.fdb, self.char, self.market, self.s)

    def test_dungeon_drops_combine_per_run_and_share_loot(self):
        src = self.f.find(2)[0]
        p_run = 1 - 0.9 * 0.9                          # two bosses, 10 % each
        self.assertEqual(src.group, "group")
        self.assertIn("Blackrock Spire", src.where)
        self.assertEqual((src.instance_kind, src.instance), ("dungeon", "Lower Blackrock Spire"))
        self.assertAlmostEqual(src.hours, self.s.dungeon_hours * self.s.dungeon_share / p_run)

    def test_rep_requirement_shown(self):
        r = U.rep_requirement(self.fdb, self.char, 4)            # needs Honored with Friends
        self.assertEqual(r, {"faction": "Friends", "standing": "Honored", "met": False,
                             "you": "Friendly"})
        self.assertIsNone(U.rep_requirement(self.fdb, self.char, 2))
        from dataclasses import replace
        honored = replace(self.char, reps={5: 5})
        self.assertTrue(U.rep_requirement(self.fdb, honored, 4)["met"])
        r = U.rep_requirement(self.fdb, self.char, 5)            # never met them
        self.assertEqual((r["met"], r["you"]), (False, None))
        res = {"ranked": [{"item": {"id": 4, "name": "Vendor Hat", "kind": "HEAD"}},
                          {"item": {"id": 2, "name": "Boss Hat", "kind": "HEAD"}}]}
        U.tag_reps(res, self.fdb, self.char)
        self.assertEqual(res["ranked"][0]["item"]["req_rep"]["standing"], "Honored")
        self.assertNotIn("req_rep", res["ranked"][1]["item"])

    def test_forever_raid_bosses_placed_from_ind(self):
        import copy
        from gearfinder.foreverdb import FORMAT, slim
        full = {"drop": {"3": [[250081, 600], [253861, 400]]},
                "npc": {"250081": ["Vaelorian", "The Sightless", None, None, 3]},
                "ind": {"c250081": [16597], "c253861": [16597], "c999": [16667]},
                "dng": {"16597": ["Hyjal Summit", 616, [2482]],
                        "16667": ["The Shaper's Terrace", 490, [1449]]},
                "spw": {}, "meta": {"build": "2026-12-23"}}
        sl = slim(full)
        self.assertEqual(sl["meta"]["format"], FORMAT)
        self.assertEqual(sl["loc"]["c250081"], ["dng", 16597])
        d = copy.deepcopy(FDB)
        d["drop"]["3"] = full["drop"]["3"]
        d["npc"]["250081"] = full["npc"]["250081"]
        d["npc"]["253861"] = [None, None, None, None, None]     # only an id so far
        d["loc"].update({k: sl["loc"][k] for k in ("c250081", "c253861")})
        d["dng"] = full["dng"]
        fdb = ForeverDB(d)
        self.assertEqual(fdb.location("c250081"), ("raid", "Hyjal Summit"))
        src = U.SourceFinder(fdb, self.char, self.market, self.s).find(3)[0]
        self.assertEqual((src.instance_kind, src.instance), ("raid", "Hyjal Summit"))
        self.assertEqual(src.where, "Hyjal Summit: Vaelorian +1 more")
        d["drop"]["3"] = [[253861, 400]]
        src = U.SourceFinder(ForeverDB(d), self.char, self.market, self.s).find(3)[0]
        self.assertIn("no name in the data yet", src.where)

    def test_vendor_paid_in_reals(self):
        import copy
        d = copy.deepcopy(FDB)
        d["vend"]["272438"] = [103]          # Weakness Analyzer: 125 Reals
        d["vp"]["272438"] = 0                # no gold
        f = U.SourceFinder(ForeverDB(d), self.char, self.market, self.s)
        src = f.find(272438)[0]
        self.assertEqual(src.cost, "125 Reals")
        self.assertIn("125 Tarnished Undermine Real", src.detail)
        self.assertEqual(src.gold, 0)
        runs = 125 / self.s.reals_per_run
        self.assertAlmostEqual(src.hours, self.s.travel_hours + runs * self.s.dungeon_hours)
        self.assertTrue(any("level 50-60 dungeons" in x for x in src.flags))
        self.assertFalse(any("price not recorded" in x or "paid in tokens" in x for x in src.flags))
        # an ordinary vendor item is unchanged
        self.assertEqual(self.f.find(4)[0].cost, "")
        # the addon counted 40 Reals: 85 more to earn
        from dataclasses import replace
        f = U.SourceFinder(ForeverDB(d), replace(self.char, currency={226404: 40}), self.market, self.s)
        src = f.find(272438)[0]
        self.assertEqual(src.cost, "125 Reals (you have 40)")
        self.assertAlmostEqual(src.hours, self.s.travel_hours + 85 / self.s.reals_per_run * self.s.dungeon_hours)
        f = U.SourceFinder(ForeverDB(d), replace(self.char, currency={226404: 130}), self.market, self.s)
        src = f.find(272438)[0]
        self.assertAlmostEqual(src.hours, self.s.travel_hours)
        self.assertTrue(any("enough to buy it" in x for x in src.flags))

    def test_blackrock_spire_halves(self):
        self.assertEqual(U.brs_half("General Drakkisath"), U.UBRS)
        self.assertEqual(U.brs_half("Rage Talon Captain"), U.UBRS)
        self.assertEqual(U.brs_half("Highlord Omokk"), U.LBRS)
        self.assertEqual(U.npc_place("Dark Keeper Uggel"), "Blackrock Depths")
        self.assertEqual(U.npc_place("Darkmaster Gandling"), "Scholomance")
        self.assertIsNone(U.npc_place("Nefarian"))

    def test_dungeon_wings(self):
        part = U.instance_part
        self.assertEqual(part("Dire Maul", "King Gordok"), U.DM_NORTH)
        self.assertEqual(part("Dire Maul", "Gordok Tribute"), U.DM_NORTH)        # the chest
        self.assertEqual(part("Dire Maul", "Wildspawn Rogue"), U.DM_EAST)
        self.assertEqual(part("Dire Maul", "Immol'thar"), U.DM_WEST)
        self.assertEqual(part("Stratholme", "Baron Rivendare"), U.STRAT_UNDEAD)
        self.assertEqual(part("Stratholme", "Crimson Monk"), U.STRAT_LIVE)
        self.assertEqual(part("Stratholme", "Somebody New"), U.STRAT_LIVE)       # leftovers
        self.assertEqual(part("Scholomance", "Darkmaster Gandling"), "Scholomance")

    def test_dungeon_plan(self):
        s = U.Settings()
        big = G.Item(10, "Big Helm", kind="HEAD")
        small = G.Item(11, "Small Helm", kind="HEAD")
        ring = G.Item(12, "Ring", kind="FINGER")
        def src(place, q):            # a dungeon source with chance q per run
            return U.Source("drop", f"{place}: Boss", "x", s.dungeon_hours / q,
                            group="group", instance=place, instance_kind="dungeon")
        raid = U.Source("drop", "Molten Core: Rag", "x", 10, group="raid",
                        instance="Molten Core", instance_kind="raid")
        entries = [(big, "HEAD", 20, src("Scholomance", 0.5), None),
                   (small, "HEAD", 10, src("Scholomance", 0.5), None),
                   (ring, "FINGER_1", 4, src("Stratholme", 1.0), None)]
        entries = [e for e in entries if U._dungeon(e[3])] + \
                  [e for e in [(big, "HEAD", 99, raid, None)] if U._dungeon(e[3])]
        plan = U.dungeon_plan(entries, s)
        self.assertEqual([d["name"] for d in plan], ["Scholomance", "Stratholme"])
        # same slot: the small helm only counts when the big one doesn't drop
        self.assertAlmostEqual(plan[0]["ev"], 20 * 0.5 + 10 * 0.5 * 0.5)
        self.assertAlmostEqual(plan[0]["p_any"], 0.75)
        self.assertEqual(plan[0]["items"][0]["runs"], 2.0)

    def test_instance_loot_lists_dungeons_raids_and_quests(self):
        s = U.Settings()
        helm, ring, cloak = (G.Item(10, "Helm", kind="HEAD"), G.Item(12, "Ring", kind="FINGER"),
                             G.Item(13, "Cloak", kind="BACK"))
        dun = U.Source("drop", "Scholomance: Boss", "x", s.dungeon_hours / 0.5, group="group",
                       instance="Scholomance", instance_kind="dungeon")
        quest = U.Source("quest", "A Quest", "quest reward", 3, group="group", quest=7,
                         instance="Scholomance", instance_kind="dungeon")
        raid = U.Source("drop", "Molten Core: Rag", "x", s.raid_hours / 0.25, group="raid",
                        instance="Molten Core", instance_kind="raid")
        world = U.Source("drop", "Some Mob (Tanaris)", "x", 2)
        out = U.instance_loot([(helm, "HEAD", 20, dun, None), (ring, "FINGER_1", 5, quest, None),
                               (cloak, "BACK", 30, raid, None), (cloak, "BACK", 30, world, None)], s)
        self.assertEqual([(d["name"], d["kind"]) for d in out],
                         [("Scholomance", "dungeon"), ("Molten Core", "raid")])
        sch, mc = out
        self.assertEqual((sch["count"], sch["quests"]), (2, 1))
        self.assertAlmostEqual(sch["ev"], 10)              # the quest isn't a run's loot
        q = next(x for x in sch["items"] if x["type"] == "quest")
        self.assertEqual((q["chance"], q["quest"], q["boss"]), (None, 7, "A Quest"))
        self.assertEqual((mc["size"], mc["items"][0]["chance"]), ("40-man", 0.25))
        self.assertIsNone(mc["items"][0]["hours"])
        # quests aren't in the dungeon run plan
        self.assertFalse(U._dungeon(quest))
        self.assertTrue(U._dungeon(dun))

    def test_a_raid_thats_off_gives_nothing(self):
        self.assertTrue(self.f.find(7))                   # the quest needs a raid boss's head
        f = U.SourceFinder(self.fdb, self.char, self.market, U.Settings(raids_off="Molten Core"))
        self.assertEqual(f.find(3), [])                   # its drop
        self.assertEqual(f.find(51), [])
        self.assertEqual(f.find(7), [])                   # and the quest that needs its loot
        self.assertTrue(f.find(2))                        # dungeons are untouched
        # other raids stay
        f = U.SourceFinder(self.fdb, self.char, self.market,
                           U.Settings(raids_off="Naxxramas|Blackwing Lair"))
        self.assertTrue(f.find(3))
        self.assertEqual(U.Settings(raids_off="Naxxramas| Blackwing Lair ").off,
                         {"Naxxramas", "Blackwing Lair"})

    def test_raid_drop_is_marked_raid_and_filtered_by_default(self):
        src = self.f.find(3)[0]
        self.assertEqual(src.group, "raid")
        self.assertEqual(src.instance_kind, "raid")
        self.assertTrue(src.instance)
        self.assertFalse(U._allowed(src, self.s))
        self.assertTrue(U._allowed(src, U.Settings(include_raids=True)))

    def test_hand_placed_raid_bosses_name_real_instances(self):
        from gearfinder.foreverdb import INSTANCES
        known = {name: kind for name, kind in INSTANCES.values()}
        for npc, (kind, place) in U.NPC_INSTANCES.items():
            if kind != "zone":
                self.assertEqual(known.get(place), kind, npc)
        self.assertEqual(U.NPC_INSTANCES["Nefarian"], ("raid", "Blackwing Lair"))
        for npc, place in {**U.NPC_PLACES, **U.OBJ_PLACES}.items():
            self.assertEqual(known.get(place), "dungeon", npc)
        self.assertEqual(U.instance_part("Blackrock Spire", "Gizrul the Slavener"), U.LBRS)
        self.assertEqual(U.instance_part("Stratholme", "Sothos and Jarien's Heirlooms"), U.STRAT_LIVE)

    def test_raid_source_has_no_effort_and_sorts_last(self):
        raid = self.f.find(3)[0]
        self.assertTrue(raid.raid)
        d = raid.as_dict()
        self.assertIsNone(d["hours"])
        self.assertTrue(d["raid"])
        solo = U.Source("vendor", "town", "sold", 50.0)
        self.assertFalse(solo.raid)
        self.assertEqual(solo.as_dict()["hours"], 50.0)
        # a raid-only item never outranks something you can actually go get
        self.assertEqual(sorted([raid, solo], key=lambda x: (x.raid, x.hours))[0], solo)

    def test_vendor_stock_is_not_a_drop_and_rep_is_checked(self):
        srcs = self.f.find(4)
        self.assertEqual([s.type for s in srcs], ["vendor"])
        self.assertTrue(any("needs Honored with Friends (you're Friendly)" in f
                            for f in srcs[0].flags))
        self.assertAlmostEqual(srcs[0].hours, self.s.travel_hours + 10 / self.s.gold_per_hour
                               + self.s.rep_hours_per_standing)

    def test_other_sides_reputation_rewards_are_skipped(self):
        self.assertEqual(self.f.find(5), [])

    def test_known_recipe_is_crafted_from_vendor_mats(self):
        src = self.f.find(6)[0]
        self.assertEqual(src.type, "craft")
        self.assertIn("you know it", src.where)
        self.assertEqual(src.gold, 4 * 5000)

    def test_quest_costs_the_items_its_chain_needs(self):
        src = self.f.find(7)[0]
        self.assertEqual(src.type, "quest")
        self.assertEqual(src.group, "raid")          # the head comes from a raid boss
        self.assertTrue(any("Dragon Head" in f for f in src.flags))

    def test_completed_quest_is_not_offered_again(self):
        self.char.completed = {700}
        self.assertEqual([s for s in self.f.find(7) if s.type == "quest"], [])

    def test_many_unrated_mobs_mean_a_world_drop(self):
        srcs = self.f.find(8)
        self.assertEqual([s.type for s in srcs], ["world"])


class Finder(unittest.TestCase):
    def test_end_to_end_ranks_the_cheap_upgrade_first(self):
        fdb = ForeverDB(FDB)
        char = character()
        with tempfile.TemporaryDirectory() as d:
            cache = U.ItemCache(f"{d}/items.sqlite")
            items = {2: blizz_item(2, "Boss Hat", "HEAD", {"INTELLECT": 10, "SPELL_POWER": 20}),
                     6: blizz_item(6, "Crafted Hat", "HEAD", {"INTELLECT": 10,
                                                             "SPELL_POWER": 8}),
                     7: blizz_item(7, "Quest Hat", "HEAD", {"SPELL_POWER": 40}),
                     3: blizz_item(3, "Raid Hat", "HEAD", {"SPELL_POWER": 60}),
                     9: blizz_item(9, "Plate Hat", "HEAD", {"SPELL_POWER": 99}, sub=4)}

            class FakeApi:
                def item(self, i):
                    if i not in items:
                        raise type("E", (Exception,), {"status": 404})()
                    return items[i]

            res = U.find_upgrades(fdb, char, cache, U.Market(), U.Settings(),
                                  api=FakeApi())
            names = [c["item"]["name"] for c in res["ranked"]]
            self.assertEqual(names[0], "Crafted Hat")      # small gain, minutes of work
            self.assertIn("Boss Hat", names)
            self.assertNotIn("Raid Hat", names)             # raids off by default
            self.assertNotIn("Quest Hat", names)            # its chain needs a raid drop
            self.assertNotIn("Plate Hat", names)            # druids can't wear plate
            self.assertEqual(res["role"], "caster")

            # an item marked as not really in the game is never offered
            res = U.find_upgrades(fdb, char, cache, U.Market(), U.Settings(),
                                  api=FakeApi(), hidden={6})
            names = [c["item"]["name"] for c in res["ranked"] + res["biggest"]]
            self.assertNotIn("Crafted Hat", names)
            self.assertIn("Boss Hat", names)


class SettingsTest(unittest.TestCase):
    def test_blank_form_fields_mean_not_set(self):
        cfg = SimpleNamespace(extra={"gold_per_hour": 80})
        s = U.Settings.from_config(cfg, gold_per_hour="", max_gold="", include_raids="1")
        self.assertEqual(s.gold_per_hour, 80)
        self.assertIsNone(s.max_gold)
        self.assertTrue(s.include_raids)
        self.assertEqual(U.Settings.from_config(cfg, max_gold="25").max_gold, 25)


class EquipStatsTest(unittest.TestCase):
    def test_equip_lines_become_stats(self):
        st, left = G.equip_stats([
            "Equip: Increases healing done by spells and effects by up to 37.",
            "Equip: Increases damage and healing done by magical spells and effects by up to 8. "
            "This effect is tripled in Forest and Grassland areas.",
            "Equip: Restores 4 mana per 5 sec.",
            "Use: Remove 1 Disarm effect from target ally."])
        self.assertEqual(st, {"SPELL_HEALING_DONE": 37, "SPELL_POWER": 8, "MANA_REGENERATION": 4})
        self.assertEqual(len(left), 2)          # the conditional line stays, and the Use:

    def test_parse_item_counts_them(self):
        it = G.parse_item({"id": 1, "name": "Seal", "spells": [
            {"description": "Equip: Increases healing done by spells and effects by up to 37."}],
            "stats": [{"type": {"type": "STAMINA"}, "value": 4}]})
        self.assertEqual(it.stats, {"STAMINA": 4, "SPELL_HEALING_DONE": 37})
        self.assertEqual(it.effects, [])


if __name__ == "__main__":
    unittest.main()


class AddonGearTest(unittest.TestCase):
    def test_addon_equipped_becomes_worn_gear(self):
        from gearfinder.inventory import OwnedItem

        class Cache:
            def get_many(self, ids):
                return {2: blizz_item(2, "Boss Hat", "HEAD", {"INTELLECT": 20})}
        fdb = ForeverDB(FDB)
        eq = {"HEAD": OwnedItem(item_id=2, enchant=2544, name="Boss Hat", where="equipped", slot="HEAD"),
              "NECK": OwnedItem(item_id=999999, name="Unknown", where="equipped", slot="NECK")}
        gear, notes = U.addon_gear(fdb, character(), eq, Cache())
        self.assertEqual(list(gear), ["HEAD"])          # the unknown item is left out
        hat = gear["HEAD"]
        self.assertEqual((hat.id, hat.enchant, hat.where), (2, 2544, "equipped"))
        self.assertEqual(hat.stats.get("INTELLECT"), 20)


class VersionTest(unittest.TestCase):
    def test_changelog_gives_the_version_and_hides_admin_lines(self):
        from gearfinder import version as V
        ch = V.changes()
        self.assertTrue(ch and all(c["items"] for c in ch))
        self.assertRegex(ch[0]["version"], r"^\d+\.\d+\.\d+$")
        self.assertEqual(V.info()["version"], ch[0]["version"])
        everyone = V.info(admin=False)["changes"]
        self.assertFalse(any(i["admin"] for c in everyone for i in c["items"]))
        self.assertTrue(any(i["admin"] for c in ch for i in c["items"]))
        self.assertFalse(any(i["text"].startswith("Admins:") for c in ch for i in c["items"]))


class ItemWithoutBlizzardTest(unittest.TestCase):
    """Forever's own items: Blizzard's item API answers 404, WoWSims has the stats."""

    def setUp(self):
        self.old = U.SIM_STATS
        U.SIM_STATS = lambda iid: {"INTELLECT": 8, "SPELL_POWER": 16} if iid == 272411 else None
        self.fdb = SimpleNamespace(item=lambda iid: ["Arcanoweave Cloak", 3, 60, 65, 4, 1, 16] if iid == 272411 else None)

    def tearDown(self):
        U.SIM_STATS = self.old

    def test_built_from_foreverdb_and_wowsims(self):
        it = U.item_from(self.fdb, 272411, {"_error": 404})
        self.assertEqual((it.name, it.quality, it.kind, it.level, it.req_level),
                         ("Arcanoweave Cloak", "RARE", "BACK", 65, 60))
        self.assertEqual(it.stats, {"INTELLECT": 8, "SPELL_POWER": 16})
        self.assertIsNotNone(U.item_from(self.fdb, 272411, None))   # no API keys: same

    def test_unknown_everywhere(self):
        self.assertIsNone(U.item_from(self.fdb, 1, {"_error": 404}))

    def test_name_from_wowsims(self):
        old = U.SIM_NAME
        U.SIM_NAME = lambda iid: "Starsong Circlet"
        try:
            fdb = SimpleNamespace(item=lambda iid: [None, None, None, None, 4, 2, 1])
            self.assertEqual(U.item_from(fdb, 272411, {"_error": 404}).name, "Starsong Circlet")
        finally:
            U.SIM_NAME = old


class TierTokenTest(unittest.TestCase):
    """Tier pieces come from the token that's traded in for them (tier_tokens.json)."""

    def setUp(self):
        row = lambda name, inv, cls=4, sub=2: [name, None, 60, None, cls, sub, inv, 0, None]
        self.fdb = ForeverDB({
            "item": {"280977": row("Grovekeeper Cover", 1),          # druid, Warden helm
                     "280976": row("Grovekeeper Pauldrons", 3),       # Warden pauldrons
                     "280971": row("Grovekeeper Legguards", 7),       # leggings: no drop known
                     "279031": row("Corrupted Helm of the Warden", 0, 15, 0),
                     "279028": row("Corrupted Pauldrons of the Warden", 0, 15, 0)},
            "drop": {"279031": [[10184, 10000]], "279028": [[250077, 0]]},
            "npc": {"10184": ["Onyxia", None, 63, 63, 3], "250077": [None, None, None, None, None]},
            "loc": {"c10184": ["map", 249]},
        })
        self.char = character()
        self.s = U.Settings()
        self.f = U.SourceFinder(self.fdb, self.char, U.Market(), self.s)

    def test_the_bundled_file_links_tokens_and_pieces(self):
        t = U.tier()
        self.assertEqual(t["pieces"]["280977"]["token"], 279031)
        self.assertEqual(t["tokens"]["279031"]["classes"], [3, 8, 11])
        # every piece's token is in the file, and is for the piece's class
        for pid, p in t["pieces"].items():
            self.assertIn(p["cls"], t["tokens"][str(p["token"])]["classes"], pid)

    def test_onyxia_token_from_forever_data(self):
        src, = self.f.find(280977)
        self.assertEqual((src.instance, src.instance_kind, src.group), ("Onyxia's Lair", "raid", "raid"))
        self.assertIn("Corrupted Helm of the Warden", src.where)
        self.assertTrue(any(x.startswith("tier token") for x in src.flags))

    def test_forever_raid_token_from_wowhead(self):
        # ForeverDB has only an unnamed NPC for it: Wowhead's boss and rate are used
        src, = self.f.find(280976)
        self.assertEqual(src.instance, "Hyjal Summit")
        self.assertIn("Kathris", src.where)
        self.assertAlmostEqual(src.hours, self.s.raid_hours * self.s.raid_share / 0.5396, places=2)

    def test_no_known_drop_no_source(self):
        self.assertEqual(self.f.find(280971), [])

    def test_token_raid_off(self):
        f = U.SourceFinder(self.fdb, self.char, U.Market(), U.Settings(raids_off="Onyxia's Lair"))
        self.assertEqual(f.find(280977), [])
        f = U.SourceFinder(self.fdb, self.char, U.Market(), U.Settings(raids_off="Hyjal Summit"))
        self.assertEqual(f.find(280976), [])
        self.assertTrue(f.find(280977))

    def test_other_classes_never_see_it(self):
        mage = character()
        mage.cls_id = 8
        self.assertEqual(U.SourceFinder(self.fdb, mage, U.Market(), self.s).find(280977), [])
        self.assertFalse(U.usable(self.fdb, mage, 280977))
        self.assertTrue(U.usable(self.fdb, self.char, 280977))
        self.assertIn(280977, U.candidate_ids(self.fdb, self.char, set(), 5))
        self.assertNotIn(280977, U.candidate_ids(self.fdb, mage, set(), 5))
