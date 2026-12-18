"""Command line:  python -m gearfinder <command>

    data                  download / refresh ForeverDB and WoWSims
    web                   the web page (http://127.0.0.1:8765)
    upgrades First Last   next best upgrades (--sim to check them in WoWSims)
    bags First Last       gear in your bags and bank, and the best set from it
    addon                 install the Gear Finder Sync addon (bags and bank)
    worker                run the shared site's sims on this computer
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import config as cfgm
from . import upgrades as U
from . import wowsims as W


def _table(rows: list[dict], cols: list[str] | None = None):
    if not rows:
        print("(nothing)")
        return
    cols = cols or list(rows[0].keys())
    w = {c: max(len(c), *(len(str(r.get(c, ""))) for r in rows)) for c in cols}
    print("  ".join(c.ljust(w[c]) for c in cols))
    print("  ".join("-" * w[c] for c in cols))
    for r in rows:
        print("  ".join(str(r.get(c, "")).ljust(w[c]) for c in cols))


def _app(args):
    from .web import App
    return App(cfgm.load(args.config))


def _ago(ts) -> str:
    import time
    if not ts:
        return "never"
    h = max(0.0, time.time() - ts) / 3600
    return f"{h * 60:.0f} min ago" if h < 1 else f"{h:.0f} h ago" if h < 48 else f"{h / 24:.0f} days ago"


def cmd_data(args):
    app = _app(args)
    from .foreverdb import update
    if not args.sim:
        update(app.fdb_path)
    if not args.items:
        W.update(app.sim_path)


def _print_owned(res):
    o = res["owned"]
    inv = o.get("inventory")
    if not inv:
        print("\nBags and bank: not synced. Install the addon (python -m gearfinder addon), "
              "visit your bank, then /reload.")
        return
    print(f"\nBags and bank ({inv['source']}): {inv['bags']} pieces in bags "
          f"({_ago(inv['bags_time'])}), {inv['bank']} in the bank ({_ago(inv['bank_time'])}).")
    sim = o.get("sim")
    swaps = sim["swaps"] if sim else o["swaps"]
    if not swaps:
        print("You're already wearing the best of what you own.")
    else:
        sg = (1 if W.METRICS[sim["metric"]][1] > 0 else -1) if sim else 1
        gain = (f"{W.METRICS[sim['metric']][2].split(' (')[0]} {sg * sim['gain']:+} "
                f"({sg * sim['gain_pct']:+}%) in WoWSims" if sim else
                f"+{round(o['best_score'] - o['worn_score'], 1)} pts")
        print(f"Equip from what you own ({gain}):")
        for s in swaps:
            it = s["item"]
            what = (f"{it['name']} (from your {it['where']})" if it else
                    "nothing (your two-hander needs both hands)")
            print(f"  {s['slot_name']:<12} {what}  instead of {s['replaces'] or 'empty'}")
    for n in o.get("notes") or []:
        print(f"  ! {n}")


def _print_sim(res, limit):
    sim = res["sim"]
    unit = W.METRICS[sim["metric"]][2]
    short = unit.split(" (")[0]
    base = sim["baseline"]
    print(f"\nWoWSims {sim['version']} - {sim['spec_label']}, {sim['iterations']} iterations "
          f"per gear set, ranked by {unit}.")
    print(f"Your best gear: {base['value']} {short} (+/- {base['se']})"
          + ("" if sim["metric"] == "dps" else
             f"; DPS {base['metrics']['dps']['avg']}, TPS {base['metrics']['tps']['avg']}, "
             f"DTPS {base['metrics']['dtps']['avg']}, TMI {base['metrics']['tmi']['avg']}"))
    for w in sim["warnings"]:
        print(f"  ! {w}")
    sign = 1 if sim["higher_is_better"] else -1   # show the real change (TMI going down)
    rows = [{"item": u["item"]["name"], "slot": u["slot_name"],
             f"{short} change": f"{sign * u['sim']['delta']:+} ({sign * u['sim']['delta_pct']:+}%)",
             "weights": f"+{u['gain']}", "effort": f"{u['hours']}h",
             "per hour": u["sim"]["per_hour"],
             "how": f"{u['sources'][0]['type']}: {u['sources'][0]['where']}"[:50]}
            for u in res["sim_ranked"][:limit]]
    print()
    _table(rows)
    losers = [u["item"]["name"] for u in res["sim_ranked"] if u["sim"]["delta"] <= 0]
    if losers:
        print(f"\nThe weights liked these but the sim says no gain: {', '.join(losers)}")
    skipped = {u["item"]["name"]: u["sim"]["reason"] for u in res["ranked"] + res["biggest"]
               if (u.get("sim") or {}).get("status") == "skipped"}
    if skipped:
        print(f"Not simmed ({len(skipped)}): " +
              "; ".join(f"{k} - {v}" for k, v in list(skipped.items())[:6]))
    best = next((u for u in res["sim_ranked"] if u["sim"]["delta"] > 0), None)
    if best:
        s0 = best["sources"][0]
        print(f"\nNext best (simmed): {best['item']['name']} ({best['slot_name']}), "
              f"{short} {sign * best['sim']['delta']:+}, ~{best['hours']}h - {s0['type']}: {s0['where']}")
    big = max(res["sim_ranked"], key=lambda u: u["sim"]["delta"], default=None)
    if big and big is not best and big["sim"]["delta"] > 0:
        print(f"Biggest simmed gain: {big['item']['name']} ({big['slot_name']}), "
              f"{short} {sign * big['sim']['delta']:+}, ~{big['hours']}h - "
              f"{big['sources'][0]['type']}: {big['sources'][0]['where']}")


def _role(args, app, slug):
    if not getattr(args, "spec", None):
        return args.role
    from . import gear as G
    cls = U.parse_character(U.load_character(slug, app.chars)).cls
    role = G.role_from_spec(cls, args.spec)
    if role is None:
        names = ", ".join(lbl for _, lbl in G.CLASS_SPECS.get(cls, []))
        raise ValueError(f"'{args.spec}' isn't a {cls} spec. Pick one of: {names}")
    return role


def cmd_upgrades(args):
    app = _app(args)
    slug = U.slugify(" ".join(args.name))
    if args.refresh or U.load_character(slug, app.chars) is None:
        print(f"Importing {slug} from Blizzard ...")
        app.import_character(slug)
    args.role = _role(args, app, slug)
    over = {"gold_per_hour": args.gold_per_hour, "max_gold": args.max_gold,
            "include_raids": args.raids or None, "include_pvp": args.pvp or None,
            "solo_only": args.solo or None}
    if args.sim:
        res = app.sim(slug, args.role, over, args.metric, args.sim)
    else:
        res = app.upgrades(slug, args.role, over, False)
    c = res["character"]
    chosen = next((o["label"] for o in res["spec_options"] if o["active"]), res["role_label"])
    others = ", ".join(o["label"].split(" (")[0].lower() if "Feral" not in o["label"] else
                       ("bear" if "bear" in o["label"] else "feral")
                       for o in res["spec_options"] if not o["active"])
    print(f"\n{c['name']}: level {c['level']} {c['race']} {c['class']} (talents: {c['spec']}) - "
          f"geared as {chosen}, best gear {res['total_score']} pts"
          + (f"\nOther specs: --spec {others.replace(', ', ' | ')}" if others else ""))
    _print_owned(res)
    if args.sim:
        return _print_sim(res, args.limit)
    rows = [{"item": u["item"]["name"], "slot": u["slot_name"], "gain": f"+{u['gain']}",
             "effort": f"{u['hours']}h", "pts/h": u["efficiency"],
             "how": f"{u['sources'][0]['type']}: {u['sources'][0]['where']}"[:60]}
            for u in (res["biggest"] if args.by_gain else res["ranked"])[:args.limit]]
    print()
    _table(rows)
    if res["ranked"]:
        top = res["ranked"][0]
        s0 = top["sources"][0]
        print(f"\nNext best: {top['item']['name']} ({top['slot_name']}), +{top['gain']} pts, "
              f"~{top['hours']}h - {s0['type']}: {s0['where']} ({s0['detail']})")
        for f in s0["flags"]:
            print(f"  - {f}")
    m = res["meta"]
    print(f"\nChecked {m['candidates']} usable items, {m['upgrades']} upgrades. "
          f"Raids {'in' if res['settings']['include_raids'] else 'left out (--raids)'}, "
          f"PvP {'in' if res['settings']['include_pvp'] else 'left out (--pvp)'}.")
    info = res.get("sim_info") or {}
    if info.get("spec") and info.get("available"):
        print(f"Check these in WoWSims ({info['spec_label']}): add --sim")


def cmd_bags(args):
    app = _app(args)
    slug = U.slugify(" ".join(args.name))
    if args.paste:
        text = sys.stdin.read() if args.paste == "-" else Path(args.paste).read_text()
        s = app.save_inventory(slug, text)
        print(f"Saved: {s['bags']} pieces in bags, {s['bank']} in the bank.")
    res = app.upgrades(slug, _role(args, app, slug), {}, False)
    _print_owned(res)


def cmd_addon(args):
    from . import inventory as I
    app = _app(args)
    print(f"The addon is in {I.ADDON_DIR}")
    if not args.install:
        files = app.inv.sv_files()
        print("Its saved data: " + (", ".join(map(str, files)) if files else
                                    "not found yet (install it, visit your bank, /reload)"))
        print("Install it into your game:  python -m gearfinder addon --install")
        return
    for p in app.install_addon()["installed"]:
        print(f"Installed: {p}")
    print("In game: enable 'Gear Finder Sync', open your bank once, then /reload.")


def cmd_invite(args):
    """Invite links for the shared (hosted) site."""
    from . import hosted as H
    users = H.Users(cfgm.load(args.config).data_dir)
    if args.action == "add":
        token = users.add(" ".join(args.name), admin=args.admin)
        print(f"Invite for {' '.join(args.name)}{' (admin)' if args.admin else ''}:")
        print(f"  {H.link(token)}")
        print("Send it privately: whoever opens it is signed in as them. A new invite for the "
              "same name replaces the old link.")
        if not H.public_url():
            print("(Set GEARFINDER_PUBLIC_URL to your site's address to get the full link.)")
    elif args.action == "remove":
        print("Removed." if users.remove(" ".join(args.name)) else "No one by that name.")
    else:
        rows = users.all()
        for u in rows:
            print(f"  {u['name']}{'  (admin)' if u['admin'] else ''}")
        if not rows:
            print("No invites yet: python -m gearfinder invite add NAME --admin")


def cmd_worker(args):
    """Run the shared site's sims here (a faster computer than the server)."""
    import json
    import os
    from .simhub import Worker
    saved_path = cfgm.config_dir() / "worker.json"
    try:
        saved = json.loads(saved_path.read_text())
    except (OSError, ValueError):
        saved = {}
    server = args.server or os.getenv("GEARFINDER_SERVER") or saved.get("server")
    key = args.key or os.getenv("GEARFINDER_WORKER_KEY") or saved.get("key")
    if not server or not key:
        raise SystemExit("Give the site and a worker key (Admin panel > Sim workers):\n"
                         "  gearfinder worker --server https://gear.example.com --key KEY")
    if not server.startswith(("https://", "http://")):
        server = "https://" + server
    if (args.server or args.key) and not args.no_save:
        saved_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = saved_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"server": server, "key": key}))
        tmp.chmod(0o600)
        tmp.replace(saved_path)
        print(f"Saved in {saved_path}: next time just run 'worker'.")
    folder = Path(args.folder) if args.folder else cfgm.default_data_dir() / "sim-worker"
    try:
        Worker(server, key, folder, args.slots).run()
    except KeyboardInterrupt:
        print("Stopped.")


def main(argv=None):
    p = argparse.ArgumentParser(prog="gearfinder", description="WoW Forever gear finder")
    p.add_argument("--config", default=None, help="config file (default: config.toml here)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("data", help="download / refresh ForeverDB and WoWSims")
    s.add_argument("--items", action="store_true", help="only ForeverDB (where items come from)")
    s.add_argument("--sim", action="store_true", help="only WoWSims")
    s.set_defaults(f=cmd_data)
    s = sub.add_parser("desktop", help="open the gear finder in its own window (no web server)")
    s.add_argument("--debug", action="store_true", help="with the web inspector")
    s.set_defaults(f=lambda a: __import__("gearfinder.desktop", fromlist=["run"]).run(
        cfgm.load(a.config), a.debug))
    s = sub.add_parser("web", help="open the gear finder in your browser (local web server)")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(f=lambda a: __import__("gearfinder.web", fromlist=["serve"]).serve(
        cfgm.load(a.config), a.host, a.port, not a.no_browser))
    s = sub.add_parser("invite", help="invite links for the shared site (hosted mode)")
    s.add_argument("action", choices=["add", "list", "remove"])
    s.add_argument("name", nargs="*", help="the friend's name")
    s.add_argument("--admin", action="store_true", help="may update data and sim setups")
    s.set_defaults(f=cmd_invite)
    s = sub.add_parser("worker", help="run the shared site's sims on this (faster) computer")
    s.add_argument("--server", help="the site's address, e.g. https://gear.example.com")
    s.add_argument("--key", help="a worker key from the site's Admin panel")
    s.add_argument("--slots", type=int, default=None,
                   help="sims at once (default: a quarter of the cores)")
    s.add_argument("--folder", help="where its own copy of WoWSims goes")
    s.add_argument("--no-save", action="store_true", help="don't remember the site and key")
    s.set_defaults(f=cmd_worker)
    roles = ["caster", "healer", "melee_str", "melee_agi", "hunter", "feral", "tank"]
    s = sub.add_parser("upgrades", help="next best gear upgrades for a character")
    s.add_argument("name", nargs="+", help="first name and surname, e.g. Fuzz Dio")
    s.add_argument("--spec", help="which spec to gear for, e.g. balance, feral, bear, resto "
                                  "(default: from your talents)")
    s.add_argument("--role", choices=roles, help=argparse.SUPPRESS)
    s.add_argument("--gold-per-hour", type=float, help="what an hour of your time is worth")
    s.add_argument("--max-gold", type=float, help="skip upgrades costing more gold")
    s.add_argument("--raids", action="store_true", help="include raid drops and raid quests")
    s.add_argument("--pvp", action="store_true", help="include PvP rewards")
    s.add_argument("--solo", action="store_true", help="only things you can do alone")
    s.add_argument("--by-gain", action="store_true", help="sort by upgrade size, not value")
    s.add_argument("--refresh", action="store_true", help="re-import the character first")
    s.add_argument("--limit", type=int, default=15)
    s.add_argument("--sim", type=int, nargs="?", const=20, metavar="N",
                   help="check your owned gear and the top N upgrades in WoWSims")
    s.add_argument("--metric", choices=list(W.METRICS),
                   help="tanks: rank by tmi (survival, default), tps (threat) or dtps")
    s.set_defaults(f=cmd_upgrades)
    s = sub.add_parser("bags", help="gear in your bags and bank, and the best set from it")
    s.add_argument("name", nargs="+")
    s.add_argument("--spec", help="e.g. balance, feral, bear")
    s.add_argument("--role", choices=roles, help=argparse.SUPPRESS)
    s.add_argument("--paste", metavar="FILE",
                   help="save a /gfs export (a file, or - for stdin)")
    s.set_defaults(f=cmd_bags)
    s = sub.add_parser("addon", help="the Gear Finder Sync addon (bags and bank)")
    s.add_argument("--install", action="store_true", help="copy it into your WoW AddOns folder")
    s.set_defaults(f=cmd_addon)
    args = p.parse_args(argv)
    try:
        args.f(args)
    except (ValueError, RuntimeError, FileNotFoundError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
