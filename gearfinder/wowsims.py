"""Check gear with WoWSims (https://github.com/wowsims/forever, MIT).

`update()` downloads the official `wowsimcli` release for this machine (its
checksum checked against the release's checksums.txt) plus the bits of the
WoWSims repo needed to build a character for it: the item database (names,
random suffixes and their stats, enchants), the talent trees and each spec's
default setup. Feral cat and bear have no default setup upstream yet; the ones
in gearfinder/sim_setups follow their spec page's defaults and are used until
WoWSims ships its own.

`Simmer` sims a character: WoWSims' default setup for the spec (buffs,
consumables, fight, rotation) with your race, talents, professions and gear.
Every run uses the same random seed, so the differences are the gear, not luck.
`optimize_owned` picks the best set from what you own; `sim_candidates` checks
upgrades against it.
"""
from __future__ import annotations

import copy
import gzip
import hashlib
import io
import json
import threading
import re
import math
import platform
import shutil
import os
import subprocess
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

REPO = "wowsims/forever"
FORMAT = 4
ENCHANTS_FILE = "enchants.json.gz"
CLASSES = ["druid", "hunter", "mage", "paladin", "priest", "rogue", "shaman", "warlock", "warrior"]
KNOWN_SPECS = ["druid/balance", "hunter/dps", "paladin/protection", "paladin/retribution",
               "priest/dps", "shaman/elemental", "shaman/enhancement"]
TEMPLATES = Path(__file__).parent / "sim_setups"

# (class, upgrade-finder role) -> the WoWSims spec simmed for it
SPEC_FOR = {
    ("Rogue", "melee_agi"): "rogue",
    ("Mage", "caster"): "mage",
    ("Warlock", "caster"): "warlock",
    ("Warrior", "melee_str"): "dps_warrior",
    ("Warrior", "tank"): "protection_warrior",
    ("Druid", "caster"): "balance_druid",
    ("Druid", "feral"): "feral_cat_druid",
    ("Druid", "tank"): "feral_bear_druid",
    ("Hunter", "hunter"): "hunter",
    ("Paladin", "melee_str"): "retribution_paladin",
    ("Paladin", "tank"): "protection_paladin",
    ("Priest", "caster"): "dps_priest",
    ("Shaman", "caster"): "elemental_shaman",
    ("Shaman", "melee_str"): "enhancement_shaman",
    ("Shaman", "melee_agi"): "enhancement_shaman",
}
SPEC_LABELS = {"balance_druid": "Balance Druid", "feral_cat_druid": "Feral Druid (cat)",
               "feral_bear_druid": "Feral Druid (bear tank)", "hunter": "Hunter",
               "retribution_paladin": "Retribution Paladin",
               "protection_paladin": "Protection Paladin", "dps_priest": "Shadow Priest",
               "elemental_shaman": "Elemental Shaman",
               "enhancement_shaman": "Enhancement Shaman", "rogue": "Rogue", "mage": "Mage",
               "warlock": "Warlock", "dps_warrior": "Warrior (Arms / Fury)",
               "protection_warrior": "Protection Warrior"}
TANK_SPECS = {"feral_bear_druid", "protection_paladin", "protection_warrior"}
# The talent tree a spec's talents must lean on (Blizzard's tree names)
SPEC_TREES = {"balance_druid": {"Balance"}, "feral_cat_druid": {"Feral Combat", "Feral"},
              "feral_bear_druid": {"Feral Combat", "Feral"},
              "retribution_paladin": {"Retribution"}, "protection_paladin": {"Protection"},
              "dps_priest": {"Shadow"}, "elemental_shaman": {"Elemental"},
              "enhancement_shaman": {"Enhancement"},
              "dps_warrior": {"Arms", "Fury"}, "protection_warrior": {"Protection"}}

# What to rank by: (key in WoWSims' player metrics, +1 = higher is better, label)
METRICS = {"dps": ("dps", 1, "DPS"), "tps": ("threat", 1, "threat per second"),
           "tmi": ("tmi", -1, "TMI (damage spikes; lower is safer)"),
           "dtps": ("dtps", -1, "damage taken per second")}

PROFESSIONS = {"Alchemy", "Blacksmithing", "Enchanting", "Engineering", "Herbalism",
               "Inscription", "Leatherworking", "Mining", "Skinning", "Tailoring"}
SLOT_INDEX = {s: i for i, s in enumerate(
    ["HEAD", "NECK", "SHOULDER", "BACK", "CHEST", "WRIST", "HANDS", "WAIST", "LEGS", "FEET",
     "FINGER_1", "FINGER_2", "TRINKET_1", "TRINKET_2", "MAIN_HAND", "OFF_HAND", "RANGED"])}
PAIRS = {"FINGER_1": ("FINGER_1", "FINGER_2"), "FINGER_2": ("FINGER_1", "FINGER_2"),
         "TRINKET_1": ("TRINKET_1", "TRINKET_2"), "TRINKET_2": ("TRINKET_1", "TRINKET_2")}
SEED = 20261217

# WoWSims' Stat enum -> the Blizzard stat types the weights use
PROTO_STATS = {0: "STRENGTH", 1: "AGILITY", 2: "STAMINA", 3: "INTELLECT",
               4: "SPELL_HEALING_DONE", 5: "SPELL_DAMAGE_DONE",
               6: "BONUS_STAT_ARCANE_DAMAGE_DONE", 7: "BONUS_STAT_FIRE_DAMAGE_DONE",
               8: "BONUS_STAT_FROST_DAMAGE_DONE", 9: "BONUS_STAT_HOLY_DAMAGE_DONE",
               10: "BONUS_STAT_NATURE_DAMAGE_DONE", 11: "BONUS_STAT_SHADOW_DAMAGE_DONE",
               12: "SPELL_PENETRATION", 13: "SPIRIT", 14: "ATTACK_POWER",
               15: "RANGED_ATTACK_POWER", 16: "FERAL_ATTACK_POWER", 17: "HIT_RATING",
               18: "CRIT_RATING", 19: "HASTE_RATING", 20: "ARMOR_PENETRATION",
               21: "EXPERTISE_RATING", 22: "DEFENSE_SKILL_RATING", 23: "BLOCK_RATING",
               24: "BLOCK_VALUE", 25: "DODGE_RATING", 26: "PARRY_RATING", 27: "ARMOR",
               28: "ARMOR", 29: "HEALTH", 30: "MANA", 31: "MANA_REGENERATION",
               32: "ARCANE_RESISTANCE", 33: "FIRE_RESISTANCE", 34: "FROST_RESISTANCE",
               35: "NATURE_RESISTANCE", 36: "SHADOW_RESISTANCE", 38: "ARMOR",
               39: "HEALTH_REGENERATION"}


def _get(url: str, timeout: int = 120) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "gearfinder"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _asset_name() -> str:
    system = {"Linux": "linux", "Darwin": "darwin", "Windows": "windows"}.get(platform.system())
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine)
    if not system or not arch:
        raise RuntimeError(f"WoWSims has no wowsimcli build for {platform.system()} {machine}")
    return f"wowsimcli_{system}_{arch}.zip"


def stale_version(folder: str | Path) -> str | None:
    """The WoWSims version installed in `folder` when its saved data is in an older
    format than this app reads (an update changed it): download that version again.
    None when it's current or not installed."""
    folder = Path(folder)
    try:
        meta = json.loads((folder / "meta.json").read_text())
    except (OSError, ValueError):
        return None
    if meta.get("format") == FORMAT or not _exe(folder).exists():
        return None
    return meta.get("version") or "latest"


def _exe(folder: Path) -> Path:
    return folder / ("wowsimcli.exe" if platform.system() == "Windows" else "wowsimcli")


def _slim_db(db: dict) -> dict:
    """What we need from WoWSims' db.json: which items it can sim, their random
    suffixes and suffix budget, the suffixes' stats, which enchants it knows, and
    base stats and weapon DPS (for new Forever items Blizzard's item API lacks)."""
    items = {}
    for i in db.get("items", []):
        sc = (i.get("scalingOptions") or {}).get("0") or {}
        row = {"n": i.get("name", ""), "s": i.get("randomSuffixOptions") or [],
               "p": sc.get("randPropPoints") or 0}
        base = {str(k): v for k, v in (sc.get("stats") or {}).items() if v}
        if base:
            row["b"] = base
        lo, hi, spd = sc.get("weaponDamageMin"), sc.get("weaponDamageMax"), i.get("weaponSpeed")
        if lo and hi and spd:
            row["d"] = round((lo + hi) / 2 / spd, 1)
        if i.get("itemEffect") or i.get("itemEffects") or i.get("setName"):
            row["e"] = 1
        if i.get("icon"):
            row["i"] = i["icon"]
        items[str(i["id"])] = row
    suffixes = {}
    for s in db.get("randomSuffixes", []):
        st = {str(k): v for k, v in enumerate(_stat_list(s)) if v}
        suffixes[str(s["id"])] = {"n": s.get("name", ""), "st": st}
    return {"items": items, "suffixes": suffixes,
            "enchants": sorted({e["effectId"] for e in db.get("enchants", []) if "effectId" in e})}


def _stat_list(x: dict) -> list:
    """An enchant's or random suffix's stats by index: newer WoWSims releases (by
    v1.0.123) put them in unitStats.stats; older ones (v1.0.85) had a plain list."""
    return x.get("stats") or (x.get("unitStats") or {}).get("stats") or []


def _slim_enchants(db: dict) -> dict:
    """Every enchant WoWSims knows, for the enchant planner: {effectId: {n name,
    t slot type, x more slot types, et 1 two-hand / 2 shield / 5 off-hand,
    st {stat index: value}, q quality, lvl, ca classes, item (formula or the item that
    applies it), wd weapon damage, fx 1 when it has an effect stats don't cover}}."""
    out = {}
    for e in db.get("enchants", []):
        if "effectId" not in e:
            continue
        row = {"n": e.get("name", ""), "t": e.get("type", 0), "q": e.get("quality", 0),
               "lvl": e.get("lvl", 0)}
        st = {str(i): v for i, v in enumerate(_stat_list(e)) if v}
        if st:
            row["st"] = st
        for k, short in (("extraTypes", "x"), ("enchantType", "et"), ("classAllowlist", "ca"),
                         ("itemId", "item"), ("spellId", "sp"), ("weaponDamage", "wd"),
                         ("icon", "ic")):
            if e.get(k):
                row[short] = e[k]
        if e.get("enchantEffects") or e.get("procKind") or e.get("procRate"):
            row["fx"] = 1
        out[str(e["effectId"])] = row
    return out


def write_enchants(folder: str | Path, db: dict) -> None:
    (Path(folder) / ENCHANTS_FILE).write_bytes(gzip.compress(json.dumps(_slim_enchants(db)).encode()))


SIML_JSON = (".apl.json", ".gear.json", ".build.json")


def _siml_target(path: str) -> tuple[str, str]:
    """(siml print -kind, the .siml it becomes) for a rotation, gear set or build JSON
    file of the site. A build is a whole setup: x.build.json -> x.siml."""
    if path.endswith(".apl.json"):
        return "apl", path[:-len(".json")] + ".siml"
    if path.endswith(".gear.json"):
        return "gear", path[:-len(".json")] + ".siml"
    return "siml", path[:-len(".build.json")] + ".siml"


def update(folder: str | Path, log=print, tag: str | None = None) -> dict:
    """Download wowsimcli (the latest, or release `tag`) and the data needed to build
    characters."""
    folder = Path(folder)
    which = f"tags/{tag}" if tag else "latest"
    rel = json.loads(_get(f"https://api.github.com/repos/{REPO}/releases/{which}"))
    tag = rel["tag_name"]
    asset = _asset_name()
    urls = {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}
    if asset not in urls or "checksums.txt" not in urls:
        raise RuntimeError(f"WoWSims release {tag} has no {asset}")
    log(f"Downloading WoWSims {tag} ({asset}) ...")
    blob = _get(urls[asset], timeout=600)
    sums = _get(urls["checksums.txt"]).decode()
    want = next((ln.split()[0] for ln in sums.splitlines() if ln.strip().endswith(asset)), None)
    got = hashlib.sha256(blob).hexdigest()
    if want != got:
        raise RuntimeError(f"Checksum mismatch for {asset}: expected {want}, got {got}")

    folder.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".wowsims-", dir=folder.parent))
    specs: dict[str, str] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            member = next(n for n in z.namelist() if Path(n).name.startswith("wowsimcli"))
            exe = _exe(tmp)
            exe.write_bytes(z.read(member))
        exe.chmod(0o755)

        raw = f"https://raw.githubusercontent.com/{REPO}/{tag}/"
        log("Downloading the WoWSims item database ...")
        db = json.loads(_get(raw + "assets/database/db.json", timeout=300))
        (tmp / "simdb.json.gz").write_bytes(gzip.compress(json.dumps(_slim_db(db)).encode()))
        write_enchants(tmp, db)

        log("Downloading talent trees and spec setups ...")
        trees, full = {}, {}
        for cls in CLASSES:
            try:
                got = json.loads(_get(raw + f"ui/sim/talents/trees/{cls}.json"))
            except Exception:  # noqa: BLE001 - a class the sim doesn't have yet
                continue
            trees[cls] = [[t.get("definitionId") for t in tree["talents"]] for tree in got]
            full[cls] = got
        (tmp / "talents.json").write_text(json.dumps(trees))
        try:
            tips = json.loads(_get(raw + "assets/database/tooltips.json", timeout=300)).get("spells") or {}
        except Exception:  # noqa: BLE001 - talents still work, just without icons and text
            tips = {}
        (tmp / TREES_FILE).write_text(json.dumps(
            {"format": TREES_FORMAT, "classes": {c: slim_trees(t, tips) for c, t in full.items()}}))

        # A spec's defaults.siml can `use` gear sets, rotations and builds from its
        # class folder, so mirror every .siml there, then let wowsimcli resolve them.
        specs_dir = tmp / "specs"
        specs_dir.mkdir()
        ours = {p.relative_to(TEMPLATES).parts[0] for p in TEMPLATES.glob("*/*/defaults.siml")}
        files = [f"ui/specs/{p}/defaults.siml" for p in KNOWN_SPECS]
        paths: list[str] = []
        try:
            tree = json.loads(_get(f"https://api.github.com/repos/{REPO}/git/trees/{tag}"
                                   "?recursive=1"))
            paths = [e["path"] for e in tree.get("tree", []) if e.get("type") == "blob"]
            sims = [p for p in paths if p.startswith("ui/specs/") and p.endswith(".siml")]
            classes = {p.split("/")[2] for p in sims if p.endswith("/defaults.siml")} | ours
            files = [p for p in sims if p.split("/")[2] in classes] or files
        except Exception:  # noqa: BLE001 - fall back to the specs we know about
            pass
        mirror = tmp / "repo"
        for p in files:
            dest = mirror / p
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(_get(raw + p))
        # Specs WoWSims has no .siml setup for (its site builds them from JSON in the
        # browser): our own defaults.siml, over its JSON rotations, gear sets and
        # builds printed as SIML. A setup WoWSims ships itself always wins.
        for tpl in TEMPLATES.glob("*/*/defaults.siml"):
            rel = tpl.relative_to(TEMPLATES)
            dest = mirror / "ui/specs" / rel
            if dest.exists():
                continue
            spec_name = next((ln.split()[1] for ln in tpl.read_text().splitlines()
                              if ln.startswith("spec ")), "")
            folder_ = f"ui/specs/{rel.parent.as_posix()}/"
            for p in paths:
                if not p.startswith(folder_) or not p.endswith(SIML_JSON):
                    continue
                kind, out_name = _siml_target(p)
                if (mirror / out_name).exists():
                    continue
                src = tmp / "json" / p
                src.parent.mkdir(parents=True, exist_ok=True)
                src.write_bytes(_get(raw + p))
                cmd = [str(exe), "siml", "print", "-kind", kind]
                if kind == "apl":
                    cmd += ["-spec", spec_name]
                out = subprocess.run(cmd + [str(src)], capture_output=True, text=True, timeout=60)
                if out.returncode != 0:
                    log(f"  couldn't convert {p}: {out.stderr.strip()[:200]}")
                    continue
                (mirror / out_name).parent.mkdir(parents=True, exist_ok=True)
                (mirror / out_name).write_text(out.stdout)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(tpl, dest)
        for siml in sorted(mirror.glob("ui/specs/*/*/defaults.siml")):
            p = f"{siml.parent.parent.name}/{siml.parent.name}"
            out = subprocess.run([str(exe), "siml", "parse", "-json", str(siml)],
                                 capture_output=True, text=True, timeout=60)
            if out.returncode != 0:
                log(f"  skipped {p}: {out.stderr.strip()[:200]}")
                continue
            spec = next((ln.split()[1] for ln in siml.read_text().splitlines()
                         if ln.startswith("spec ")), p)
            (specs_dir / f"{spec}.json").write_text(out.stdout)
            specs[spec] = p
        shutil.rmtree(mirror)
        shutil.rmtree(tmp / "json", ignore_errors=True)
        (tmp / "meta.json").write_text(json.dumps({"version": tag, "specs": specs,
                                                    "format": FORMAT,
                                                    "fetched": int(time.time())}))
        if folder.exists():
            shutil.rmtree(folder)
        tmp.rename(folder)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    log(f"WoWSims {tag} ready: {', '.join(sorted(specs))}")
    return {"version": tag, "specs": sorted(specs)}


class SimData:
    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self.meta = json.loads((self.folder / "meta.json").read_text())
        db = json.loads(gzip.decompress((self.folder / "simdb.json.gz").read_bytes()))
        self.items = db["items"]
        self.suffixes = db["suffixes"]
        self.enchants = set(db["enchants"])
        try:
            self.enchant_info = json.loads(gzip.decompress(
                (self.folder / ENCHANTS_FILE).read_bytes()))
        except OSError:
            self.enchant_info = {}       # data from before the enchant planner
        self.talents = json.loads((self.folder / "talents.json").read_text())
        self.exe = _exe(self.folder)

    @staticmethod
    def available(folder: str | Path) -> bool:
        folder = Path(folder)
        if not ((folder / "meta.json").exists() and _exe(folder).exists()):
            return False
        return json.loads((folder / "meta.json").read_text()).get("format") == FORMAT

    @property
    def version(self) -> str:
        return self.meta.get("version", "?")

    @property
    def specs(self) -> list[str]:
        return sorted(self.meta.get("specs", {}))

    def spec_settings(self, spec: str, custom: bool = True) -> dict:
        """The spec's WoWSims setup, with your rotation settings (if any) applied."""
        s = json.loads((self.folder / "specs" / f"{spec}.json").read_text())
        return apply_custom(s, load_custom(self, spec)) if custom else s

    @property
    def custom_dir(self) -> Path:
        """Your rotation settings: kept beside the download, so updates keep them."""
        return self.folder.parent / "sim_settings"

    def suffix_name(self, sid) -> str:
        return (self.suffixes.get(str(sid)) or {}).get("n", "")


def spec_for(cls: str, role: str) -> str | None:
    return SPEC_FOR.get((cls, role))


def default_metric(spec: str, wanted: str | None = None) -> str:
    if spec in TANK_SPECS:
        return wanted if wanted in METRICS else "tmi"
    return "dps"


# -- items ----------------------------------------------------------------------
def _norm(s: str) -> str:
    return "".join(ch for ch in s.lower() if ch.isalnum())


def suffix_id(sd: SimData, item_id: int, name: str = "", bonus=None) -> int | None:
    """The random suffix of an item: from its bonus ids (Blizzard and item links
    carry the suffix id there), else from the "of the Owl" part of its name."""
    it = sd.items.get(str(item_id))
    if not it or not it["s"]:
        return None
    opts = set(it["s"])
    for b in bonus or []:
        if abs(int(b)) in opts:
            return abs(int(b))
    if name and name.startswith(it["n"]):
        rest = _norm(name[len(it["n"]):])
        if rest:
            return next((s for s in it["s"] if _norm(sd.suffix_name(s)) == rest), None)
    return None


def base_stats(sd: SimData, item_id: int) -> dict[str, float] | None:
    """An item's own stats (and weapon DPS) from WoWSims' data, or None if it has
    no entry. For items Blizzard's item API doesn't know."""
    it = sd.items.get(str(item_id))
    if it is None or ("b" not in it and "d" not in it):
        return None
    out: dict[str, float] = {}
    for idx, v in (it.get("b") or {}).items():
        stat = PROTO_STATS.get(int(idx))
        if stat:
            out[stat] = out.get(stat, 0) + v
    if it.get("d"):
        out["DPS"] = it["d"]
    return _spell_power(out)


def suffix_stats(sd: SimData, item_id: int, sid: int) -> dict[str, float]:
    """A random suffix's stats on this item: suffix share x the item's budget."""
    it = sd.items.get(str(item_id)) or {}
    pts = it.get("p") or 0
    raw: dict[str, float] = {}
    for idx, coef in ((sd.suffixes.get(str(sid)) or {}).get("st") or {}).items():
        stat = PROTO_STATS.get(int(idx))
        val = math.floor(pts * coef / 10000 + 0.5)
        if stat and val:
            raw[stat] = raw.get(stat, 0) + val
    return _spell_power(raw)


def _spell_power(raw: dict[str, float]) -> dict[str, float]:
    heal, dmg = raw.get("SPELL_HEALING_DONE"), raw.get("SPELL_DAMAGE_DONE")
    if heal and heal == dmg:        # "+X damage and healing" is Blizzard's SPELL_POWER
        raw.pop("SPELL_HEALING_DONE")
        raw["SPELL_POWER"] = raw.pop("SPELL_DAMAGE_DONE")
    return raw


def item_spec(sd: SimData, item_id: int, name: str = "", enchant: int = 0,
              bonus=None) -> tuple[dict | None, str | None]:
    """(ItemSpec, problem)."""
    it = sd.items.get(str(item_id))
    if it is None:
        return None, "not in the WoWSims item database"
    spec = {"id": item_id}
    if it["s"]:
        sid = suffix_id(sd, item_id, name, bonus)
        if sid is None:
            return None, "random-suffix item: the suffix (\"of the …\") decides its stats"
        spec["randomSuffix"] = sid
    if enchant and enchant in sd.enchants:
        spec["enchant"] = enchant
    return spec, None


def spec_of_item(sd: SimData, item) -> tuple[dict | None, str | None]:
    """ItemSpec of a gear.Item (equipped, bag or bank)."""
    return item_spec(sd, item.id, item.name, getattr(item, "enchant", 0) or 0,
                     getattr(item, "bonus", None))


# -- rotation settings ---------------------------------------------------------------
# A spec's rotation is a WoWSims APL. Its `var ${Name} = 53` lines are the knobs
# meant for tuning; you can change those, the fight length, or the whole text.
def rotation_vars(rot: dict) -> list[dict]:
    """The rotation's tunable values: variables set to a plain constant."""
    out = []
    for v in rot.get("valueVariables") or []:
        val = ((v.get("value") or {}).get("const") or {}).get("val")
        if val is not None:
            kind = ("duration" if re.fullmatch(r"-?[\d.]+(ms|s|m)", val) else
                    "percent" if val.endswith("%") else
                    "number" if re.fullmatch(r"-?[\d.]+", val) else "text")
            out.append({"name": v["name"], "value": val, "kind": kind})
    return out


VAR_FORMS = {"number": (r"-?\d+(\.\d+)?", "a number, like 4 or 0.5"),
             "duration": (r"-?\d+(\.\d+)?(ms|s|m)", "a time, like 8s or 500ms"),
             "percent": (r"-?\d+(\.\d+)?%", "a percent, like 20%")}


def check_var(kind: str, value: str) -> str | None:
    """None if the value fits the variable's kind, else what it should look like."""
    form = VAR_FORMS.get(kind)
    if form and not re.fullmatch(form[0], value.strip()):
        return form[1]
    return None


def load_custom(sd: SimData, spec: str) -> dict:
    try:
        return json.loads((sd.custom_dir / f"{spec}.json").read_text())
    except (OSError, ValueError):
        return {}


def save_custom(sd: SimData, spec: str, custom: dict) -> None:
    path = sd.custom_dir / f"{spec}.json"
    custom = {k: v for k, v in custom.items() if v not in (None, {}, "")}
    if not custom:
        path.unlink(missing_ok=True)
        return
    sd.custom_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(custom, indent=1))


def apply_custom(settings: dict, custom: dict) -> dict:
    """Your rotation (whole), then your values for its variables, then the fight length."""
    if not custom:
        return settings
    p = settings["player"]
    if custom.get("rotation"):
        p["rotation"] = custom["rotation"]
    for v in (p.get("rotation") or {}).get("valueVariables") or []:
        if v.get("name") in (custom.get("vars") or {}):
            v["value"] = {"const": {"val": str(custom["vars"][v["name"]])}}
    enc = settings.get("encounter")
    if enc and custom.get("duration"):
        enc["duration"] = float(custom["duration"])
    return settings


def _cli(sd: SimData, *args, stdin_file: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([str(sd.exe), *args], capture_output=True, text=True, timeout=60)


def rotation_text(sd: SimData, spec: str, rot: dict) -> str:
    """The rotation as WoWSims' own SIML text."""
    with tempfile.TemporaryDirectory(prefix="apl-") as d:
        js = Path(d) / "rotation.json"
        js.write_text(json.dumps(rot))
        out = _cli(sd, "siml", "print", "-kind", "apl", "-spec", spec, str(js))
        if out.returncode != 0:
            raise RuntimeError(f"wowsimcli siml print failed: {out.stderr.strip()[:300]}")
        return out.stdout


def parse_rotation(sd: SimData, spec: str, text: str) -> tuple[dict | None, list[str]]:
    """(rotation, messages) from SIML text; rotation is None when it doesn't load.
    The text must be for this spec."""
    head = [ln.split() for ln in text.splitlines()[:5] if ln.startswith("spec ")]
    if head and len(head[0]) > 1 and head[0][1] != spec:
        return None, [f"this text is for {head[0][1]}, not {spec}"]
    with tempfile.TemporaryDirectory(prefix="apl-") as d:
        f = Path(d) / "rotation.apl.siml"
        f.write_text(text)
        out = _cli(sd, "siml", "parse", "-json", str(f))
        msgs = [ln.replace(str(f), "line").strip() for ln in out.stderr.splitlines() if ln.strip()]
        if out.returncode != 0:
            return None, msgs or ["WoWSims couldn't read it"]
        rot = json.loads(out.stdout)
        if "priorityList" not in rot and "rotation" in rot:
            rot = rot["rotation"]
        if "priorityList" not in rot:
            return None, ["that isn't a rotation (no priority list)"]
        return rot, msgs


def sim_setup(sd: SimData, spec: str) -> dict:
    """What a spec is simmed with, default and as you set it, for the page."""
    base = sd.spec_settings(spec, custom=False)
    custom = load_custom(sd, spec)
    cur = apply_custom(json.loads(json.dumps(base)), custom)
    p, enc = cur["player"], cur.get("encounter")
    defaults = {v["name"]: v["value"] for v in rotation_vars(base["player"].get("rotation") or {})}
    vars_ = rotation_vars(p.get("rotation") or {})
    for v in vars_:
        v["default"] = defaults.get(v["name"])
    spec_opts = {k: v for k, v in p.items() if k.endswith(("Druid", "Paladin", "Shaman", "Priest",
                                                           "Hunter", "Warrior", "Rogue", "Mage",
                                                           "Warlock"))}
    return {
        "spec": spec, "spec_label": SPEC_LABELS.get(spec, spec),
        "rotation_text": rotation_text(sd, spec, p.get("rotation") or {}),
        "custom_rotation": bool(custom.get("rotation")),
        "vars": vars_,
        "fight": ({"duration": enc.get("duration"), "variation": enc.get("durationVariation"),
                   "default_duration": (base.get("encounter") or {}).get("duration"),
                   "targets": [t.get("name") for t in enc.get("targets") or []]}
                  if enc else None),
        "spec_options": spec_opts,
        "consumables": p.get("consumables") or {},
        "reaction_ms": p.get("reactionTimeMs"),
        "customized": bool(custom),
    }


# -- building the character -----------------------------------------------------
def _main_tree(grp: dict) -> str | None:
    pts = {(sp.get("specialization") or {}).get("name"): sp.get("spent_points") or 0
           for sp in grp.get("specializations", [])}
    return max(pts, key=pts.get) if pts else None


# -- talent trees (for the talents page) -----------------------------------------------
TREES_FILE = "talent_trees.json"
TREES_FORMAT = 2                  # 2: with icons and each rank's tooltip text
ICON_URL = "https://render.worldofwarcraft.com/classic-us/icons/56/{}.jpg"
_trees_lock = threading.Lock()

# WoWSims' tooltips.json writes numbers as little formulas (base value, spell power
# coefficient, level, other talents' ranks). Worked out for a level 60 character
# with no bonuses: the number the game shows before gear.
_TIP_VARS = {"PL": 60}


def _tip_num(n):
    if isinstance(n, (int, float)):
        return n
    if not isinstance(n, dict):
        return 0
    if "fx" in n:
        fx = n["fx"]
        v = fx.get("b", 0) or 0
        for sc in fx.get("s") or []:
            v += _tip_num(sc)
        return v
    if "v" in n:
        return _TIP_VARS.get(n["v"], 0)
    if "t" in n:                      # another talent's rank: none taken
        return 0
    a = [_tip_num(x) for x in n.get("a") or []]
    op = n.get("o")
    try:
        if op == "+": return sum(a)
        if op == "-": return a[0] - sum(a[1:]) if len(a) > 1 else -a[0]
        if op == "*":
            out = 1
            for x in a:
                out *= x
            return out
        if op == "/": return a[0] / a[1] if a[1] else 0
        if op in ("floor", "ceil", "round", "abs"):
            return {"floor": math.floor, "ceil": math.ceil, "round": round, "abs": abs}[op](a[0])
        if op == "min": return min(a)
        if op == "max": return max(a)
        if op == ">": return a[0] > a[1]
        if op == "<": return a[0] < a[1]
        if op == ">=": return a[0] >= a[1]
        if op == "<=": return a[0] <= a[1]
        if op == "==": return a[0] == a[1]
        if op == "cond": return a[1] if a[0] else (a[2] if len(a) > 2 else 0)
    except (IndexError, TypeError, ValueError, OverflowError):
        return 0
    return a[0] if a else 0


def tip_text(parts) -> str:
    """A tooltip line from tooltips.json (text and formula pieces) as plain text."""
    if isinstance(parts, str):
        return parts
    if isinstance(parts, dict):
        v = _tip_num(parts.get("n"))
        v = abs(v) if parts.get("abs") else v
        p = parts.get("p", 0) or 0
        v = round(float(v), p)
        return f"{v:.{p}f}".rstrip("0").rstrip(".") if p else str(int(v))
    if isinstance(parts, list):
        return "".join(tip_text(x) for x in parts)
    return ""


def _talent_tip(tips: dict, spell) -> dict:
    t = tips.get(str(spell)) or {}
    ranks = [tip_text(r) for r in t.get("x") or []] or ([tip_text(t["d"])] if t.get("d") else [])
    head = []
    for row in t.get("h") or []:
        if isinstance(row, list):
            cells = [tip_text(c) for c in row[:2]] + [""] * (2 - len(row[:2]))
            if any(c.strip() for c in cells):
                head.append(cells)
    return {"icon": ICON_URL.format(t["i"]) if t.get("i") else None, "ranks": ranks,
            "head": head, "kind": t.get("r") or ""}


def slim_trees(trees: list[dict], tips: dict | None = None) -> list[dict]:
    """A class's trees from WoWSims' ui/sim/talents/trees/<class>.json, in the order
    its talents string lists them: name, row, column, ranks and prerequisite, and
    from tooltips.json (tips: its "spells") the icon and each rank's text."""
    out = []
    for tree in trees:
        ts = []
        for t in tree.get("talents") or []:
            loc, pre = t.get("location") or {}, t.get("prereqLocation")
            ts.append({"id": t.get("definitionId"), "name": t.get("fancyName") or t.get("fieldName"),
                       "row": loc.get("rowIdx", 0), "col": loc.get("colIdx", 0),
                       "max": t.get("maxPoints", 1), "spell": t.get("spellId"),
                       "pre": [pre.get("rowIdx", 0), pre.get("colIdx", 0)] if pre else None,
                       **_talent_tip(tips or {}, t.get("spellId"))})
        out.append({"name": tree.get("name", ""), "bg": tree.get("backgroundUrl"), "talents": ts})
    return out


def talent_trees(sd: "SimData", cls: str) -> list[dict]:
    """The class's talent trees. WoWSims downloads from before the talents page (or
    before its icons and tooltips) fetch them once, for the same WoWSims version."""
    cls = cls.lower()
    path = sd.folder / TREES_FILE
    with _trees_lock:
        try:
            have = json.loads(path.read_text())
        except (OSError, ValueError):
            have = {}
        if have.get("format") != TREES_FORMAT:
            have = {"format": TREES_FORMAT, "classes": {}}
        classes = have["classes"]
        if cls not in classes:
            if cls not in sd.talents:
                raise ValueError(f"WoWSims has no talent trees for {cls}s.")
            raw = f"https://raw.githubusercontent.com/{REPO}/{sd.version}/"
            try:
                tips = json.loads(_get(raw + "assets/database/tooltips.json", timeout=300)).get("spells") or {}
            except Exception:  # noqa: BLE001 - the trees still work without icons and text
                tips = {}
            try:
                for c in sd.talents:      # every class at once: tooltips.json is 3 MB
                    if c not in classes:
                        classes[c] = slim_trees(json.loads(_get(raw + f"ui/sim/talents/trees/{c}.json")), tips)
            except Exception as e:  # noqa: BLE001
                if cls not in classes:
                    raise ValueError(f"Couldn't download the {cls} talent trees from WoWSims ({e}).") from None
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(have))
            tmp.replace(path)
        return classes[cls]


def check_talents(trees: list[dict], text: str, points: int) -> str:
    """A talents string ("05032-5-…", WoWSims' form), checked against the trees
    (ranks, 5 points per row, prerequisites, points to spend) and tidied. Raises
    ValueError saying what's wrong."""
    text = (text or "").strip()
    if not re.fullmatch(r"[0-9]*(-[0-9]*){0,%d}" % (len(trees) - 1), text):
        raise ValueError("Talents look like 05032-5-0302 (a digit per talent, a dash between trees).")
    parts = text.split("-") + [""] * (len(trees) - len(text.split("-")))
    total, out = 0, []
    for tree, part in zip(trees, parts):
        ts = tree["talents"]
        if len(part) > len(ts):
            raise ValueError(f"{tree['name']} has only {len(ts)} talents.")
        ranks = [int(c) for c in part] + [0] * (len(ts) - len(part))
        at = {(t["row"], t["col"]): (t, r) for t, r in zip(ts, ranks)}
        for t, r in zip(ts, ranks):
            if r > t["max"]:
                raise ValueError(f"{t['name']} has only {t['max']} rank{'s' if t['max'] != 1 else ''}.")
            if not r:
                continue
            below = sum(r2 for t2, r2 in zip(ts, ranks) if t2["row"] < t["row"])
            if below < 5 * t["row"]:
                raise ValueError(f"{t['name']} needs {5 * t['row']} points in {tree['name']} "
                                 f"above it (there are {below}).")
            if t["pre"]:
                p, pr = at.get(tuple(t["pre"]), (None, 0))
                if p is not None and pr < p["max"]:
                    raise ValueError(f"{t['name']} needs all of {p['name']} first.")
        total += sum(ranks)
        out.append("".join(map(str, ranks)).rstrip("0"))
    if total > points:
        raise ValueError(f"That's {total} points; the character has {points}.")
    return "-".join(out).rstrip("-")


def preset_talents(sd: "SimData", spec: str) -> str | None:
    return (sd.spec_settings(spec, custom=False).get("player") or {}).get("talentsString")


def talents_string(raw: dict, trees: list[list[int]], spec: str | None = None) -> str | None:
    """Your talents as WoWSims writes them (Blizzard's talent ids are WoWSims'
    definitionIds, so ranks map exactly): the active group's, or the other
    group's when only that one leans on the simmed spec's tree. None when no
    group fits the spec."""
    groups = (raw.get("specializations") or {}).get("specialization_groups", [])
    groups = sorted(groups, key=lambda g: not g.get("is_active"))
    want = SPEC_TREES.get(spec or "")
    if want:
        groups = [g for g in groups if _main_tree(g) in want]
    elif groups:
        groups = groups[:1]
    for grp in groups:
        ranks = {}
        for sp in grp.get("specializations", []):
            for t in sp.get("talents", []):
                tid = (t.get("talent") or {}).get("id")
                if tid:
                    ranks[tid] = t.get("talent_rank") or 0
        if ranks:
            parts = ["".join(str(ranks.get(d, 0)) for d in tree).rstrip("0") for tree in trees]
            return "-".join(parts).rstrip("-")
    return None


def _equipped_items(raw: dict):
    """gear.Item-like views of the Blizzard equipment, for characters built without
    a parsed Character (tests, the CLI)."""
    from . import gear as G
    out = {}
    for it in (raw.get("equipment") or {}).get("equipped_items", []):
        slot = (it.get("slot") or {}).get("type")
        if slot in SLOT_INDEX:
            item = G.parse_item(it)
            item.enchant = next((e.get("enchantment_id") for e in it.get("enchantments") or []
                                 if (e.get("enchantment_slot") or {}).get("type") ==
                                 "PERMANENT"), 0) or 0
            out[slot] = item
    return out


def character_settings(sd: SimData, spec: str, raw: dict, items: dict | None = None
                       ) -> tuple[dict, dict, list[str]]:
    """(IndividualSimSettings, {slot: ItemSpec}, warnings). `items` is the gear to
    sim ({slot: gear.Item}); by default what the character wears."""
    s = sd.spec_settings(spec)
    p = s["player"]
    warn = []
    prof = raw.get("profile") or {}
    race = "Race" + "".join(w.capitalize() for w in
                            (prof.get("race") or {}).get("name", "").replace("-", " ").split())
    race = {"RaceScourge": "RaceUndead"}.get(race, race)
    if race != "Race":
        p["race"] = race
    cls = ((prof.get("character_class") or {}).get("name") or "").lower()
    # a build you saved on the talents page beats the one you play
    ts = (raw.get("_talents") or {}).get(spec) or talents_string(raw, sd.talents.get(cls, []), spec)
    if ts:
        p["talentsString"] = ts
    else:
        warn.append(f"your talents aren't {SPEC_LABELS.get(spec, spec)} talents; simmed with "
                    f"WoWSims' preset talents for it ({p.get('talentsString', '?')})")
    profs = [((x.get("profession") or {}).get("name") or "")
             for x in (raw.get("professions") or {}).get("primaries") or []]
    profs = [x for x in profs if x in PROFESSIONS]
    for i, key in enumerate(("profession1", "profession2")):
        if i < len(profs):
            p[key] = profs[i]
        else:
            p.pop(key, None)
    gear = {}
    for slot, item in (items if items is not None else _equipped_items(raw)).items():
        if item is None or slot not in SLOT_INDEX:
            continue
        spec_, problem = spec_of_item(sd, item)
        if problem:
            warn.append(f"{item.name}: {problem}; simmed as an empty slot")
            continue
        if getattr(item, "enchant", 0) and "enchant" not in spec_:
            warn.append(f"{item.name}: WoWSims doesn't know its enchant; simmed without it")
        gear[slot] = spec_
    return s, gear, warn


def _with_gear(settings: dict, gear: dict, iterations: int) -> dict:
    s = copy.deepcopy(settings)
    s["player"]["equipment"] = {"items": [gear.get(sl) or {} for sl in SLOT_INDEX]}
    s.setdefault("settings", {})
    s["settings"]["iterations"] = iterations
    s["settings"]["fixedRngSeed"] = SEED
    return s


# -- running the sim --------------------------------------------------------------
def run_job(exe: str | Path, setup: dict) -> dict:
    """One sim: a RaidSimRequest-style setup in, {"result": wowsimcli's JSON, "stderr"}
    or {"error": why} out. Each call has its own folder, so several can run at once.
    The sim worker on another computer runs exactly this."""
    work = Path(tempfile.mkdtemp(prefix="sim-"))
    try:
        js, siml, res_path = work / "setup.json", work / "setup.siml", work / "result.json"
        js.write_text(json.dumps(setup))
        out = subprocess.run([str(exe), "siml", "print", "-kind", "siml", str(js)],
                             capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            return {"error": f"wowsimcli siml print failed: {out.stderr.strip()[:300]}"}
        siml.write_text(out.stdout)
        out = subprocess.run([str(exe), "sim", "--infile", str(siml), "--outfile", str(res_path)],
                             capture_output=True, text=True, timeout=600)
        if out.returncode != 0:
            return {"error": f"wowsimcli sim failed: {out.stderr.strip()[:300]}"}
        return {"result": _slim_result(json.loads(res_path.read_text())), "stderr": out.stderr}
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return {"error": f"wowsimcli: {e}"}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _slim_result(res: dict) -> dict:
    """Only what Simmer reads (the full result is ~180 KB, mostly per-spell detail)."""
    out = {k: res[k] for k in ("error", "errorResult") if res.get(k)}
    try:
        p = res["raidMetrics"]["parties"][0]["players"][0]
    except (KeyError, IndexError, TypeError):
        return out or res
    keep = {key for key, _, _ in METRICS.values()}
    out["raidMetrics"] = {"parties": [{"players": [{k: p[k] for k in keep if k in p}]}]}
    return out


def parallel_sims() -> int:
    """How many sims to run at once here. One sim already keeps ~4-5 cores busy, so
    this is a quarter of the cores (GEARFINDER_SIM_THREADS overrides)."""
    raw = os.getenv("GEARFINDER_SIM_THREADS", "")
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    try:
        cores = len(os.sched_getaffinity(0))
    except AttributeError:
        cores = os.cpu_count() or 1
    return max(1, cores // 4)


def run_local(exe: str | Path, setups: list[dict], progress=None) -> list[dict]:
    """run_job for each setup, several at a time; progress(done, total)."""
    out: list[dict | None] = [None] * len(setups)
    n = parallel_sims()
    if n == 1 or len(setups) == 1:
        for i, st in enumerate(setups):
            out[i] = run_job(exe, st)
            if progress:
                progress(i + 1, len(setups))
        return out
    from concurrent.futures import ThreadPoolExecutor, as_completed
    with ThreadPoolExecutor(n) as ex:
        futs = {ex.submit(run_job, exe, st): i for i, st in enumerate(setups)}
        for done, f in enumerate(as_completed(futs), 1):
            out[futs[f]] = f.result()
            if progress:
                progress(done, len(setups))
    return out


# Where sims run. None: on this computer. The shared site sets a hub (simhub.SimHub)
# that hands them to a sim worker on a faster computer when one is connected; its
# run_batch(sd, setups, progress) returns run_job results in order.
RUNNER = None


def run_batch(sd: "SimData", setups: list[dict], progress=None) -> list[dict]:
    if RUNNER is not None:
        return RUNNER.run_batch(sd, setups, progress)
    return run_local(sd.exe, setups, progress)


# -- stat weights: what one more point of each stat is worth, measured -------------------
# (weight key, WoWSims stat index, points added). Big enough steps to stand out from
# the sim's noise (the fixed seed makes the runs compare closely), small enough to
# stay near your gear (hit near its cap, say).
_HIT, _CRIT = ("HIT_RATING", 17, 20), ("CRIT_RATING", 18, 28)
WEIGHT_TESTS = {
    "caster": [("SPELL_DAMAGE_DONE", 5, 100), ("INTELLECT", 3, 100), ("SPIRIT", 13, 100),
               _HIT, _CRIT, ("MANA_REGENERATION", 31, 20), ("SPELL_PENETRATION", 12, 50)],
    "melee_str": [("STRENGTH", 0, 50), ("AGILITY", 1, 50), ("ATTACK_POWER", 14, 100), _HIT, _CRIT],
    "melee_agi": [("AGILITY", 1, 50), ("STRENGTH", 0, 50), ("ATTACK_POWER", 14, 100), _HIT, _CRIT],
    "feral": [("AGILITY", 1, 50), ("STRENGTH", 0, 50), ("ATTACK_POWER", 14, 100), _HIT, _CRIT],
    "hunter": [("AGILITY", 1, 50), ("RANGED_ATTACK_POWER", 15, 100), ("INTELLECT", 3, 100),
               _HIT, _CRIT],
    "tank": [("STAMINA", 2, 100), ("ARMOR", 27, 500), ("AGILITY", 1, 50), ("STRENGTH", 0, 50),
             ("DEFENSE_SKILL_RATING", 22, 20), ("DODGE_RATING", 25, 20),
             ("PARRY_RATING", 26, 20), ("BLOCK_VALUE", 24, 30), _HIT],
}
_SCHOOL_INDEX = {"ARCANE": 6, "FIRE": 7, "FROST": 8, "HOLY": 9, "NATURE": 10, "SHADOW": 11}


def weight_tests(role: str, schools=()) -> list[tuple[str, int, float]]:
    tests = list(WEIGHT_TESTS.get(role, []))
    if role == "caster":
        tests += [(f"BONUS_STAT_{sc}_DAMAGE_DONE", _SCHOOL_INDEX[sc], 100)
                  for sc in schools if sc in _SCHOOL_INDEX]
    return tests


def _with_bonus(setup: dict, idx: int, amount: float) -> dict:
    s = copy.deepcopy(setup)
    stats = [0.0] * (idx + 1)
    stats[idx] = float(amount)
    s["player"]["bonusStats"] = {"stats": stats}
    return s


def measure_weights(simmer: "Simmer", role: str, schools=(), iterations: int = 10000,
                    progress=None) -> dict:
    """What one point of each stat adds to simmer.metric for this character as geared
    ({"per_point": {weight key: metric units, + is better}, "base", ...}). One sim with
    the gear as it is and one with each stat raised, in one batch."""
    tests = weight_tests(role, schools)
    if not tests:
        raise ValueError(f"No stats to measure for {role}.")
    base = _with_gear(simmer.settings, simmer.gear, iterations)
    jobs = run_batch(simmer.sd, [base] + [_with_bonus(base, idx, amt) for _, idx, amt in tests],
                     progress)
    key, sign = METRICS[simmer.metric][0], METRICS[simmer.metric][1]

    def value(job):
        if job.get("error"):
            return None
        try:
            return job["result"]["raidMetrics"]["parties"][0]["players"][0][key]["avg"]
        except (KeyError, IndexError, TypeError):
            return None
    b = value(jobs[0])
    if b is None:
        raise RuntimeError(jobs[0].get("error") or "WoWSims gave no result for your gear.")
    per = {}
    for (name, _, amt), job in zip(tests, jobs[1:]):
        v = value(job)
        if v is not None:
            per[name] = round((v - b) * sign / amt, 5)
    return {"per_point": per, "base": round(b, 2), "metric": simmer.metric,
            "iterations": iterations, "version": simmer.sd.version, "at": int(time.time())}


class Simmer:
    def __init__(self, sd: SimData, spec: str, raw: dict, iterations: int = 5000,
                 items: dict | None = None, metric: str = "dps"):
        self.sd, self.spec, self.iterations = sd, spec, iterations
        self.metric = metric if metric in METRICS else "dps"
        self.settings, self.gear, self.warnings = character_settings(sd, spec, raw, items)
        self.runs = 0
        self._cache: dict[str, dict] = {}

    def close(self):
        pass

    def better(self, a: dict, b: dict) -> float:
        """How much better result a is than b, in the metric's units (+ = better)."""
        return (a["value"] - b["value"]) * METRICS[self.metric][1]

    @staticmethod
    def _key(gear: dict) -> str:
        return json.dumps([gear.get(sl) or {} for sl in SLOT_INDEX], sort_keys=True)

    def _absorb(self, key: str, job: dict) -> dict:
        """A run_job result as {"value", "se", "metrics", "warnings"} (and cached)."""
        if job.get("error"):
            raise RuntimeError(job["error"])
        res = job.get("result") or {}
        err = res.get("error") or res.get("errorResult")
        if err:
            raise RuntimeError(f"WoWSims: {err.get('message') if isinstance(err, dict) else err}")
        try:
            player = res["raidMetrics"]["parties"][0]["players"][0]
        except (KeyError, IndexError, TypeError):
            raise RuntimeError("WoWSims gave back a result without the player in it.") from None
        n = max(self.iterations, 1)
        metrics = {}
        for name, (key_, _, _) in METRICS.items():
            m = player.get(key_) or {}
            metrics[name] = {"avg": round(m.get("avg", 0.0) or 0.0, 2),
                             "se": round((m.get("stdev", 0.0) or 0.0) / n ** 0.5, 3)}
        self.runs += 1
        warnings = [ln for ln in (job.get("stderr") or "").splitlines() if ln.strip()
                    and "no encounter" not in ln]
        r = {"value": metrics[self.metric]["avg"], "se": metrics[self.metric]["se"],
             "metrics": metrics, "warnings": warnings}
        self._cache[key] = r
        return r

    def run(self, gear: dict) -> dict:
        """{"value", "se", "metrics", "warnings"} for one gear set ({slot: ItemSpec})."""
        key = self._key(gear)
        if key in self._cache:
            return self._cache[key]
        [job] = run_batch(self.sd, [_with_gear(self.settings, gear, self.iterations)])
        return self._absorb(key, job)

    def prefetch(self, gears: list[dict], progress=None) -> None:
        """Sim these gear sets all at once (in parallel, or on the sim worker), so the
        run() calls that follow come from the cache. One that fails isn't cached:
        its run() then tries again and reports the error as before."""
        todo: dict[str, dict] = {}
        for g in gears:
            k = self._key(g)
            if k not in self._cache and k not in todo:
                todo[k] = g
        if len(todo) < 2:
            return
        keys = list(todo)
        jobs = run_batch(self.sd, [_with_gear(self.settings, todo[k], self.iterations)
                                   for k in keys], progress)
        for k, job in zip(keys, jobs):
            try:
                self._absorb(k, job)
            except RuntimeError:
                pass

    def variants(self, cand: dict, kinds: dict) -> list[tuple[str, dict]]:
        """Gear sets with the candidate in: both slots of a ring/trinket pair. The
        enchant of what it replaces moves over (1H and 2H weapon enchants differ)."""
        item = cand["item"]
        slots = PAIRS.get(cand["slot"], (cand["slot"],))
        out = []
        for sl in slots:
            g = dict(self.gear)
            ench = (g.get(sl) or {}).get("enchant", 0)
            if sl == "MAIN_HAND" and (item.get("kind") == "TWO_HAND") != \
                    (kinds.get("MAIN_HAND") == "TWO_HAND"):
                ench = 0
            if cand.get("have"):
                ench = item.get("enchant") or 0      # yours: goes on as it is
            spec, _ = item_spec(self.sd, item["id"], item.get("name", ""), ench)
            g[sl] = spec
            if item.get("kind") == "TWO_HAND":
                g.pop("OFF_HAND", None)
            out.append((sl, g))
        return out


# -- weapons ----------------------------------------------------------------------
TWO_KIND = "TWO_HAND"


def weapon_sets(options: list[dict], dual_wield: bool = False, max_sets: int = 40) -> list[tuple]:
    """Weapon setups to sim: each two-hander alone, and each main hand with each
    off hand (a main hand alone when there's no off hand). options are
    {"key", "item": {"id", "kind", "unique"}, "score"}, best-first; the
    highest-scoring setups are kept when there are more than max_sets."""
    def kind(o):
        return o["item"].get("kind")
    mains = [o for o in options if kind(o) in ONE_KINDS]
    twos = [o for o in options if kind(o) == TWO_KIND]
    offs = [o for o in options if kind(o) in OFF_KINDS or
            (dual_wield and kind(o) == "ONE_HAND")]
    sets, seen = [], set()

    def add(mh, oh):
        key = (mh["key"], oh["key"] if oh else None)
        if key not in seen:
            seen.add(key)
            sets.append((mh, oh))
    for t in twos:
        add(t, None)
    for m in mains:
        pair = [o for o in offs if o["key"] != m["key"] and
                not (o["item"]["id"] == m["item"]["id"] and o["item"].get("unique"))]
        if not pair:
            add(m, None)
        for o in pair:
            add(m, o)
    sets.sort(key=lambda mo: -(mo[0].get("score", 0) + (mo[1] or {}).get("score", 0)))
    return sets[:max_sets]


def _weapon_gear(simmer: Simmer, mh: dict, oh: dict | None, cur_mh: dict, cur_oh: dict,
                 base_kinds: dict) -> dict:
    """simmer.gear with this weapon setup in. An option with "carry": True (an upgrade
    you don't have yet, so no enchant) gets the enchant of the weapon it replaces when
    it fits (same handedness)."""
    g = dict(simmer.gear)
    spec = dict(mh["spec"])
    if mh.get("carry") and cur_mh.get("enchant") and \
            (mh["item"].get("kind") == TWO_KIND) == (base_kinds.get("MAIN_HAND") == TWO_KIND):
        spec["enchant"] = cur_mh["enchant"]
    g["MAIN_HAND"] = spec
    if oh is None:
        g.pop("OFF_HAND", None)
    else:
        ospec = dict(oh["spec"])
        if oh.get("carry") and cur_oh.get("enchant") and \
                oh["item"].get("kind") == base_kinds.get("OFF_HAND"):
            ospec["enchant"] = cur_oh["enchant"]
        g["OFF_HAND"] = ospec
    return g


def compare_weapons(simmer: Simmer, options: list[dict], base_kinds: dict,
                    dual_wield: bool = False, max_sets: int = 40, progress=None) -> dict:
    """Sim each weapon setup with the rest of simmer.gear as it is."""
    sign = METRICS[simmer.metric][1]
    base = simmer.run(simmer.gear)
    cur_mh, cur_oh = simmer.gear.get("MAIN_HAND") or {}, simmer.gear.get("OFF_HAND") or {}
    sets = weapon_sets(options, dual_wield, max_sets)
    gears = [_weapon_gear(simmer, mh, oh, cur_mh, cur_oh, base_kinds) for mh, oh in sets]
    simmer.prefetch(gears, progress)
    out = []
    for i, ((mh, oh), g) in enumerate(zip(sets, gears), 1):
        if progress:
            progress(i, len(sets))
        r = simmer.run(g)
        gain = (r["value"] - base["value"]) * sign
        out.append({"main": mh["key"], "off": oh["key"] if oh else None,
                    "value": round(r["value"], 2), "delta": round(gain, 2),
                    "delta_pct": round(100 * gain / abs(base["value"]), 2) if base["value"] else None,
                    "metrics": {k: round(r["metrics"][k]["avg"] - base["metrics"][k]["avg"], 2)
                                for k in r["metrics"]}})
    out.sort(key=lambda x: -x["delta"])
    return {"metric": simmer.metric, "metric_label": METRICS[simmer.metric][2],
            "higher_is_better": sign > 0, "iterations": simmer.iterations,
            "baseline": {"value": round(base["value"], 2), "se": base["se"]},
            "setups": out, "tried": len(sets), "runs": simmer.runs,
            "warnings": simmer.warnings + base["warnings"]}


# -- best set from what you own ---------------------------------------------------
OFF_KINDS = {"OFF_HAND", "OFF_HAND_WEAPON"}
ONE_KINDS = {"ONE_HAND", "MAIN_HAND_ONLY"}


def _moves(cur: dict, pool: list, dual_wield: bool, top: int = 5):
    """Single changes to the gear `cur` ({slot: Item}), by slot group: each owned
    item that isn't worn yet, in each slot it fits. pool is ordered best-first
    (by weights) and only the first `top` per group are tried."""
    worn = {id(x) for x in cur.values() if x is not None}
    mh = cur.get("MAIN_HAND")
    mh_2h = bool(mh and mh.kind == "TWO_HAND")
    groups: dict[str, list[dict]] = {}

    def add(group, move):
        if len(groups.setdefault(group, [])) < top * 2:
            groups[group].append(move)

    count: dict[str, int] = {}
    for it in pool:
        if id(it) in worn:
            continue
        k = it.kind
        group = {"FINGER": "rings", "TRINKET": "trinkets"}.get(k) or \
            ("weapons" if k in ONE_KINDS | OFF_KINDS | {"TWO_HAND"} else k)
        if count.get(group, 0) >= top:
            continue
        count[group] = count.get(group, 0) + 1
        if k in ("FINGER", "TRINKET"):
            pair = ("FINGER_1", "FINGER_2") if k == "FINGER" else ("TRINKET_1", "TRINKET_2")
            for i, sl in enumerate(pair):
                other = cur.get(pair[1 - i])
                if other is not None and other.id == it.id:
                    continue                 # most rings and trinkets are unique
                add(group, {sl: it})
        elif k == "TWO_HAND":
            add(group, {"MAIN_HAND": it, "OFF_HAND": None})
        elif k in ONE_KINDS:
            add(group, {"MAIN_HAND": it})
            if k == "ONE_HAND" and dual_wield and not mh_2h:
                add(group, {"OFF_HAND": it})
        elif k in OFF_KINDS:
            if not mh_2h and (k == "OFF_HAND" or dual_wield):
                add(group, {"OFF_HAND": it})
        elif k in SLOT_INDEX:
            add(group, {k: it})
    # Leaving a two-hander needs a main hand and an off hand at once.
    if mh_2h:
        mains = [x for x in pool if x.kind in ONE_KINDS and id(x) not in worn][:3]
        offs = [x for x in pool if (x.kind == "OFF_HAND" or
                                    (dual_wield and x.kind in ("ONE_HAND", "OFF_HAND_WEAPON")))
                and id(x) not in worn][:3]
        for m in mains:
            for o in offs:
                if o is not m:
                    groups.setdefault("weapons", []).append({"MAIN_HAND": m, "OFF_HAND": o})
    return groups


def optimize_owned(simmer: Simmer, start: dict, pool: list, dual_wield: bool,
                   progress=None, passes: int = 3, top: int = 5) -> tuple[dict, dict, list]:
    """Coordinate descent over owned gear: for each slot group, sim every owned
    alternative and keep the best, until a full pass changes nothing.
    Returns (best {slot: Item}, its sim result, the changes made)."""
    def specs(items):
        out = {}
        for sl, it in items.items():
            if it is not None:
                sp, _ = spec_of_item(simmer.sd, it)
                if sp:
                    out[sl] = sp
        return out

    cur = dict(start)
    best = simmer.run(specs(cur))
    tried = 0
    for _ in range(passes):
        changed = False
        for group, moves in _moves(cur, pool, dual_wield, top).items():
            choice, choice_r = None, best
            simmer.prefetch([specs({**cur, **mv}) for mv in moves
                             if not any(it is not None and spec_of_item(simmer.sd, it)[0] is None
                                        for it in mv.values())])
            for mv in moves:
                trial = {**cur, **mv}
                if any(it is not None and spec_of_item(simmer.sd, it)[0] is None
                       for it in mv.values()):
                    continue
                r = simmer.run(specs(trial))
                tried += 1
                if progress:
                    progress(tried)
                # a change must beat noise: 0.05 % of the result, at least
                if simmer.better(r, choice_r) > max(abs(best["value"]) * 0.0005, 1e-9):
                    choice, choice_r = mv, r
            if choice is not None:
                cur.update(choice)
                best = choice_r
                changed = True
        if not changed:
            break
    changes = [sl for sl in SLOT_INDEX if (cur.get(sl) is not start.get(sl))]
    return cur, best, changes


def sim_candidates(sd: SimData, spec: str, raw: dict, char, cands: list[dict],
                   iterations: int = 5000, progress=None, items: dict | None = None,
                   metric: str = "dps", simmer: Simmer | None = None) -> dict:
    """Sim the gear `items` (default: what's worn) and each candidate in its place.
    cands are find_upgrades() rows."""
    own = simmer is None
    if simmer is None:
        simmer = Simmer(sd, spec, raw, iterations, items, metric)
    base_items = items if items is not None else char.gear
    kinds = {sl: it.kind for sl, it in base_items.items() if it is not None}
    sign = METRICS[simmer.metric][1]
    try:
        if progress:
            progress(0, len(cands) + 1)
        base = simmer.run(simmer.gear)
        simmer.prefetch([gear for c in cands
                         if not item_spec(sd, c["item"]["id"], c["item"].get("name", ""))[1]
                         for _, gear in simmer.variants(c, kinds)],
                        (lambda d, n: progress(d, n + 1)) if progress else None)
        results = {}
        for i, c in enumerate(cands, 1):
            if progress:
                progress(i, len(cands) + 1)
            iid = c["item"]["id"]
            _, problem = item_spec(sd, iid, c["item"].get("name", ""))
            if problem:
                results[iid] = {"status": "skipped", "reason": problem}
                continue
            best = None
            for sl, gear in simmer.variants(c, kinds):
                r = simmer.run(gear)
                if best is None or simmer.better(r, best[1]) > 0:
                    best = (sl, r)
            sl, r = best
            gain = (r["value"] - base["value"]) * sign
            hours = c.get("hours")
            rep = base_items.get(sl)
            results[iid] = {
                "status": "ok", "slot": sl, "value": round(r["value"], 2),
                "delta": round(gain, 2),
                "delta_pct": round(100 * gain / abs(base["value"]), 2) if base["value"] else None,
                "per_hour": round(gain / max(hours, 0.05), 2) if hours is not None else None,
                "replaces": rep.name if rep is not None else None,
                "metrics": {k: round((r["metrics"][k]["avg"] - base["metrics"][k]["avg"]), 2)
                            for k in r["metrics"]},
            }
        return {"spec": spec, "spec_label": SPEC_LABELS.get(spec, spec),
                "metric": simmer.metric, "metric_label": METRICS[simmer.metric][2],
                "higher_is_better": sign > 0,
                "version": sd.version, "iterations": simmer.iterations,
                "baseline": {"value": round(base["value"], 2), "se": base["se"],
                             "metrics": base["metrics"]},
                "results": results, "runs": simmer.runs,
                "warnings": simmer.warnings + base["warnings"]}
    finally:
        if own:
            simmer.close()


def sim_plan(simmer: Simmer, picks: list[dict], base_items: dict, progress=None,
             enchants: dict | None = None, enchant_problem=None) -> dict:
    """Sim a plan: several upgrades worn together. Each pick goes in on top of the
    ones before it (in the order given), into whichever of its slots sims best and
    isn't already taken by another pick. picks are find_upgrades() rows.

    enchants ({slot: effect id}) then go on, one at a time, onto whatever the plan
    leaves in each slot. enchant_problem(slot, effect id, item) says why one can't go
    on that item (None when it can); item is a gear.Item or a find_upgrades item dict."""
    sign = METRICS[simmer.metric][1]
    enchants = {sl: int(e) for sl, e in (enchants or {}).items() if str(e or "0") != "0"}
    kinds = {sl: it.kind for sl, it in base_items.items() if it is not None}
    names = {sl: it.name for sl, it in base_items.items() if it is not None}
    holding = {sl: it for sl, it in base_items.items() if it is not None}
    total_runs = 1 + sum(len(PAIRS.get(c["slot"], (c["slot"],))) for c in picks) + len(enchants)
    done = 0

    def tick(n=1):
        nonlocal done
        done += n
        if progress:
            progress(done, total_runs)

    base = simmer.run(simmer.gear)
    tick()
    start_gear = simmer.gear
    gear, cur, taken, steps = dict(simmer.gear), base, set(), []
    try:
        for c in picks:
            item = c["item"]
            row = {"kind": "item", "item_id": item["id"], "name": item["name"], "status": "ok"}
            _, problem = item_spec(simmer.sd, item["id"], item.get("name", ""))
            if problem:
                steps.append({**row, "status": "skipped", "reason": problem})
                tick(len(PAIRS.get(c["slot"], (c["slot"],))))
                continue
            if c["slot"] == "OFF_HAND" and kinds.get("MAIN_HAND") == "TWO_HAND":
                steps.append({**row, "status": "skipped",
                              "reason": "your main hand is a two-hander in this plan; "
                                        "add a one-handed main hand before it"})
                tick()
                continue
            simmer.gear = gear
            opts = simmer.variants(c, kinds)
            simmer.gear = start_gear
            free = [o for o in opts if o[0] not in taken] or opts
            best = None
            for sl, g in free:
                r = simmer.run(g)
                if best is None or simmer.better(r, best[2]) > 0:
                    best = (sl, g, r)
            tick(len(opts))
            sl, g, r = best
            steps.append({**row, "slot": sl, "replaces": names.get(sl),
                          "value": round(r["value"], 2),
                          "delta": round((r["value"] - cur["value"]) * sign, 2),
                          "hours": c.get("hours")})
            gear, cur = g, r
            taken.add(sl)
            names[sl], kinds[sl], holding[sl] = item["name"], item.get("kind", ""), item
            if item.get("kind") == "TWO_HAND":
                names.pop("OFF_HAND", None)
                kinds.pop("OFF_HAND", None)
                holding.pop("OFF_HAND", None)
        for sl, eid in enchants.items():
            info = simmer.sd.enchant_info.get(str(eid)) or {}
            row = {"kind": "enchant", "slot": sl, "id": eid, "name": info.get("n") or f"Enchant {eid}",
                   "on": names.get(sl), "status": "ok"}
            it = holding.get(sl)
            reason = None
            if it is None or gear.get(sl) is None:
                reason = "nothing in that slot in this plan"
            elif eid not in simmer.sd.enchants:
                reason = "WoWSims can't apply it"
            elif enchant_problem is not None:
                reason = enchant_problem(sl, eid, it)
            if reason:
                steps.append({**row, "status": "skipped", "reason": reason})
                tick()
                continue
            g = dict(gear)
            g[sl] = {**g[sl], "enchant": eid}
            r = simmer.run(g)
            tick()
            steps.append({**row, "value": round(r["value"], 2),
                          "delta": round((r["value"] - cur["value"]) * sign, 2)})
            gear, cur = g, r
    finally:
        simmer.gear = start_gear
    total = (cur["value"] - base["value"]) * sign
    return {"spec": simmer.spec, "spec_label": SPEC_LABELS.get(simmer.spec, simmer.spec),
            "metric": simmer.metric, "metric_label": METRICS[simmer.metric][2],
            "higher_is_better": sign > 0, "iterations": simmer.iterations,
            "baseline": {"value": round(base["value"], 2), "se": base["se"]},
            "final": {"value": round(cur["value"], 2), "se": cur["se"],
                      "metrics": cur["metrics"]},
            "delta": round(total, 2),
            "delta_pct": round(100 * total / abs(base["value"]), 2) if base["value"] else None,
            "hours": round(sum(x.get("hours") or 0 for x in steps if x["status"] == "ok"), 2),
            "raid_picks": sum(1 for x in steps if x["status"] == "ok" and x["kind"] == "item"
                              and x.get("hours") is None),
            "steps": steps, "runs": simmer.runs,
            "warnings": simmer.warnings + base["warnings"]}


def attach(res: dict, sim: dict) -> dict:
    """Put each sim result on its find_upgrades() rows, and rank what was simmed
    by gain per hour of effort."""
    results = sim["results"]
    rows = res["ranked"] + res["biggest"] + [r for s in res["slots"]
                                             for r in s["best_value"] + s["biggest"]] \
        + (res.get("pinned") or [])
    for row in rows:
        r = results.get(row["item"]["id"])
        if r is not None:
            row["sim"] = r
    seen, simmed = set(), []
    for row in res["ranked"] + res["biggest"]:
        iid = row["item"]["id"]
        if iid not in seen and (row.get("sim") or {}).get("status") == "ok":
            seen.add(iid)
            simmed.append(row)
    simmed.sort(key=lambda r: (r["sim"]["delta"] <= 0, r["sim"]["per_hour"] is None,
                               -(r["sim"]["per_hour"] or 0)))
    res["sim_ranked"] = simmed
    res["sim"] = {k: v for k, v in sim.items() if k != "results"}
    res["sim"]["simmed"] = len(results)
    res["sim"]["skipped"] = sum(1 for r in results.values() if r["status"] != "ok")
    return res
