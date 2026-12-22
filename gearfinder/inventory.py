"""Gear in your bags and bank, from the Gear Finder Sync addon (addon/GearFinderSync).

Blizzard's API only shows what a character wears. The addon records equippable
items in the bags (always) and the bank (each time you open it) into its
SavedVariables file, which WoW writes on /reload or logout:

    <WoW>/_<flavor>_/WTF/Account/<ACCOUNT>/SavedVariables/GearFinderSync.lua

`/gfs export` in game shows the same data as text to paste instead.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

ADDON_DIR = Path(__file__).resolve().parent.parent / "addon" / "GearFinderSync"
SV_NAME = "GearFinderSync.lua"


# -- a small reader for SavedVariables (Lua table literals) ---------------------------
class LuaError(ValueError):
    pass


_TOKEN = re.compile(r"""
    (?P<ws>\s+|--\[\[.*?\]\]|--[^\n]*) |
    (?P<str>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*') |
    (?P<num>-?(?:0[xX][0-9a-fA-F]+|\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?)) |
    (?P<name>[A-Za-z_][A-Za-z0-9_]*) |
    (?P<op>[{}\[\]=,;])
""", re.S | re.X)


def _unescape(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c != "\\":
            out.append(c)
            i += 1
            continue
        n = s[i + 1] if i + 1 < len(s) else ""
        if n.isdigit():
            j = i + 1
            while j < len(s) and j < i + 4 and s[j].isdigit():
                j += 1
            out.append(chr(int(s[i + 1:j])))
            i = j
            continue
        out.append({"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'",
                    "\n": "\n"}.get(n, n))
        i += 2
    return "".join(out)


def _tokens(text: str):
    pos = 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise LuaError(f"can't read SavedVariables near: {text[pos:pos + 40]!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind == "ws":
            continue
        yield kind, m.group()


def parse_lua(text: str) -> dict:
    """Top-level `Name = value` assignments of a SavedVariables file."""
    toks = list(_tokens(text))
    i = 0

    def value():
        nonlocal i
        kind, tok = toks[i]
        i += 1
        if kind == "str":
            return _unescape(tok[1:-1])
        if kind == "num":
            return int(tok, 0) if re.fullmatch(r"-?(0[xX][0-9a-fA-F]+|\d+)", tok) else float(tok)
        if kind == "name":
            return {"true": True, "false": False, "nil": None}.get(tok, tok)
        if tok == "{":
            return table()
        raise LuaError(f"unexpected {tok!r}")

    def table():
        nonlocal i
        d, arr = {}, []
        while True:
            kind, tok = toks[i]
            if tok == "}":
                i += 1
                break
            if tok in (",", ";"):
                i += 1
                continue
            if tok == "[":
                i += 1
                k = value()
                if toks[i][1] != "]" or toks[i + 1][1] != "=":
                    raise LuaError("bad table key")
                i += 2
                d[k] = value()
            elif kind == "name" and i + 1 < len(toks) and toks[i + 1][1] == "=":
                i += 2
                d[tok] = value()
            else:
                arr.append(value())
        if arr and not d:
            return arr
        for n, v in enumerate(arr, 1):
            d[n] = v
        # {[1]=..,[2]=..} written with explicit indexes is a list too
        if d and all(isinstance(k, int) for k in d) and sorted(d) == list(range(1, len(d) + 1)):
            return [d[k] for k in sorted(d)]
        return d

    out = {}
    while i < len(toks):
        kind, tok = toks[i]
        if kind == "name" and i + 1 < len(toks) and toks[i + 1][1] == "=":
            i += 2
            out[tok] = value()
        else:
            raise LuaError(f"unexpected {tok!r} at top level")
    return out


# -- items --------------------------------------------------------------------------
@dataclass
class OwnedItem:
    item_id: int
    enchant: int = 0
    bonus: list[int] = field(default_factory=list)
    name: str = ""
    where: str = "bags"          # equipped / bags / bank
    slot: str | None = None      # for equipped items

    def as_dict(self) -> dict:
        return {"id": self.item_id, "enchant": self.enchant, "bonus": self.bonus,
                "name": self.name, "where": self.where, "slot": self.slot}


def parse_entry(entry: str, where: str, slot: str | None = None) -> OwnedItem | None:
    """ "item:id:enchant:g1:g2:g3:g4:suffix:unique:level:spec:mods:context:nbonus:b1..~Name" """
    s, _, name = entry.partition("~")
    parts = s.split(":")
    if len(parts) < 2 or parts[0] != "item" or not parts[1].lstrip("-").isdigit():
        return None
    f = [int(x) if x.lstrip("-").isdigit() else 0 for x in parts[1:]]
    f += [0] * (14 - len(f))
    bonus = []
    if f[6]:
        bonus.append(abs(f[6]))                      # suffixID
    nb = f[12] if len(f) > 12 else 0
    bonus += [b for b in f[13:13 + nb] if b]
    return OwnedItem(item_id=f[0], enchant=f[1], bonus=bonus, name=name, where=where, slot=slot)


@dataclass
class Inventory:
    name: str = ""
    cls: str = ""
    level: int = 0
    equipped: dict[str, OwnedItem] = field(default_factory=dict)
    bags: list[OwnedItem] = field(default_factory=list)
    bank: list[OwnedItem] = field(default_factory=list)
    bags_time: int = 0
    bank_time: int = 0
    source: str = ""
    currency: dict[int, int] = field(default_factory=dict)   # item id -> count, bags + bank
    # Equipment Manager sets: name -> {slot: item, or None for a slot the set leaves
    # empty}. Slots the set ignores aren't there (they keep what you wear).
    sets: dict[str, dict[str, OwnedItem | None]] = field(default_factory=dict)

    @property
    def owned(self) -> list[OwnedItem]:
        return self.bags + self.bank

    @property
    def updated(self) -> int:
        return max(self.bags_time, self.bank_time)

    def summary(self) -> dict:
        return {"name": self.name, "bags": len(self.bags), "bank": len(self.bank),
                "bags_time": self.bags_time or None, "bank_time": self.bank_time or None,
                "source": self.source, "currency": {str(k): v for k, v in self.currency.items()},
                "sets": sorted(self.sets)}

    def to_json(self) -> dict:
        return {"name": self.name, "cls": self.cls, "level": self.level,
                "equipped": {k: v.as_dict() for k, v in self.equipped.items()},
                "bags": [x.as_dict() for x in self.bags], "bank": [x.as_dict() for x in self.bank],
                "bags_time": self.bags_time, "bank_time": self.bank_time, "source": self.source,
                "currency": {str(k): v for k, v in self.currency.items()},
                "sets": {n: {sl: (it.as_dict() if it else None) for sl, it in g.items()}
                         for n, g in self.sets.items()}}

    @classmethod
    def from_json(cls, d: dict) -> "Inventory":
        def item(x):
            return OwnedItem(item_id=x["id"], enchant=x.get("enchant", 0), bonus=x.get("bonus", []),
                             name=x.get("name", ""), where=x.get("where", "bags"),
                             slot=x.get("slot"))
        return cls(name=d.get("name", ""), cls=d.get("cls", ""), level=d.get("level", 0),
                   equipped={k: item(v) for k, v in (d.get("equipped") or {}).items()},
                   bags=[item(x) for x in d.get("bags") or []],
                   bank=[item(x) for x in d.get("bank") or []],
                   bags_time=d.get("bags_time", 0), bank_time=d.get("bank_time", 0),
                   source=d.get("source", ""),
                   currency={int(k): int(v) for k, v in (d.get("currency") or {}).items()},
                   sets={n: {sl: (item(x) if x else None) for sl, x in g.items()}
                         for n, g in (d.get("sets") or {}).items()})


def _set_items(items: dict) -> dict[str, OwnedItem | None]:
    out: dict[str, OwnedItem | None] = {}
    for slot, e in items.items():
        if not isinstance(e, str):
            continue
        out[str(slot)] = parse_entry(e, "set", str(slot)) if e else None
    return out


def _from_record(c: dict, source: str) -> Inventory:
    inv = Inventory(name=c.get("fullName") or c.get("name") or "", cls=c.get("class") or "",
                    level=c.get("level") or 0, bags_time=c.get("bagsTime") or 0,
                    bank_time=c.get("bankTime") or 0, source=source)
    for slot, e in (c.get("equipped") or {}).items():
        it = parse_entry(e, "equipped", slot) if isinstance(e, str) else None
        if it:
            inv.equipped[slot] = it
    for key, where in (("bags", "bags"), ("bank", "bank")):
        vals = c.get(key) or []
        vals = vals.values() if isinstance(vals, dict) else vals
        for e in vals:
            it = parse_entry(e, where) if isinstance(e, str) else None
            if it:
                getattr(inv, where).append(it)
    sets = c.get("sets") or []
    for s in (sets.values() if isinstance(sets, dict) else sets):
        if isinstance(s, dict) and s.get("name"):
            inv.sets[str(s["name"])] = _set_items(s.get("items") or {})
    cur = c.get("currency") or {}
    items = cur.items() if isinstance(cur, dict) else enumerate(cur, 1)
    for k, e in items:
        if isinstance(e, dict) and str(k).isdigit():
            n = int(e.get("bags") or 0) + int(e.get("bank") or 0)
            inv.currency[int(k)] = n
    return inv


def read_saved_variables(path: str | Path) -> list[Inventory]:
    data = parse_lua(Path(path).read_text(encoding="utf-8", errors="replace"))
    db = data.get("GearFinderSyncDB") or {}
    chars = db.get("chars") or {}
    return [_from_record(c, f"addon file ({Path(path).name})") for c in chars.values()
            if isinstance(c, dict)]


def parse_export(text: str) -> Inventory:
    """The text `/gfs export` shows."""
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    if not lines or not lines[0].startswith("GFS1;"):
        raise ValueError("That isn't a Gear Finder Sync export. In game, type /gfs export "
                         "and copy everything in the box.")
    head = lines[0].split(";")
    head += [""] * (6 - len(head))
    inv = Inventory(name=head[1], cls=head[2], level=int(head[3] or 0),
                    bags_time=int(head[4] or 0), bank_time=int(head[5] or 0),
                    source="pasted export")
    for ln in lines[1:]:
        if ln.startswith("S;"):
            _, name, slot, entry = (ln.split(";", 3) + ["", "", ""])[:4]
            if name and slot:
                inv.sets.setdefault(name, {})[slot] = parse_entry(entry, "set", slot) if entry else None
            continue
        if ln.startswith("C;"):
            p = (ln.split(";") + ["0", "0", "0"])[1:4]
            if all(x.strip().isdigit() for x in p):
                inv.currency[int(p[0])] = int(p[1]) + int(p[2])
            continue
        kind, slot, entry = (ln.split(";", 2) + ["", ""])[:3]
        where = {"E": "equipped", "B": "bags", "K": "bank"}.get(kind)
        it = parse_entry(entry, where, slot or None) if where else None
        if not it:
            continue
        if where == "equipped":
            inv.equipped[slot] = it
        else:
            getattr(inv, where).append(it)
    return inv


def _key(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.lower())


def matches(inv: Inventory, char_name: str, slug: str) -> bool:
    """Does the addon's record belong to this character? Forever names are
    "First Surname"; the client may report the first name only."""
    a = _key(inv.name)
    if not a:
        return False
    first = slug.split("-")[0]
    return a in (_key(char_name), _key(slug), first) or _key(char_name).startswith(a)


# -- finding the game ----------------------------------------------------------------
def _roots() -> list[Path]:
    home = Path.home()
    roots = [home / "Games", home / ".wine", home / ".local/share/lutris",
             home / ".local/share/Steam/steamapps/compatdata", home / ".steam/steam/steamapps/compatdata",
             home / ".var/app", home / "Faugus", Path("/Applications"),
             Path("C:/Program Files (x86)"), Path("C:/Program Files"), Path("D:/"), Path("/mnt")]
    return [r for r in roots if r.exists()]


def find_wow_dirs(wow_path: str = "", max_depth: int = 7) -> list[Path]:
    """Folders like .../World of Warcraft/_forever_ (a game flavor with WTF and Interface)."""
    found: list[Path] = []
    if wow_path:
        p = Path(wow_path).expanduser()
        cands = [p] if p.name.startswith("_") else list(p.glob("_*_"))
        return [c for c in cands if c.is_dir()]
    for root in _roots():
        base_depth = len(root.parts)
        for dirpath, dirnames, _ in os.walk(root):
            depth = len(Path(dirpath).parts) - base_depth
            if Path(dirpath).name == "World of Warcraft":
                found += [Path(dirpath) / d for d in dirnames if d.startswith("_") and d.endswith("_")]
                dirnames[:] = []
                continue
            if depth >= max_depth:
                dirnames[:] = []
                continue
            dirnames[:] = [d for d in dirnames if not d.startswith(".") or d in (".wine",)]
    return sorted(set(found))


def find_saved_variables(path: str = "", wow_path: str = "") -> list[Path]:
    if path:
        p = Path(path).expanduser()
        return [p] if p.exists() else []
    out = []
    for d in find_wow_dirs(wow_path):
        out += d.glob(f"WTF/Account/*/SavedVariables/{SV_NAME}")
    return sorted(out, key=lambda p: -p.stat().st_mtime)


def install_addon(flavor_dir: Path) -> Path:
    dest = Path(flavor_dir) / "Interface" / "AddOns" / ADDON_DIR.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(ADDON_DIR, dest)
    return dest


# -- the store: where the finder keeps each character's inventory ---------------------
class InventoryStore:
    """Pasted exports are kept per character; the addon file is read fresh each
    time. The newer of the two wins."""

    def __init__(self, folder: Path, saved_variables: str = "", wow_path: str = ""):
        self.folder = Path(folder)
        self.sv, self.wow = saved_variables, wow_path
        self._found: list[Path] | None = None

    def sv_files(self, refresh: bool = False) -> list[Path]:
        if self._found is None or refresh:
            self._found = find_saved_variables(self.sv, self.wow)
        return self._found

    def save_paste(self, slug: str, text: str) -> Inventory:
        inv = parse_export(text)
        inv.bags_time = inv.bags_time or int(time.time())
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / f"{slug}.json").write_text(json.dumps(inv.to_json()))
        return inv

    def load(self, slug: str, char_name: str) -> Inventory | None:
        best = None
        p = self.folder / f"{slug}.json"
        if p.exists():
            best = Inventory.from_json(json.loads(p.read_text()))
        for f in self.sv_files():
            try:
                for inv in read_saved_variables(f):
                    if matches(inv, char_name, slug) and (best is None or inv.updated > best.updated):
                        best = inv
            except (OSError, LuaError, IndexError):
                continue
        return best
