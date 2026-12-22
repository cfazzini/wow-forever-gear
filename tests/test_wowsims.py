"""WoWSims integration, with a stand-in wowsimcli so no download is needed."""
import gzip
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from gearfinder import gear as G
from gearfinder import wowsims as W

# Stand-in wowsimcli: `siml print` copies the JSON through; `sim` scores the gear as
# 500 DPS + id/1000 per item, + 50 when an off hand is worn. TMI is 100 - id/1000.
FAKE_CLI = f"""#!{sys.executable}
import json, sys
a = sys.argv[1:]
if a[:2] == ["siml", "print"]:
    print(open(a[-1]).read()); sys.exit(0)
if a[0] == "sim":
    s = json.load(open(a[a.index("--infile") + 1]))
    items = s["player"]["equipment"]["items"]
    total = sum(i.get("id", 0) for i in items) / 1000
    dps = 500 + total + (50 if items[15].get("id") else 0)
    m = lambda v: {{"avg": v, "stdev": 10}}
    p = {{"dps": m(dps), "threat": m(2 * dps), "dtps": m(300 - total), "tmi": m(100 - total)}}
    out = {{"raidMetrics": {{"parties": [{{"players": [p]}}]}}}}
    json.dump(out, open(a[a.index("--outfile") + 1], "w")); sys.exit(0)
sys.exit(2)
"""

TREES = {"druid": [[101, 102, 103], [201, 202], [301, 302, 303]]}
SIMDB = {
    "items": {"1000": {"n": "Old Belt", "s": [], "p": 0},
              "2000": {"n": "Old Ring", "s": [], "p": 0},
              "3000": {"n": "Other Ring", "s": [], "p": 0},
              "4000": {"n": "Cape", "s": [7, 8], "p": 20},
              "5000": {"n": "Old Staff", "s": [], "p": 0},
              "6000": {"n": "Old Rod", "s": [], "p": 0},
              "6500": {"n": "Old Rose", "s": [], "p": 0},
              "9000": {"n": "New Belt", "s": [], "p": 0},
              "9100": {"n": "Big Staff", "s": [], "p": 0},
              "9200": {"n": "New Ring", "s": [], "p": 0},
              "9300": {"n": "Random Cloak", "s": [7], "p": 20},
              "9400": {"n": "New Forever Mace", "s": [], "p": 0,
                       "b": {"2": 10, "4": 21, "5": 21, "27": 50}, "d": 26.4, "e": 1}},
    "suffixes": {"7": {"n": "of Magic", "st": {"4": 8775, "5": 8775}},
                 "8": {"n": "of the Owl", "st": {"3": 6666, "13": 6666}}},
    "enchants": [55],
}
SPEC = {"settings": {"iterations": 25000},
        "player": {"race": "RaceWindshaperSkyborne", "class": "ClassDruid",
                   "talentsString": "555", "profession1": "Enchanting",
                   "profession2": "Leatherworking", "equipment": {"items": []},
                   "balanceDruid": {}}}


def raw_char(race="Night Elf", active_tree="Balance"):
    def eq(slot, iid, name, ench=None, bonus=None):
        d = {"slot": {"type": slot}, "item": {"id": iid}, "name": name}
        if ench:
            d["enchantments"] = [{"enchantment_id": ench,
                                  "enchantment_slot": {"type": "PERMANENT"}}]
        if bonus:
            d["bonus_list"] = bonus
        return d
    return {
        "profile": {"race": {"name": race}, "character_class": {"name": "Druid"}},
        "specializations": {"specialization_groups": [
            {"is_active": False, "specializations": [
                {"specialization": {"name": "Feral Combat"}, "spent_points": 31,
                 "talents": [{"talent": {"id": 201}, "talent_rank": 3}]}]},
            {"is_active": True, "specializations": [
                {"specialization": {"name": active_tree}, "spent_points": 7,
                 "talents": [{"talent": {"id": 101}, "talent_rank": 5},
                             {"talent": {"id": 103}, "talent_rank": 2}]},
                {"specialization": {"name": "Restoration"}, "spent_points": 3,
                 "talents": [{"talent": {"id": 302}, "talent_rank": 3}]}]}]},
        "professions": {"primaries": [{"profession": {"name": "Herbalism"}}]},
        "equipment": {"equipped_items": [
            eq("WAIST", 1000, "Old Belt", 55),
            eq("FINGER_1", 2000, "Old Ring"), eq("FINGER_2", 3000, "Other Ring"),
            eq("BACK", 4000, "Cape of the Owl"),
            eq("MAIN_HAND", 6000, "Old Rod", 99), eq("OFF_HAND", 6500, "Old Rose"),
            eq("HEAD", 7777, "Unknown Hat")]},
    }


def make_simdata(folder: Path) -> W.SimData:
    (folder / "specs").mkdir(parents=True)
    (folder / "meta.json").write_text(json.dumps({
        "version": "v0-test", "format": W.FORMAT,
        "specs": {"balance_druid": "druid/balance", "feral_bear_druid": "druid/feralbear"}}))
    (folder / "simdb.json.gz").write_bytes(gzip.compress(json.dumps(SIMDB).encode()))
    (folder / "talents.json").write_text(json.dumps(TREES))
    (folder / "specs" / "balance_druid.json").write_text(json.dumps(SPEC))
    bear = json.loads(json.dumps(SPEC))
    bear["player"]["talentsString"] = "-555"
    (folder / "specs" / "feral_bear_druid.json").write_text(json.dumps(bear))
    exe = folder / "wowsimcli"
    exe.write_text(FAKE_CLI)
    exe.chmod(0o755)
    return W.SimData(folder)


def cand(iid, name, slot, kind, hours=1.0):
    return {"item": {"id": iid, "name": name, "kind": kind}, "slot": slot, "hours": hours,
            "slot_name": slot, "gain": 1, "sources": [{"type": "ah", "where": "AH"}]}


def item(iid, name, kind, where="bags", **kw):
    return G.Item(id=iid, name=name, kind=kind, where=where, **kw)


class WowsimsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sd = make_simdata(Path(self.tmp.name) / "wowsims")

    def tearDown(self):
        self.tmp.cleanup()

    def test_talents_from_matching_group(self):
        self.assertEqual(W.talents_string(raw_char(), TREES["druid"], "balance_druid"),
                         "502--03")
        # the inactive feral group is used for a feral spec
        self.assertEqual(W.talents_string(raw_char(), TREES["druid"], "feral_bear_druid"),
                         "-3")
        # no group fits: None (the spec's preset talents are used)
        self.assertIsNone(W.talents_string(raw_char(), TREES["druid"], "dps_priest"))

    def test_preset_talents_when_none_fit(self):
        raw = raw_char()
        raw["specializations"]["specialization_groups"].pop(0)    # no feral group
        s, _, warn = W.character_settings(self.sd, "feral_bear_druid", raw)
        self.assertEqual(s["player"]["talentsString"], "-555")
        self.assertTrue(any("preset talents" in w for w in warn))

    def test_item_spec_suffix_and_enchant(self):
        self.assertEqual(W.item_spec(self.sd, 4000, "Cape of the Owl")[0],
                         {"id": 4000, "randomSuffix": 8})
        self.assertEqual(W.item_spec(self.sd, 4000, "Cape", bonus=[7])[0],
                         {"id": 4000, "randomSuffix": 7})       # suffix from bonus ids
        self.assertIn("random-suffix", W.item_spec(self.sd, 4000, "Cape")[1])
        self.assertIn("not in the WoWSims", W.item_spec(self.sd, 1234, "X")[1])
        self.assertEqual(W.item_spec(self.sd, 1000, "Old Belt", 55)[0],
                         {"id": 1000, "enchant": 55})
        self.assertEqual(W.item_spec(self.sd, 1000, "Old Belt", 99)[0], {"id": 1000})

    def test_suffix_stats(self):
        # 20 points x 0.8775 = 17.55 -> 18, healing = damage -> SPELL_POWER
        self.assertEqual(W.suffix_stats(self.sd, 4000, 7), {"SPELL_POWER": 18})
        self.assertEqual(W.suffix_stats(self.sd, 4000, 8), {"INTELLECT": 13, "SPIRIT": 13})

    def test_base_stats(self):
        self.assertEqual(W.base_stats(self.sd, 9400),
                         {"STAMINA": 10, "SPELL_POWER": 21, "ARMOR": 50, "DPS": 26.4})
        self.assertIsNone(W.base_stats(self.sd, 1000))      # no stats kept
        self.assertIsNone(W.base_stats(self.sd, 1234))      # unknown item

    def test_weapon_sets(self):
        def o(key, iid, kind, score=1):
            return {"key": key, "item": {"id": iid, "kind": kind}, "score": score}
        opts = [o("staff", 1, "TWO_HAND", 10), o("mace", 2, "ONE_HAND", 5),
                o("rod", 3, "MAIN_HAND_ONLY", 4), o("orb", 4, "OFF_HAND", 3),
                o("rose", 5, "OFF_HAND", 1)]
        sets = [(a["key"], b["key"] if b else None) for a, b in W.weapon_sets(opts)]
        self.assertEqual(set(sets), {("staff", None), ("mace", "orb"), ("mace", "rose"),
                                     ("rod", "orb"), ("rod", "rose")})
        self.assertEqual(sets[0], ("staff", None))           # best by weights first
        self.assertEqual(len(W.weapon_sets(opts, max_sets=2)), 2)
        # dual wield: a one-hander can go in the off hand too, but not with itself
        dw = [(a["key"], b["key"] if b else None) for a, b in W.weapon_sets(opts[1:3], True)]
        self.assertEqual(set(dw), {("mace", None), ("rod", "mace")})

    def test_rotation_settings(self):
        rot = {"priorityList": [], "valueVariables": [
            {"name": "Rip target CP", "value": {"const": {"val": "4"}}},
            {"name": "Rip minimum fight left", "value": {"const": {"val": "8s"}}},
            {"name": "Low mana", "value": {"const": {"val": "20%"}}},
            {"name": "Ready", "value": {"cmp": {}}}]}         # an expression: not a knob
        self.assertEqual([(v["name"], v["kind"]) for v in W.rotation_vars(rot)],
                         [("Rip target CP", "number"), ("Rip minimum fight left", "duration"),
                          ("Low mana", "percent")])
        s = {"player": {"rotation": rot}, "encounter": {"duration": 180}}
        W.apply_custom(s, {"vars": {"Rip target CP": "5"}, "duration": 300})
        self.assertEqual(W.rotation_vars(s["player"]["rotation"])[0]["value"], "5")
        self.assertEqual(s["encounter"]["duration"], 300.0)
        self.assertIsNone(W.check_var("duration", "500ms"))
        self.assertIsNotNone(W.check_var("number", "oops"))
        self.assertIsNotNone(W.check_var("percent", "20"))
        # saved per spec and applied when the spec is loaded; empty = back to default
        W.save_custom(self.sd, "balance_druid", {"duration": 240})
        self.assertEqual(W.load_custom(self.sd, "balance_druid"), {"duration": 240})
        W.save_custom(self.sd, "balance_druid", {})
        self.assertEqual(W.load_custom(self.sd, "balance_druid"), {})

    def test_character_settings(self):
        s, gear, warn = W.character_settings(self.sd, "balance_druid", raw_char())
        p = s["player"]
        self.assertEqual(p["race"], "RaceNightElf")
        self.assertEqual(p["talentsString"], "502--03")
        self.assertEqual(p["profession1"], "Herbalism")
        self.assertNotIn("profession2", p)
        self.assertEqual(gear["WAIST"], {"id": 1000, "enchant": 55})
        self.assertNotIn("HEAD", gear)
        self.assertTrue(any("Unknown Hat" in w for w in warn))
        self.assertTrue(any("Old Rod" in w and "enchant" in w for w in warn))

    def test_spec_for_and_metric(self):
        self.assertEqual(W.spec_for("Druid", "caster"), "balance_druid")
        self.assertEqual(W.spec_for("Druid", "feral"), "feral_cat_druid")
        self.assertEqual(W.spec_for("Druid", "tank"), "feral_bear_druid")
        self.assertIsNone(W.spec_for("Druid", "healer"))
        self.assertEqual(W.default_metric("feral_bear_druid"), "tmi")
        self.assertEqual(W.default_metric("feral_bear_druid", "tps"), "tps")
        self.assertEqual(W.default_metric("balance_druid", "tps"), "dps")

    def test_variants(self):
        simmer = W.Simmer(self.sd, "balance_druid", raw_char())
        try:
            kinds = {"MAIN_HAND": "ONE_HAND"}
            ring = simmer.variants(cand(9200, "New Ring", "FINGER_1", "FINGER"), kinds)
            self.assertEqual([sl for sl, _ in ring], ["FINGER_1", "FINGER_2"])
            belt = dict(simmer.variants(cand(9000, "New Belt", "WAIST", "WAIST"), kinds))
            self.assertEqual(belt["WAIST"]["WAIST"], {"id": 9000, "enchant": 55})
            staff = dict(simmer.variants(cand(9100, "Big Staff", "MAIN_HAND", "TWO_HAND"),
                                         kinds))["MAIN_HAND"]
            self.assertEqual(staff["MAIN_HAND"], {"id": 9100})
            self.assertNotIn("OFF_HAND", staff)
        finally:
            simmer.close()

    def _char(self):
        Gs = SimpleNamespace
        return Gs(gear={"WAIST": item(1000, "Old Belt", "WAIST", "equipped", enchant=55),
                        "FINGER_1": item(2000, "Old Ring", "FINGER", "equipped"),
                        "FINGER_2": item(3000, "Other Ring", "FINGER", "equipped"),
                        "MAIN_HAND": item(6000, "Old Rod", "ONE_HAND", "equipped"),
                        "OFF_HAND": item(6500, "Old Rose", "OFF_HAND", "equipped")})

    @unittest.skipIf(os.name == "nt", "stand-in CLI is a POSIX script")
    def test_sim_and_attach(self):
        char = self._char()
        cands = [cand(9000, "New Belt", "WAIST", "WAIST", 2.0),
                 cand(9100, "Big Staff", "MAIN_HAND", "TWO_HAND", 0.5),
                 cand(9200, "New Ring", "FINGER_1", "FINGER", 1.0),
                 cand(9300, "Random Cloak", "BACK", "BACK")]
        sim = W.sim_candidates(self.sd, "balance_druid", raw_char(), char, cands, 100,
                               items=char.gear)
        r = sim["results"]
        self.assertEqual(r[9000]["delta"], 8.0)            # 9000 - 1000 = +8
        self.assertEqual(r[9000]["per_hour"], 4.0)
        self.assertEqual(r[9100]["delta"], 3.1 - 6.5 - 50)  # loses the off hand
        self.assertEqual(r[9200]["slot"], "FINGER_1")      # replaces the weaker ring
        self.assertEqual(r[9200]["replaces"], "Old Ring")
        self.assertEqual(r[9300]["status"], "skipped")
        res = {"ranked": cands[:], "biggest": [cands[1]], "slots": []}
        W.attach(res, sim)
        self.assertEqual([c["item"]["id"] for c in res["sim_ranked"]], [9200, 9000, 9100])
        self.assertEqual(res["sim"]["skipped"], 1)
        self.assertTrue(res["sim"]["higher_is_better"])

    @unittest.skipIf(os.name == "nt", "stand-in CLI is a POSIX script")
    def test_lower_is_better_metric(self):
        char = self._char()
        sim = W.sim_candidates(self.sd, "feral_bear_druid", raw_char(), char,
                               [cand(9000, "New Belt", "WAIST", "WAIST")], 100,
                               items=char.gear, metric="tmi")
        r = sim["results"][9000]
        self.assertEqual(r["delta"], 8.0)                  # TMI went down by 8: a gain
        self.assertEqual(r["metrics"]["tmi"], -8.0)
        self.assertFalse(sim["higher_is_better"])

    @unittest.skipIf(os.name == "nt", "stand-in CLI is a POSIX script")
    def test_optimize_owned(self):
        char = self._char()
        staff = item(9100, "Big Staff", "TWO_HAND", "bank")
        belt = item(9000, "New Belt", "WAIST", "bags")
        bad_ring = item(1500, "Bad Ring", "FINGER", "bags")       # not in the sim's db
        pool = [staff, belt, bad_ring] + list(char.gear.values())
        simmer = W.Simmer(self.sd, "balance_druid", raw_char(), 100, char.gear)
        try:
            best, r, changes = W.optimize_owned(simmer, dict(char.gear), pool, False)
        finally:
            simmer.close()
        self.assertIs(best["WAIST"], belt)                 # +8 DPS
        self.assertEqual(best["MAIN_HAND"].id, 6000)       # the staff costs the off hand
        self.assertEqual(best["OFF_HAND"].id, 6500)
        self.assertEqual(changes, ["WAIST"])
        self.assertAlmostEqual(r["value"], 500 + (9000 + 2000 + 3000 + 6000 + 6500) / 1000 + 50,
                               places=2)


if __name__ == "__main__":
    unittest.main()


class DbLayoutTest(unittest.TestCase):
    """WoWSims moved enchant and random suffix stats from a plain `stats` list into
    `unitStats.stats`: both layouts give the same trimmed data."""
    STATS = [0, 0, 0, 0, 30, 30] + [0] * 34

    def db(self, new):
        st = (lambda v: {"unitStats": {"stats": v}}) if new else (lambda v: {"stats": v})
        return {"items": [], "enchants": [{"effectId": 2504, "name": "Enchant Weapon - Spell Power",
                                          "type": 13, "quality": 3, **st(self.STATS)}],
                "randomSuffixes": [{"id": 12718, "name": "of the Eagle", **st([0, 0, 6666, 6666] + [0] * 36)}]}

    def test_old_and_new_layouts(self):
        for new in (False, True):
            en = W._slim_enchants(self.db(new))
            self.assertEqual(en["2504"]["st"], {"4": 30, "5": 30}, new)
            sl = W._slim_db(self.db(new))
            self.assertEqual(sl["suffixes"]["12718"]["st"], {"2": 6666, "3": 6666}, new)


class StaleDataTest(unittest.TestCase):
    def test_stale_version(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d)
            self.assertIsNone(W.stale_version(f))                       # not installed
            (f / "meta.json").write_text(json.dumps({"format": W.FORMAT - 1, "version": "v1.0.85"}))
            self.assertIsNone(W.stale_version(f))                       # no wowsimcli
            W._exe(f).write_text("")
            self.assertEqual(W.stale_version(f), "v1.0.85")
            (f / "meta.json").write_text(json.dumps({"format": W.FORMAT, "version": "v1.0.85"}))
            self.assertIsNone(W.stale_version(f))                       # current


class FakePlanSimmer(W.Simmer):
    """A Simmer whose "sim" adds up item values, so plans can be checked without
    wowsimcli. Ring 21 is worth 1 more in FINGER_1 than in FINGER_2."""
    VALUE = {1: 0, 2: 0, 20: 10, 21: 6, 30: 4}

    def __init__(self, sd, gear):
        self.sd, self.spec, self.iterations, self.metric = sd, "balance_druid", 10, "dps"
        self.gear, self.warnings, self.runs = gear, [], 0

    def run(self, gear):
        self.runs += 1
        v = 100 + sum(self.VALUE.get(g["id"], 0) for g in gear.values() if g)
        v += 1 if (gear.get("FINGER_1") or {}).get("id") == 21 else 0
        return {"value": v, "se": 0.1, "metrics": {}, "warnings": []}

    def close(self):
        pass


class PlanTest(unittest.TestCase):
    def test_plan_stacks_picks_and_splits_rings(self):
        sd = SimpleNamespace(items={str(i): {"s": 0} for i in (20, 21, 30)}, enchants={})
        base = {"FINGER_1": G.Item(1, "Old Ring", kind="FINGER"),
                "FINGER_2": G.Item(2, "Old Ring 2", kind="FINGER")}
        sim = FakePlanSimmer(sd, {"FINGER_1": {"id": 1}, "FINGER_2": {"id": 2}})
        row = lambda iid, name, slot, h: {"item": {"id": iid, "name": name, "kind": "FINGER"},
                                         "slot": slot, "hours": h}
        out = W.sim_plan(sim, [row(20, "Big Ring", "FINGER_1", 1),
                               row(21, "Ring", "FINGER_1", 2),
                               row(99, "Unknown", "HEAD", 1)], base)
        a, b, c = out["steps"]
        self.assertEqual((a["slot"], a["delta"]), ("FINGER_1", 10))
        # ring 21 would rather be in FINGER_1, but the plan already put a ring there
        self.assertEqual((b["slot"], b["delta"], b["replaces"]), ("FINGER_2", 6, "Old Ring 2"))
        self.assertEqual(c["status"], "skipped")
        self.assertEqual((out["baseline"]["value"], out["final"]["value"]), (100, 116))
        self.assertEqual((out["delta"], out["hours"]), (16, 3))

    def test_enchants_go_on_whatever_the_plan_leaves(self):
        sd = SimpleNamespace(items={"20": {"s": 0}}, enchants={7, 8},
                             enchant_info={"7": {"n": "Spell Power"}, "8": {"n": "Big Hit"}})

        class EnchantSimmer(FakePlanSimmer):
            def run(self, gear):
                r = super().run(gear)
                r["value"] += sum(5 for g in gear.values() if g and g.get("enchant") == 7)
                return r
        base = {"MAIN_HAND": G.Item(1, "Old Staff", kind="TWO_HAND"),
                "HEAD": G.Item(2, "Old Hat", kind="HEAD")}
        sim = EnchantSimmer(sd, {"MAIN_HAND": {"id": 1}, "HEAD": {"id": 2}})
        seen = []

        def problem(sl, eid, it):
            seen.append((sl, it["name"] if isinstance(it, dict) else it.name))
            return "two-hand only" if eid == 8 else None
        out = W.sim_plan(sim, [{"item": {"id": 20, "name": "New Staff", "kind": "TWO_HAND"},
                                "slot": "MAIN_HAND", "hours": 1}], base,
                         enchants={"MAIN_HAND": 7, "HEAD": 8, "CHEST": 7}, enchant_problem=problem)
        item, mh, head, chest = out["steps"]
        self.assertEqual(item["kind"], "item")
        # the enchant goes on the staff the plan put there, not the old one
        self.assertEqual((mh["kind"], mh["status"], mh["on"], mh["delta"]), ("enchant", "ok", "New Staff", 5))
        self.assertIn(("MAIN_HAND", "New Staff"), seen)
        self.assertEqual((head["status"], head["reason"]), ("skipped", "two-hand only"))
        self.assertEqual(chest["status"], "skipped")      # nothing worn there
        self.assertEqual((out["delta"], out["hours"]), (15, 1))


class TemplateTest(unittest.TestCase):
    """Our own setups for specs WoWSims ships no .siml for: each is a spec the finder
    sims, and the site's JSON files around it become .siml files of the right kind."""

    def test_every_template_is_a_simmed_spec(self):
        specs = set(W.SPEC_FOR.values())
        for tpl in W.TEMPLATES.glob("*/*/defaults.siml"):
            spec = next(ln.split()[1] for ln in tpl.read_text().splitlines() if ln.startswith("spec "))
            self.assertIn(spec, specs, tpl)
            self.assertIn(spec, W.SPEC_LABELS, tpl)

    def test_json_files_become_siml(self):
        self.assertEqual(W._siml_target("ui/specs/rogue/dps/apls/default.apl.json"),
                         ("apl", "ui/specs/rogue/dps/apls/default.apl.siml"))
        self.assertEqual(W._siml_target("ui/specs/mage/dps/gear_sets/preraid.gear.json"),
                         ("gear", "ui/specs/mage/dps/gear_sets/preraid.gear.siml"))
        self.assertEqual(W._siml_target("ui/specs/warlock/dps/builds/destro.build.json"),
                         ("siml", "ui/specs/warlock/dps/builds/destro.siml"))


class SimHubTest(unittest.TestCase):
    """Sims handed to a worker on another computer, and the site taking over when
    no worker is there or one stops answering."""

    def setUp(self):
        from gearfinder import simhub
        self.simhub = simhub
        self.hub = simhub.SimHub()
        self.sd = SimpleNamespace(version="v9", exe="/nonexistent/wowsimcli")
        self.worker = {"id": "w1", "name": "Desktop"}
        self.local = []
        self._orig = W.run_local
        W.run_local = lambda exe, setups, progress=None: (
            self.local.extend(setups) or [{"result": {"here": s["n"]}} for s in setups])

    def tearDown(self):
        W.run_local = self._orig

    def _serve(self, answer, stop_after=None, info=None):
        """A worker thread: takes sims and answers them (until stop_after batches)."""
        def loop():
            n = 0
            while stop_after is None or n < stop_after:
                got = self.hub.take(self.worker, info or {"version": "v9", "slots": 2}, "v9", wait=2)
                if got["jobs"]:
                    self.hub.finish(self.worker, [{"id": j["id"], **answer(j["setup"])} for j in got["jobs"]])
                    n += 1
        t = threading.Thread(target=loop, daemon=True)
        t.start()
        return t

    def test_no_worker_runs_here(self):
        out = self.hub.run_batch(self.sd, [{"n": 1}, {"n": 2}])
        self.assertEqual([o["result"]["here"] for o in out], [1, 2])

    def test_worker_runs_them_in_order(self):
        self.hub.take(self.worker, {"version": "v9", "slots": 2}, "v9", wait=0)   # connects
        self._serve(lambda st: {"result": {"there": st["n"]}, "stderr": ""})
        seen = []
        out = self.hub.run_batch(self.sd, [{"n": i} for i in range(20)],
                                 progress=lambda d, n: seen.append(d))
        self.assertEqual([o["result"]["there"] for o in out], list(range(20)))
        self.assertEqual(self.local, [])
        self.assertEqual(seen[-1], 20)
        self.assertEqual(self.hub.status("v9")[0]["sims"], 20)

    def test_worker_that_stops_is_taken_over(self):
        self.hub.take(self.worker, {"version": "v9", "slots": 1}, "v9", wait=0)
        self._serve(lambda st: {"result": {"there": st["n"]}}, stop_after=1,
                    info={"version": "v9", "slots": 1})
        old = self.simhub.ALIVE
        self.simhub.ALIVE = 3
        try:
            out = self.hub.run_batch(self.sd, [{"n": i} for i in range(10)])
        finally:
            self.simhub.ALIVE = old
        there = [o["result"].get("there") for o in out]
        here = [o["result"].get("here") for o in out]
        self.assertEqual(there[:4], [0, 1, 2, 3])                 # 4 per slot, one batch
        self.assertEqual(here[4:], list(range(4, 10)))

    def test_other_version_gets_no_sims(self):
        got = self.hub.take(self.worker, {"version": "v8", "slots": 4}, "v9", wait=0)
        self.assertEqual(got, {"version": "v9", "jobs": []})
        out = self.hub.run_batch(self.sd, [{"n": 1}])            # not a usable worker
        self.assertEqual(out[0]["result"]["here"], 1)

    def test_only_the_worker_that_took_a_sim_answers_it(self):
        self.hub.take(self.worker, {"version": "v9", "slots": 1}, "v9", wait=0)
        res = {}
        t = threading.Thread(target=lambda: res.update(out=self.hub.run_batch(self.sd, [{"n": 5}])))
        t.start()
        got = self.hub.take(self.worker, {"version": "v9", "slots": 1}, "v9", wait=2)
        other = {"id": "w2", "name": "Other"}
        self.assertEqual(self.hub.finish(other, [{"id": got["jobs"][0]["id"], "result": {"x": 1}}]), 0)
        self.assertEqual(self.hub.finish(self.worker, [{"id": got["jobs"][0]["id"], "result": {"x": 2}}]), 1)
        t.join(5)
        self.assertEqual(res["out"][0]["result"], {"x": 2})


class PrefetchTest(unittest.TestCase):
    def test_prefetch_fills_the_cache_and_skips_failures(self):
        calls = []

        def batch(sd, setups, progress=None):
            calls.append(len(setups))
            return [{"error": "nope"} if s["n"] == 2 else
                    {"result": {"raidMetrics": {"parties": [{"players": [{"dps": {"avg": s["n"]}}]}]}}}
                    for s in setups]
        s = W.Simmer.__new__(W.Simmer)
        s.sd, s.iterations, s.metric, s.runs, s._cache = None, 10, "dps", 0, {}
        s.settings = {"player": {}}
        orig = W.run_batch, W._with_gear
        W.run_batch = batch
        W._with_gear = lambda settings, gear, it: {"n": gear["HEAD"]}
        try:
            s.prefetch([{"HEAD": 1}, {"HEAD": 2}, {"HEAD": 3}, {"HEAD": 1}])
            self.assertEqual(calls, [3])                       # once, without the repeat
            self.assertEqual(s.run({"HEAD": 3})["value"], 3)   # from the cache
            self.assertEqual(calls, [3])
            with self.assertRaises(RuntimeError):
                s.run({"HEAD": 2})                             # tried again, same error
        finally:
            W.run_batch, W._with_gear = orig


class StatWeightTest(unittest.TestCase):
    """Stat weights measured with one sim per stat, scaled to the standard points."""

    def test_measure_weights(self):
        # a stand-in sim: 500 DPS + 0.8 per spell damage + 0.2 per intellect + 1.0 per hit
        per = {5: 0.8, 3: 0.2, 17: 1.0}

        def batch(sd, setups, progress=None):
            out = []
            for st in setups:
                bonus = (st["player"].get("bonusStats") or {}).get("stats") or []
                dps = 500 + sum(v * per.get(i, 0) for i, v in enumerate(bonus))
                out.append({"result": {"raidMetrics": {"parties": [{"players": [{"dps": {"avg": dps}}]}]}}})
            return out
        simmer = W.Simmer.__new__(W.Simmer)
        simmer.sd, simmer.metric, simmer.gear = SimpleNamespace(version="v9"), "dps", {}
        simmer.settings = {"player": {}}
        orig = W.run_batch, W._with_gear
        W.run_batch = batch
        W._with_gear = lambda settings, gear, it: {"player": {}}
        try:
            m = W.measure_weights(simmer, "caster", ["NATURE"])
        finally:
            W.run_batch, W._with_gear = orig
        p = m["per_point"]
        self.assertAlmostEqual(p["SPELL_DAMAGE_DONE"], 0.8)
        self.assertAlmostEqual(p["INTELLECT"], 0.2)
        self.assertAlmostEqual(p["HIT_RATING"], 1.0)
        self.assertEqual(p["SPIRIT"], 0)
        self.assertIn("BONUS_STAT_NATURE_DAMAGE_DONE", p)
        self.assertEqual(m["base"], 500)

    def test_measured_overrides_keep_the_points_scale(self):
        o = G.measured_overrides("caster", {"SPELL_DAMAGE_DONE": 0.8, "INTELLECT": 0.2,
                                            "HIT_RATING": 1.0, "SPIRIT": -0.01},
                                 G.Ratings(hit=10, crit=14))
        self.assertEqual(o["SPELL_DAMAGE_DONE"], 1.0)          # the anchor keeps 1.0
        self.assertEqual(o["SPELL_POWER"], 1.0)
        self.assertEqual(o["INTELLECT"], 0.25)
        self.assertEqual(o["SPIRIT"], 0)                       # noise below zero: nothing
        self.assertEqual(o["hit_pct"], 12.5)                   # 1.25 per rating x 10 rating
        w = G.weights_for("caster", G.Ratings(hit=10, crit=14), o, cls="Druid")
        self.assertAlmostEqual(w["HIT_RATING"], 1.25)
        self.assertAlmostEqual(w["SPELL_HIT_PCT"], 12.5)
        self.assertIsNone(G.measured_overrides("caster", {"SPELL_DAMAGE_DONE": 0}))
        melee = G.measured_overrides("melee_agi", {"AGILITY": 2.0, "ATTACK_POWER": 0.8})
        self.assertEqual((melee["ATTACK_POWER"], melee["WEAPON_DPS"]), (0.4, 5.6))


class TalentTreeTest(unittest.TestCase):
    """The talents page's trees and its build checker."""
    TREES = W.slim_trees([
        {"name": "Balance", "talents": [
            {"fancyName": "Starlight Wrath", "location": {"rowIdx": 0, "colIdx": 1}, "maxPoints": 5, "definitionId": 1},
            {"fancyName": "Nature's Grasp", "location": {"rowIdx": 0, "colIdx": 2}, "maxPoints": 1, "definitionId": 2},
            {"fancyName": "Improved Grasp", "location": {"rowIdx": 1, "colIdx": 2}, "maxPoints": 4, "definitionId": 3,
             "prereqLocation": {"rowIdx": 0, "colIdx": 2}}]},
        {"name": "Feral", "talents": [
            {"fancyName": "Ferocity", "location": {"rowIdx": 0, "colIdx": 1}, "maxPoints": 5, "definitionId": 4}]},
    ])

    def test_slim(self):
        t = self.TREES[0]["talents"][2]
        self.assertEqual((t["name"], t["row"], t["col"], t["max"], t["pre"]), ("Improved Grasp", 1, 2, 4, [0, 2]))

    def test_good_builds_are_tidied(self):
        self.assertEqual(W.check_talents(self.TREES, "514-5", 20), "514-5")
        self.assertEqual(W.check_talents(self.TREES, "500-0", 20), "5")
        self.assertEqual(W.check_talents(self.TREES, "", 20), "")

    def test_bad_builds_say_why(self):
        for text, why in [("6", "only 5 ranks"), ("401", "needs 5 points"),
                          ("504", "needs all of Nature's Grasp"), ("5-5", "the character has 8"),
                          ("5x", "look like"), ("1-1-1", "look like"), ("0000", "only 3 talents")]:
            with self.assertRaises(ValueError) as cm:
                W.check_talents(self.TREES, text, 8)
            self.assertIn(why, str(cm.exception), text)

    def test_saved_build_is_simmed(self):
        sd = SimpleNamespace(talents={"druid": [[1, 2, 3], [4]]},
                             spec_settings=lambda spec: {"player": {"talentsString": "preset"}},
                             items={}, enchants=set())
        raw = {"profile": {"character_class": {"name": "Druid"}}}
        s, _, _ = W.character_settings(sd, "balance_druid", {**raw, "_talents": {"balance_druid": "514"}}, {})
        self.assertEqual(s["player"]["talentsString"], "514")


class TalentTipTest(unittest.TestCase):
    """Talent tooltips: WoWSims' text-and-formula pieces as the game's text."""

    def test_formulas(self):
        dmg = ["Deals ", {"abs": True, "n": {"fx": {"b": -421, "c": 1, "s": [{"a": [0.5, {"v": "SPS"}], "o": "*"}]}}, "p": 0},
               " damage, ", {"n": {"a": [{"a": [{"v": "PL"}, 26], "o": "-"}, 1.5], "o": "*"}, "p": 0}, " more at your level."]
        self.assertEqual(W.tip_text(dmg), "Deals 421 damage, 51 more at your level.")
        self.assertEqual(W.tip_text([{"n": {"fx": {"b": 35}}, "p": 2}, "% of base mana"]), "35% of base mana")
        self.assertEqual(W.tip_text([{"n": {"a": [{"t": 1}, 10, 4], "o": "cond"}, "p": 0}]), "4")

    def test_talent_tip(self):
        tips = {"7": {"n": "Grace", "i": "spell_x", "r": "Rank 1", "h": [[["10 Mana"], ["Instant"]]],
                      "x": [["One"], ["Two"]]}}
        t = W._talent_tip(tips, 7)
        self.assertEqual(t["ranks"], ["One", "Two"])
        self.assertEqual(t["head"], [["10 Mana", "Instant"]])
        self.assertTrue(t["icon"].endswith("/spell_x.jpg"))
        self.assertEqual(W._talent_tip({}, 8), {"icon": None, "ranks": [], "head": [], "kind": ""})
