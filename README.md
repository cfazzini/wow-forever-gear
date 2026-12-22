# WoW Forever gear finder

Import a WoW Forever character and find:

1. **The best gear you already own**: what you wear plus what's in your bags and
   bank.
2. **The next upgrade worth going for**: the biggest gain for the least effort,
   counting drops, quests, vendors, crafting and the auction house.

[WoWSims](https://github.com/wowsims/forever) can optionally check both with a
real simulation. Specs: pick any spec your class has. Druids get Balance, Feral
(cat), Feral (bear tank) and Restoration.

```
python -m venv .venv && .venv/bin/pip install -r requirements.txt
cp config.example.toml config.toml          # optional, see below

python -m gearfinder data                   # once: ForeverDB (item sources) + WoWSims
python -m gearfinder web                    # http://127.0.0.1:8765
python -m gearfinder upgrades Fuzz Dio                    # in the terminal
python -m gearfinder upgrades Fuzz Dio --spec feral --sim # cat, checked in WoWSims
python -m gearfinder upgrades Fuzz Dio --spec bear --sim --metric tps
python -m gearfinder addon --install        # the bags & bank addon
python -m gearfinder bags Fuzz Dio          # what to equip from your bags and bank
```

Type the character's **first name and surname**; WoW Forever has no realms.
Blizzard only lists characters from level 10, after they log out.

## As a Linux desktop app (AppImage)

    packaging/build-appimage.sh          # -> dist/GearFinder-x86_64.AppImage

The AppImage is the gear finder in its own window: the same page, shown by an
embedded browser engine (Qt WebEngine, through pywebview), calling the Python side
directly. There's no web server and it opens no network port. Web links (Wowhead,
develop.battle.net) open in your normal browser.

The build downloads a standalone Python (checked against its published SHA-256),
appimagetool and the pinned packages in `requirements.txt` and
`requirements-desktop.txt`, trims Qt to what the window uses (`packaging/trim_qt.py`),
and packs it. Your `config.toml` and `data/` are never put in it.

Run it by double-clicking it or with `./GearFinder-x86_64.AppImage`; close the window
to quit. Only one window runs at a time. Arguments run the command line instead,
e.g. `./GearFinder-x86_64.AppImage upgrades Fuzz Dio`. From a checkout, the same
window is `python -m gearfinder desktop` (after `pip install -r requirements-desktop.txt`);
`python -m gearfinder web` still serves the page to a browser if you want that.

As an app it keeps its settings in `~/.config/gearfinder/config.toml` and its data
in `~/.local/share/gearfinder` (`XDG_CONFIG_HOME` / `XDG_DATA_HOME` are honoured).
On first run the window asks for your Blizzard API keys and saves them there. To
bring over what you have here: copy `config.toml` and the contents of `data/` into
those two folders.

## Hosting for friends (Docker)

`docker-compose.yml` runs the web version for a few friends. Each friend signs in with
their own invite link, and nothing on the site works without one. Characters, sims and
item data are shared; each friend's hidden items and picks are their own. Only the
admin can download data or change WoWSims setups. Stop, Blizzard keys and addon install
are turned off on the shared site; friends get the addon as a download instead.

1. On the server, put this folder somewhere and make `.env` from `.env.example`:
   your Blizzard client ID and secret, and `GEARFINDER_PUBLIC_URL`, the address friends
   will open (your Cloudflare tunnel's public hostname, e.g. `https://gear.example.com`).
2. Build and start it:

   ```sh
   docker compose up -d --build
   ```

3. Point the tunnel's public hostname at the container:
   - cloudflared on the host: `http://localhost:8765`.
   - cloudflared in Docker on the same network: `http://gearfinder:8765`.
   - No tunnel running yet: put its token in `.env` as `TUNNEL_TOKEN` and run
     `docker compose --profile tunnel up -d`.
4. Download the item data and WoWSims (once, then whenever you want them fresh):

   ```sh
   docker compose exec gearfinder python -m gearfinder data
   ```

5. Make yourself an admin invite, then one per friend. Each command prints a link once;
   send it privately, because whoever opens it is signed in as that person:

   ```sh
   docker compose exec gearfinder python -m gearfinder invite add YourName --admin
   docker compose exec gearfinder python -m gearfinder invite add FriendName
   docker compose exec gearfinder python -m gearfinder invite list
   docker compose exec gearfinder python -m gearfinder invite remove FriendName
   ```

   A new invite for the same name replaces that person's old link.

   After that you don't need the command line for invites: signed in with your admin link,
   the **Admin** button at the top opens a panel to make, renew and revoke invite links,
   make someone an admin, see when people were last on, update the item data and WoWSims,
   and remove shared characters.

**With Dockge (no building on the server).** Put this project in a GitHub repository.
`.github/workflows/docker-image.yml` then builds the image on every push to `main` and
publishes it as `ghcr.io/cfazzini/wow-forever-gear:latest` (amd64 and arm64). In Dockge,
make a new stack and paste `deploy/dockge/compose.yaml` as its compose file. Fill in `BLIZZARD_CLIENT_ID`, `BLIZZARD_CLIENT_SECRET`,
`BLIZZARD_REGION` and `GEARFINDER_PUBLIC_URL` in Dockge's .env editor, then Deploy. Run the
`data` and `invite` commands above with `docker exec gearfinder python -m gearfinder ...`.
To update, push to GitHub and wait for the workflow: the stack's `watchtower` service
(a maintained Watchtower fork) checks every 5 minutes and installs the new image, touching
only the gearfinder container. Press Update in Dockge to install it at once, or remove the
`watchtower` service to update only by hand. The image is public, so the server needs no
GitHub login to pull it.

`docker logs -f gearfinder` (or the stack's log in Dockge) shows each request with who made it,
the visitor's address (from Cloudflare's header), how long it took and why it failed, plus
sign-ins, refused requests and every job's steps. Set `GEARFINDER_LOG=debug` for more, or
`warning` for only problems.

Everything the site keeps is in the `gearfinder-data` volume: item data, WoWSims, the
characters friends import, and the invite list (`users.json`, which holds hashes only).
To update the app, pull or copy the new code and run `docker compose up -d --build`.

Sim jobs run one at a time (a friend who starts one while another is running waits for
it); within a job the server runs a quarter of its cores' worth of sims at once
(`GEARFINDER_SIM_THREADS` overrides). Your Blizzard keys and the Forever Profiteer price lookups are shared by everyone
who uses the site.

### Running the sims on a faster computer

The site can hand its sims to another computer, such as your desktop, while it keeps
serving the pages. The desktop connects out to the site (no ports to open, and it works
through a Cloudflare tunnel), asks for sims, runs them with its own copy of WoWSims and
sends back the results, which are identical to what the server would get.

1. In the site's **Admin** panel, under **Sim workers**, make a worker key. It shows the
   command to run, once.
2. On the desktop:
   ```
   ./GearFinder-x86_64.AppImage worker --server https://gear.example.com --key KEY
   ```
   (or `python -m gearfinder worker ...` from a checkout). The first time, it downloads
   the WoWSims version the site uses, and it does that again whenever the site updates.
   It remembers the site and key in `~/.config/gearfinder/worker.json`, so after that
   just run `worker`. `--slots N` sets how many sims it runs at once (default: a quarter
   of its cores, since one sim keeps 4 or 5 busy).
3. The Admin panel shows it as connected, with how many sims it has done.

While a worker is connected, every sim goes to it. When none is (the desktop is off or
asleep), or one stops answering partway through, the server runs the rest itself, so
nothing waits on it. Revoking the key in the Admin panel stops that computer getting
sims; the key can't be used to sign in or do anything else.

To start the worker when you log in on the desktop, save this as
`~/.config/systemd/user/gearfinder-worker.service` (with the AppImage's real path),
then run `systemctl --user enable --now gearfinder-worker`:

```ini
[Unit]
Description=Gear Finder sim worker
After=network-online.target

[Service]
ExecStart=%h/Applications/GearFinder-x86_64.AppImage worker
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
```

### Versions and "What's new"

The page's footer shows the version, the build (git commit) and when it was built, and
**What's new** lists the changes, with a badge for ones you haven't seen. Both come from
[gearfinder/CHANGELOG.md](gearfinder/CHANGELOG.md): add a `## VERSION — DATE` section
with a line per change when you change something people will notice (lines starting
"Admins:" are only shown to admins). The newest section's heading is the version.

## Blizzard keys and auction prices

Put your Blizzard API keys (free at https://develop.battle.net) in `config.toml`
under `[blizzard]`, or in `BLIZZARD_CLIENT_ID` / `BLIZZARD_CLIENT_SECRET`.

Auction house prices come from [Forever Profiteer](https://foreverprofiteer.com/prices/),
which reads every WoW Forever auction house hourly from Blizzard's API. The
finder picks your houses from your character: your faction's and Blackwater,
on your realm type (PvP, Normal, RP or RP PvP). It asks only about items that
matter to the search: at most 80 tradeable upgrades (bind-on-pickup items are
never on the AH), plus up to 60 materials, recipes and quest items. Answers are
kept for an hour in `data/profiteer/`, so it never copies the site's data in
bulk. A listing well above the item's usual price is flagged as worth waiting
for. To turn it off, set `forever_profiteer = false` under `[prices]`; auction
sources are then skipped.

## Bags and bank: the Gear Finder Sync addon

Blizzard's API only shows what a character **wears**. The addon in
`addon/GearFinderSync` records the gear in your bags, and in your bank each
time you open it. WoW saves that on `/reload` or logout.

1. Install the addon: `python -m gearfinder addon --install` finds WoW (Windows,
   macOS, Wine, Lutris, Steam/Proton). You can also copy the folder into
   `World of Warcraft/_<game>_/Interface/AddOns/` yourself.
2. In game, enable it, open your bank once, then `/reload`.
3. The finder reads `WTF/Account/<ACCOUNT>/SavedVariables/GearFinderSync.lua`
   by itself. If it can't find it, set `[addon] saved_variables` in config.toml.
   You can also type `/gfs export` and paste the text into the web page, or use
   `python -m gearfinder bags Fuzz Dio --paste file.txt`.

The addon was written against the modern client API (`C_Container`) with the
older APIs as a fallback. It hasn't been run in the Forever client yet:
`/gfs` prints what it recorded, so check that first.

With bag and bank data, the finder first picks the **best set you own**:

* **By stat weights:** the best piece per slot. Rings and trinkets aren't doubled
  up. A two-hander is weighed against a main hand plus off hand.
* **With `--sim` / the Sim button:** WoWSims tries each owned piece in turn and
  keeps what helps, until nothing does. Set bonuses, procs and losing an off
  hand all count.

Upgrades are then measured against that set, not just what you wear.
Random "of the Owl" suffix stats on bag and bank items come from WoWSims' item
data. They match what Blizzard shows for worn items.

## How upgrades are ranked

* **Upgrade size** is a weighted sum of stats (points) against the slot. Weights
  are per spec and editable in `[gear.weights.<role>]`. Forever gives hit and
  crit as ratings: 10 hit rating = 1 %, 14 crit rating = 1 % at 60.
* **Effort** is estimated hours, from the cheapest way to get the item:
  * Drops: recorded drop rates (ForeverDB), one run per try, loot shared with
    your group. Raids have weekly lockouts.
  * Quests: earlier quests in the chain, and the items the chain needs.
  * Vendors: price and missing reputation. Items with no recorded price are
    treated as bought with tokens or a currency.
  * Crafting: materials priced from AH data, plus the recipe if you don't know it.
  * The AH: the cheapest listing on a house your faction can use.
  * Gold counts as time at `gold_per_hour`.
* Items are ranked by **points per hour**; raids and PvP are off unless switched on.

## WoWSims

`data` downloads the official `wowsimcli` release (checked against its
`checksums.txt`) plus WoWSims' item database, talent trees and spec setups.

* **The setup:** each sim uses WoWSims' default setup for the spec (raid buffs,
  consumables, a 3-minute raid boss, its rotation) with your race, talents,
  professions and gear.
* **Talents:** if your talents aren't in that spec's tree, it uses your other
  talent group or WoWSims' preset talents, and says which.
* **Fair comparisons:** every run uses the same random seed, so differences come
  from the gear. An upgrade gets the enchant of what it replaces, and rings and
  trinkets are tried in both slots.
* **What tanks are ranked by:** TMI (WoWSims' damage-spike score; lower is safer)
  by default, or threat (`--metric tps`) or damage taken (`dtps`). The web page
  has a selector.

WoWSims covers Balance, Feral (cat) and Feral (bear) Druid, Hunter, Retribution
and Protection Paladin, Shadow Priest, and Elemental and Enhancement Shaman.
Other specs and healing fall back to stat weights.

* **Feral setups:** WoWSims has no ready-made cat or bear setup yet. The ones in
  `gearfinder/sim_setups/druid/` follow the defaults on WoWSims' feral pages
  (talents, consumables, buffs, the adaptive rotation, and for bear the tank
  healing model). They're used until WoWSims ships its own.
* **Settings:** `[gear]` takes `sim_top` (default 20), `sim_iterations` (5000) and
  `tank_metric`.

## Limits

* **Stat weights** are starting points, not simulations; use `--sim` where you can.
* **Without the sim**, on-use effects, procs and set bonuses aren't scored; they're
  listed under the item.
* **Missing data:**
  * Some Forever-only mobs have no known location yet.
  * Some Forever-only items aren't in WoWSims' database yet (e.g. Waywatcher);
    those are listed as not simmed.
* **The bank** is only as fresh as the last time you opened it in game.

## Files

```
gearfinder/upgrades.py   character import, item sources, effort, best owned set, ranking
gearfinder/gear.py       slots, class rules, specs, stat weights
gearfinder/inventory.py  bags & bank: addon SavedVariables, /gfs export, finding WoW
gearfinder/wowsims.py    WoWSims download, character setup, owned-set optimizer, simming
gearfinder/foreverdb.py  ForeverDB download and lookups (where items come from)
gearfinder/web.py        local web page (gearfinder/static/upgrades.html) and its API
gearfinder/cli.py        the commands above
gearfinder/config.py     config.toml
gearfinder/profiteer.py  auction prices from Forever Profiteer, cached for an hour
addon/GearFinderSync/    the in-game addon
```

Data: [ForeverDB](https://github.com/foreverfraddons/forever-db) (GPL-3.0) and
[WoWSims](https://github.com/wowsims/forever) (MIT) are downloaded at run time
into `data/`.

## License

MIT: see [LICENSE](LICENSE).
