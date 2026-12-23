"""Bags and bank: the addon's SavedVariables, /gfs export, best owned set, specs, config."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from gearfinder import config as C
from gearfinder import gear as G
from gearfinder import inventory as I
from gearfinder import profiteer as P
from gearfinder import upgrades as U

SAVED = r'''
GearFinderSyncDB = {
	["version"] = 1,
	["chars"] = {
		["Player-1-0ABC"] = {
			["name"] = "Fuzz",
			["fullName"] = "Fuzz Dio",
			["class"] = "DRUID",
			["level"] = 60,
			["bagsTime"] = 1797550000,
			["bankTime"] = 1797540000,
			["equipped"] = {
				["HEAD"] = "item:252561::::::::60::::~Living Crown",
			},
			["bags"] = {
				"item:252486:2544:::::::60::::~Ironfeather Leggings", -- [1]
				"item:13386::::::::60::::1:13053~Archivist Cape of Magic", -- [2]
			},
			["bank"] = {
				"item:12776::::::-13087:::60::::~Enchanted \"Battle\" Hammer", -- [1]
			},
			["sets"] = {
				{
					["name"] = "Boomkin",
					["items"] = {
						["HEAD"] = "item:252561::::::::60::::~Living Crown",
						["LEGS"] = "item:252486:2544:::::::60::::~Ironfeather Leggings",
						["OFF_HAND"] = "",
					},
				}, -- [1]
			},
			["currency"] = {
				[226404] = {
					["bags"] = 31,
					["bank"] = 12,
				},
			},
		},
		["Player-1-0DEF"] = {
			["name"] = "Other",
			["bags"] = {},
		},
	},
}
'''


class InventoryTest(unittest.TestCase):
    def test_parse_lua(self):
        d = I.parse_lua('X = { 1, 2, ["a"] = { b = true, c = nil }, -- note\n "s\\n" }\nY = 2.5')
        self.assertEqual(d["Y"], 2.5)
        self.assertEqual(d["X"][1], 1)
        self.assertEqual(d["X"]["a"], {"b": True, "c": None})
        self.assertEqual(d["X"][3], "s\n")
        self.assertEqual(I.parse_lua("Z = {[1] = 'a', [2] = 'b'}")["Z"], ["a", "b"])

    def test_parse_entry(self):
        it = I.parse_entry("item:13386::::::::60::::1:13053~Archivist Cape of Magic", "bags")
        self.assertEqual((it.item_id, it.enchant, it.bonus), (13386, 0, [13053]))
        it = I.parse_entry("item:12776:1900:::::-13087:::60::::~X", "bank")
        self.assertEqual((it.item_id, it.enchant, it.bonus), (12776, 1900, [13087]))
        self.assertIsNone(I.parse_entry("garbage", "bags"))

    def test_saved_variables(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / I.SV_NAME
            p.write_text(SAVED)
            invs = I.read_saved_variables(p)
        fuzz = next(i for i in invs if i.name == "Fuzz Dio")
        self.assertEqual([x.item_id for x in fuzz.bags], [252486, 13386])
        self.assertEqual(fuzz.bags[0].enchant, 2544)
        self.assertEqual(fuzz.bank[0].name, 'Enchanted "Battle" Hammer')
        self.assertEqual(fuzz.equipped["HEAD"].item_id, 252561)
        self.assertEqual(fuzz.updated, 1797550000)
        self.assertEqual(fuzz.currency, {226404: 43})
        boom = fuzz.sets["Boomkin"]
        self.assertEqual((boom["LEGS"].item_id, boom["LEGS"].enchant), (252486, 2544))
        self.assertIsNone(boom["OFF_HAND"])                 # the set leaves it empty
        self.assertNotIn("CHEST", boom)                     # ignored: keeps what you wear
        self.assertTrue(I.matches(fuzz, "Fuzz Dio", "fuzz-dio"))
        other = next(i for i in invs if i.name == "Other")
        self.assertFalse(I.matches(other, "Fuzz Dio", "fuzz-dio"))
        # the client may give the first name only
        self.assertTrue(I.matches(I.Inventory(name="Fuzz"), "Fuzz Dio", "fuzz-dio"))

    def test_export_and_store(self):
        text = ("GFS1;Fuzz Dio;DRUID;60;1797550000;1797540000\n"
                "E;HEAD;item:252561::::::::60::::~Living Crown\n"
                "B;;item:252486::::::::60::::~Ironfeather Leggings\n"
                "K;;item:12776::::::::60::::~Enchanted Battlehammer\n"
                "C;226404;20;5\n"
                "S;Bear Tank;LEGS;item:252486::::::::60::::~Ironfeather Leggings\n"
                "S;Bear Tank;OFF_HAND;\n")
        inv = I.parse_export(text)
        self.assertEqual((len(inv.bags), len(inv.bank)), (1, 1))
        self.assertEqual(inv.currency, {226404: 25})
        self.assertEqual(inv.sets["Bear Tank"]["LEGS"].item_id, 252486)
        self.assertIsNone(inv.sets["Bear Tank"]["OFF_HAND"])
        self.assertEqual(inv.bank[0].where, "bank")
        with self.assertRaises(ValueError):
            I.parse_export("hello")
        with tempfile.TemporaryDirectory() as d:
            store = I.InventoryStore(Path(d), saved_variables=str(Path(d) / "none.lua"))
            store.save_paste("fuzz-dio", text)
            got = store.load("fuzz-dio", "Fuzz Dio")
            self.assertEqual(got.bank[0].item_id, 12776)
            self.assertEqual(got.currency, {226404: 25})
            self.assertEqual(got.summary()["currency"], {"226404": 25})
            self.assertEqual(got.sets["Bear Tank"]["LEGS"].item_id, 252486)
            self.assertIsNone(got.sets["Bear Tank"]["OFF_HAND"])
            self.assertEqual(got.summary()["sets"], ["Bear Tank"])
            self.assertIsNone(store.load("someone-else", "Someone Else"))


class SwapPoolTest(unittest.TestCase):
    def test_set_pieces_leave_the_pool_and_worn_joins_it(self):
        helm, legs, old_legs, ring = (G.Item(1, "Helm", kind="HEAD"), G.Item(2, "Set Legs", kind="LEGS"),
                                      G.Item(3, "Worn Legs", kind="LEGS"), G.Item(4, "Ring", kind="FINGER"))
        worn = {"HEAD": helm, "LEGS": old_legs}
        now = {"HEAD": helm, "LEGS": legs}                 # the set keeps the helm, swaps the legs
        pool = U.swap_pool([legs, ring], worn, now)
        self.assertEqual(sorted(it.id for it in pool), [3, 4])


def char_with(gear, cls_id=11):
    return SimpleNamespace(gear=gear, cls_id=cls_id)


class BestSetTest(unittest.TestCase):
    W = {"INTELLECT": 1.0, "SPELL_POWER": 1.0, "WEAPON_DPS": 0}

    def it(self, iid, kind, sp, where="bags"):
        return G.Item(id=iid, name=f"i{iid}", kind=kind, stats={"SPELL_POWER": sp}, where=where)

    def test_slots_rings_and_weapons(self):
        worn = {"LEGS": self.it(1, "LEGS", 10, "equipped"),
                "FINGER_1": self.it(2, "FINGER", 5, "equipped"),
                "FINGER_2": self.it(3, "FINGER", 8, "equipped"),
                "MAIN_HAND": self.it(4, "ONE_HAND", 20, "equipped"),
                "OFF_HAND": self.it(5, "OFF_HAND", 10, "equipped")}
        legs = self.it(10, "LEGS", 30)
        ring = self.it(11, "FINGER", 9)
        dup = self.it(3, "FINGER", 8)                    # a second copy of a unique ring
        staff = self.it(12, "TWO_HAND", 25, "bank")       # 25 < 20 + 10: keep 1H + OH
        best = U.best_set(char_with(worn), [legs, ring, dup, staff], self.W)
        self.assertIs(best["LEGS"], legs)
        self.assertIs(best["FINGER_2"], worn["FINGER_2"])  # stays in its slot
        self.assertIs(best["FINGER_1"], ring)             # replaces the weaker ring
        self.assertIs(best["MAIN_HAND"], worn["MAIN_HAND"])
        big = self.it(13, "TWO_HAND", 40, "bank")
        best = U.best_set(char_with(worn), [big], self.W)
        self.assertIs(best["MAIN_HAND"], big)
        self.assertIsNone(best["OFF_HAND"])

    def test_ties_keep_what_you_wear(self):
        worn = {"HEAD": self.it(1, "HEAD", 10, "equipped")}
        best = U.best_set(char_with(worn), [self.it(2, "HEAD", 10)], self.W)
        self.assertIs(best["HEAD"], worn["HEAD"])


class SpecTest(unittest.TestCase):
    def test_druid_specs(self):
        labels = [o["label"] for o in G.spec_options("Druid")]
        self.assertEqual(labels, ["Balance", "Feral (cat)", "Feral (bear tank)", "Restoration"])
        self.assertEqual(G.role_from_spec("Druid", "balance"), "caster")
        self.assertEqual(G.role_from_spec("Druid", "feral"), "feral")
        self.assertEqual(G.role_from_spec("Druid", "bear"), "tank")
        self.assertEqual(G.role_from_spec("Druid", "cat"), "feral")
        self.assertEqual(G.role_from_spec("Druid", "resto"), "healer")
        self.assertIsNone(G.role_from_spec("Druid", "shadow"))


class ConfigTest(unittest.TestCase):
    def test_own_config_only(self):
        with tempfile.TemporaryDirectory() as d:
            cfgp = Path(d) / "config.toml"
            cfgp.write_text('[blizzard]\nclient_id = "abc"\nclient_secret = "xyz"\nregion = "eu"\n'
                            '[prices]\nforever_profiteer = false\n[gear]\ngold_per_hour = 80\n')
            cfg = C.load(cfgp)
            self.assertEqual((cfg.client_id, cfg.client_secret, cfg.region), ("abc", "xyz", "eu"))
            self.assertFalse(cfg.profiteer)
            self.assertEqual(cfg.extra["gold_per_hour"], 80)
            cfgp.write_text("")
            self.assertTrue(C.load(cfgp).profiteer)       # on by default


BIS_PAGE = r"""<html><head><title>Resto BiS - WoW: Forever - Wowhead</title></head><body><script>
WH.Gatherer.addData(3, 16, {"900":{"name_enus":"New Crown","quality":4,"icon":"inv_crown",
 "jsonequip":{"int":18,"spi":14,"splheal":48,"splpwr":25,"slotbak":1,"reqlevel":60}}});
var markup = "[tabs name=gear-sets]\r\n[tab name=\"Phase 1 BiS\"]\r\n[gear-planner=druid\/x]\r\n[tabs name=s0]\r\n[tab name=Gear]\r\n[table class=grid]\r\n[tr=header][td]Slot[\/td][td]Name[\/td][td]Source[\/td][\/tr]\r\n[tr][td]Head[\/td][td][item=900][\/td][td]Unknown[\/td][\/tr]\r\n[tr][td]Ring 2[\/td][td][item=901][\/td][td]x[\/td][\/tr]\r\n[\/table]\r\n[\/tab]\r\n[h3 toc=\"Head\"]Best Head[\/h3]\r\n[table class=grid]\r\n[tr][td][b]Rank[\/b][\/td][td]Item[\/td][\/tr]\r\n[tr][td]BiS[\/td][td][item=900] ([item=55])[\/td][td]x[\/td][\/tr]\r\n[tr][td]Great[\/td][td][item=902][\/td][td]x[\/td][\/tr]\r\n[\/table]";
</script></body></html>"""


BIS_PAGE_2 = r"""<html><head><title>Balance BiS</title></head><body><script>
var markup = "[tabs name=\"Balance BiS Sets\"]\r\n[tab name=\"Active BiS\"]\r\nThe set below.\r\n[center][gear-planner=druid\/x][\/center]\r\n[pad]\r\n[center]\r\n[table class=grid width=70%]\r\n[tr][td background=c11][b]Slot[\/b][\/td][td][b]Item[\/b][\/td][td][b]Source[\/b][\/td][\/tr]\r\n[tr][td]Head[\/td][td][item=900][\/td][td]x[\/td][\/tr]\r\n[\/table]\r\n[\/center]\r\n[\/tab]\r\n[tab name=\"Pre-Raid BiS\"]\r\n[table class=grid]\r\n[tr][td][b]Slot[\/b][\/td][td][b]Item[\/b][\/td][\/tr]\r\n[tr][td]Head[\/td][td][item=902][\/td][\/tr]\r\n[\/table]\r\n[\/tab]\r\n[\/tabs]\r\n[h3 toc=\"Head\"]Head[\/h3]\r\n[table class=grid]\r\n[tr][td][b]Rank[\/b][\/td][td][b]Item[\/b][\/td][\/tr]\r\n[tr][td]BiS[\/td][td][item=900][\/td][\/tr]\r\n[tr][td]Good Alternative[\/td][td][item=902][\/td][\/tr]\r\n[tr][td]BoE\/Craftable[\/td][td][item=10250] of Magic[\/td][\/tr]\r\n[\/table]\r\n[h3 toc=\"Enchants\"]Enchants[\/h3]\r\n[table][tr][td]Head[\/td][td][item=1][\/td][\/tr][\/table]";
</script></body></html>"""


class BisTest(unittest.TestCase):
    def test_parse_guide(self):
        from gearfinder import bis as B
        d = B.parse(BIS_PAGE)
        self.assertEqual(d["sets"], {"Phase 1 BiS": {"HEAD": 900, "FINGER_2": 901}})
        self.assertEqual([(r["rank"], r["item"]) for r in d["ranked"]["Head"]],
                         [("BiS", 900), ("Great", 902)])         # token in brackets ignored
        self.assertEqual(d["items"]["900"]["stats"],
                         {"INTELLECT": 18, "SPIRIT": 14, "SPELL_DAMAGE_DONE": 25,
                          "SPELL_HEALING_DONE": 73})
        with self.assertRaises(B.BisError):
            B.parse("<html>no tables</html>")

    def test_parse_balance_layout(self):
        """Balance's guide puts the set table straight under its tab, with no Gear
        sub-tab, and ranks options with its own words."""
        from gearfinder import bis as B
        d = B.parse(BIS_PAGE_2)
        self.assertEqual(d["sets"], {"Active BiS": {"HEAD": 900}, "Pre-Raid BiS": {"HEAD": 902}})
        self.assertEqual([(r["rank"], r["item"]) for r in d["ranked"]["Head"]],
                         [("BiS", 900), ("Good Alternative", 902), ("BoE/Craftable", 10250)])


class FakeSession:
    """Stands in for requests.Session against Forever Profiteer's web API."""
    HOUSES = [
        {"id": 4, "region": "us", "house": 113, "faction": "Horde", "realm": "PvP realms",
         "snapshot_at": 1000},
        {"id": 7, "region": "us", "house": 116, "faction": "Neutral", "realm": "PvP realms",
         "snapshot_at": 1000},
        {"id": 1, "region": "us", "house": 110, "faction": "Alliance", "realm": "PvP realms",
         "snapshot_at": 1000},
        {"id": 5, "region": "us", "house": 114, "faction": "Horde", "realm": "Normal realms",
         "snapshot_at": 1000},
        {"id": 20, "region": "eu", "house": 300, "faction": "Horde", "realm": "PvP realms",
         "snapshot_at": 1000},
    ]
    # (market, item) -> (min buyout, quantity, market value)
    PRICES = {(4, 100): (50000, 2, 40000), (7, 100): (45000, 1, 60000),
              (4, 200): (0, 0, 9000), (7, 200): (0, 0, 0), (4, 300): (700, 40, 650)}

    def __init__(self):
        self.headers, self.calls = {}, []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url.rsplit("/", 1)[-1], dict(params or {})))
        if url.endswith("/realms"):
            body = {"houses": self.HOUSES}
        else:
            m, i = params["market"], params["item"]
            lo, n, v = self.PRICES.get((m, i), (0, 0, 0))
            body = {"snapshot_at": 1000, "price": {"min_buyout": lo, "quantity": n,
                                                   "market_value": v, "market_avg_14d": v + 1}}
        return SimpleNamespace(status_code=200, json=lambda: body)


class ProfiteerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.http = FakeSession()
        self.fp = P.Profiteer(Path(self.tmp.name), "us", session=self.http)

    def tearDown(self):
        self.tmp.cleanup()

    def test_markets_by_faction_and_realm_type(self):
        m = self.fp.markets("H", "PvP")
        self.assertEqual({k: v["id"] for k, v in m.items()}, {"horde": 4, "blackwater": 7})
        self.assertEqual(self.fp.markets("H", "Normal")["horde"]["id"], 5)
        self.assertEqual(self.fp.markets("A", "PvP")["alliance"]["id"], 1)

    def test_market_listings_value_and_cache(self):
        market = U.Market(self.fp)
        market.restrict("H", "PvP")
        market.prefetch([100, 200])
        ah = market.listings([100, 200])
        self.assertEqual(ah[100]["price"], 45000)            # Blackwater is cheaper
        self.assertEqual(ah[100]["house"], "blackwater")
        self.assertEqual(ah[100]["avg"], 60001)              # 14-day average, same house
        self.assertNotIn(200, ah)                            # nothing listed
        self.assertEqual(market.value(200), 9000)            # home market value
        self.assertEqual(market.value(300), 650)             # fetched on demand
        n = len(self.http.calls)
        # a new search within the hour asks nothing again (disk cache)
        fp2 = P.Profiteer(Path(self.tmp.name), "us", session=self.http)
        m2 = U.Market(fp2)
        m2.restrict("H", "PvP")
        m2.prefetch([100, 200, 300])
        self.assertEqual(len(self.http.calls), n)
        self.assertEqual(m2.listings([300])[300]["price"], 700)

    def test_no_profiteer(self):
        market = U.Market()
        market.restrict("H", "PvP")
        self.assertFalse(market.available)
        self.assertEqual(market.listings([100]), {})
        self.assertIsNone(market.value(100))


if __name__ == "__main__":
    unittest.main()


class FiniteJsonTest(unittest.TestCase):
    def test_infinities_become_null(self):
        import json
        from gearfinder import web
        body = web._finite({"gain": float("-inf"), "rows": [1.5, float("nan"), {"x": float("inf")}]})
        self.assertEqual(json.loads(json.dumps(body, allow_nan=False)),
                         {"gain": None, "rows": [1.5, None, {"x": None}]})


class SimVerdictTest(unittest.TestCase):
    """What WoWSims said about an upgrade is kept, put back on its row next time, and
    dropped once the gear it was simmed against changes."""

    def setUp(self):
        from gearfinder import web
        self.tmp = tempfile.TemporaryDirectory()
        cfg = C.Config(data_dir=self.tmp.name, profiteer=False)
        self.app = web.App(cfg)
        self.staff = G.Item(1, "Energetic Rod", kind="ONE_HAND")
        self.orb = G.Item(2, "Penelope's Rose", kind="OFF_HAND")
        self.char = SimpleNamespace(gear={"MAIN_HAND": self.staff, "OFF_HAND": self.orb})

    def tearDown(self):
        self.tmp.cleanup()

    def res(self):
        row = lambda: {"item": {"id": 99, "name": "Moonshadow Stave"}, "gain": 26}
        return {"sim_info": {"spec": "balance_druid", "available": True, "reason": None},
                "ranked": [row()], "biggest": [row()], "slots": []}

    def test_verdict_comes_back_until_the_gear_changes(self):
        self.app._save_verdicts("fuzz-dio", "balance_druid", "dps", self.char.gear,
                                {99: {"status": "ok", "delta": -4.2, "source": "weapons"}})
        res = self.res()
        self.app._attach_verdicts("fuzz-dio", self.char, res)
        self.assertEqual(res["ranked"][0]["sim"]["delta"], -4.2)
        self.assertTrue(res["sim_saved"]["higher_is_better"])
        # equip a different off hand: the old verdict no longer applies
        self.char.gear["OFF_HAND"] = G.Item(3, "Tome", kind="OFF_HAND")
        res = self.res()
        self.app._attach_verdicts("fuzz-dio", self.char, res)
        self.assertNotIn("sim", res["ranked"][0])

    def test_full_sims_set_is_remembered_across_restarts(self):
        bag_orb = G.Item(5, "Bag Orb", kind="OFF_HAND", where="bags")
        best = {"MAIN_HAND": self.staff, "OFF_HAND": bag_orb}
        self.app._save_verdicts("fuzz-dio", "balance_druid", "dps", best,
                                {99: {"status": "ok", "delta": 3.0}}, best=True)
        self.app._sim_base.clear()                    # a new run of the app
        self.app._owned["fuzz-dio"] = [bag_orb]
        self.assertEqual(self.app._base_for("fuzz-dio", "balance_druid", "dps", self.char)["OFF_HAND"], bag_orb)
        res = self.res()
        self.app._attach_verdicts("fuzz-dio", self.char, res)
        self.assertEqual(res["ranked"][0]["sim"]["delta"], 3.0)
        # the bag orb was sold: no saved set, and no stale verdicts
        self.app._sim_base.clear()
        self.app._owned["fuzz-dio"] = []
        self.assertIsNone(self.app._base_for("fuzz-dio", "balance_druid", "dps", self.char))


class PinTest(unittest.TestCase):
    """Items you pick yourself are kept per character, newest first."""

    def setUp(self):
        from gearfinder import web
        self.tmp = tempfile.TemporaryDirectory()
        self.app = web.App(C.Config(data_dir=self.tmp.name, profiteer=False))
        self.app._fdb = SimpleNamespace(item=lambda iid: ["x"] if iid in (1, 2, 3) else None)

    def tearDown(self):
        self.tmp.cleanup()

    def test_pin_unpin(self):
        self.app.set_pin("a", 1, True)
        self.app.set_pin("a", 2, True)
        self.app.set_pin("b", 3, True)
        self.assertEqual(self.app.pins("a"), [2, 1])
        self.assertEqual(self.app.set_pin("a", 1, False)["pinned"], [2])
        self.assertEqual(self.app.pins("b"), [3])
        with self.assertRaises(ValueError):
            self.app.set_pin("a", 99, True)          # not in the item data


class HostedUsersTest(unittest.TestCase):
    """Invite links: only a hash is kept, a new invite replaces the old link, and
    each friend's hidden items are their own."""

    def setUp(self):
        from gearfinder import hosted as H
        self.H = H
        self.tmp = tempfile.TemporaryDirectory()
        self.users = H.Users(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_invites(self):
        a = self.users.add("Pat")
        self.assertEqual(self.users.check(a)["name"], "Pat")
        self.assertNotIn(a, (Path(self.tmp.name) / "users.json").read_text())
        b = self.users.add("pat")                    # same friend: the old link stops working
        self.assertIsNone(self.users.check(a))
        self.assertEqual(self.users.check(b)["name"], "pat")
        self.assertIsNone(self.users.check("nope"))
        self.assertTrue(self.users.remove("PAT"))
        self.assertIsNone(self.users.check(b))

    def test_hidden_items_are_per_friend(self):
        from gearfinder import web
        app = web.App(C.Config(data_dir=self.tmp.name, profiteer=False))
        app._fdb = SimpleNamespace(item_name=lambda i: "x")
        web._ctx.user = {"id": "aaa", "name": "Pat", "admin": False}
        try:
            app.set_hidden(5, "Belt", True)
            self.assertEqual(set(app.hidden_items()), {5})
            web._ctx.user = {"id": "bbb", "name": "Sam", "admin": False}
            self.assertEqual(app.hidden_items(), {})
        finally:
            web._ctx.user = None
        self.assertEqual(app.hidden_items(), {})      # the local app's own list

    def test_admin_panel(self):
        from gearfinder import web
        app = web.App(C.Config(data_dir=self.tmp.name, profiteer=False))
        app.users = self.users
        from gearfinder.simhub import SimHub
        app.workers, app.hub = self.H.Users(self.tmp.name, "workers.json"), SimHub()
        boss = self.users.check(self.users.add("Boss", admin=True))
        pat = self.users.check(self.users.add("Pat"))
        call = lambda path, body=None, who=boss: self._as(web, who, lambda: web.route(
            app, "POST" if body is not None else "GET", path, body))
        code, info = call("/api/admin")
        self.assertEqual(code, 200)
        self.assertEqual([u["name"] for u in info["users"]], ["Boss", "Pat"])
        self.assertIsNotNone(next(u for u in info["users"] if u["name"] == "Boss")["last_seen"])
        self.assertEqual(call("/api/admin", who=pat)[0], 400)            # friends can't
        self.assertEqual(call("/api/admin/invite", {"name": "Sam"}, who=pat)[0], 400)
        code, r = call("/api/admin/invite", {"name": "Sam"})
        sam = self.users.check(r["link"].rsplit("/", 1)[1])
        self.assertEqual(sam["name"], "Sam")
        self.assertFalse(sam["admin"])
        code, r = call("/api/admin/renew", {"id": sam["id"]})            # new link, old one dies
        self.assertIsNotNone(self.users.check(r["link"].rsplit("/", 1)[1]))
        self.assertEqual(call("/api/admin/admin", {"id": pat["id"], "admin": True})[0], 200)
        self.assertTrue(self.users.check(self.users.renew(pat["id"]))["admin"])
        code, r = call("/api/admin/worker", {"name": "Desktop"})                 # sim worker key
        self.assertEqual(code, 200)
        wk = app.workers.check(r["key"])
        self.assertEqual(wk["name"], "Desktop")
        self.assertIsNone(self.users.check(r["key"]))                   # it can't sign in
        self.assertEqual(call("/api/admin/worker", {"name": "X"}, who=pat)[0], 400)
        self.assertEqual(call("/api/admin")[1]["workers"][0]["name"], "Desktop")
        self.assertEqual(call("/api/admin/worker_remove", {"id": wk["id"]})[0], 200)
        self.assertIsNone(app.workers.check(r["key"]))
        self.assertEqual(call("/api/admin/remove", {"id": boss["id"]})[0], 400)   # not yourself
        own = Path(self.tmp.name) / "users" / pat["id"]
        own.mkdir(parents=True)
        (own / "hidden_items.json").write_text("{}")
        self.assertEqual(call("/api/admin/remove", {"id": pat["id"]})[0], 200)
        self.assertFalse(own.exists())
        self.assertEqual([u["name"] for u in self.users.all()], ["Boss", "Sam"])
        chars = Path(self.tmp.name) / "characters"
        chars.mkdir()
        (chars / "fuzz-dio.json").write_text("{}")
        self.assertEqual(call("/api/admin/character", {"slug": "../users"})[0], 400)
        self.assertEqual(call("/api/admin/character", {"slug": "Fuzz Dio"})[0], 200)
        self.assertFalse((chars / "fuzz-dio.json").exists())

    @staticmethod
    def _as(web, who, fn):
        web._ctx.user = who
        try:
            return fn()
        finally:
            web._ctx.user = None


class SlotSearchTest(unittest.TestCase):
    """The slot panel's item search only offers gear for that slot."""

    def setUp(self):
        from unittest import mock
        from gearfinder import web
        self.tmp = tempfile.TemporaryDirectory()
        self.app = web.App(C.Config(data_dir=self.tmp.name, profiteer=False))
        rows = {"1": ["Moon Ring", 3, 60, 60, 4, 0, 11], "2": ["Moon Hood", 3, 60, 60, 4, 2, 1],
                "3": ["Moon Charm", 3, 60, 60, 4, 0, 12]}
        self.app._fdb = SimpleNamespace(t=lambda name: rows, never_implemented=lambda iid: False,
                                        item=lambda iid: rows.get(str(iid)))
        druid = SimpleNamespace(cls_id=11)
        self.patches = [mock.patch.object(web.U, "load_character", lambda slug, d: {"x": 1}),
                        mock.patch.object(web.U, "parse_character", lambda raw: druid),
                        mock.patch.object(web.U, "usable", lambda *a, **k: True)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def names(self, **kw):
        return sorted(x["name"] for x in self.app.search_items("fuzz", "moon", **kw)["items"])

    def test_filter(self):
        self.assertEqual(self.names(), ["Moon Charm", "Moon Hood", "Moon Ring"])
        self.assertEqual(self.names(slot="HEAD"), ["Moon Hood"])
        self.assertEqual(self.names(slot="FINGER_2"), ["Moon Ring"])     # either ring slot
        self.assertEqual(self.names(slot="TRINKET_1"), ["Moon Charm"])
