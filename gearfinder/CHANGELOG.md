# What's new

The site shows this list under "What's new". Newest first; each version is
`## VERSION — DATE`, then one line per change. Lines starting "Admins:" are only shown
to the site's admins.

## 1.20.0 — 2026-12-23
- Items that need reputation say so: a tag after the item's name, such as "Honored · The Watchers", in green with a ✓ when you already have that standing. Point at the tag to see your standing now.
- Item tooltips have the game's "Requires The Watchers - Honored" line, in red when you don't have that standing yet.

## 1.19.2 — 2026-12-23
- Fixed: long jobs, such as "Compare weapons in WoWSims", sometimes failed with "HTTP 524" on the shared site, because the connection gave up after 100 seconds. The site now says it's still working every 45 seconds, and the page waits for the answer.

## 1.19.1 — 2026-12-23
- Fixed: the Enchants tab never offered Revelation or Insight to casters and healers. They're WoW Forever's spell-proc weapon enchants, and like Crusader they were only offered to melee and hunters. Each now also says what it does, instead of "chance on hit or special effect".

## 1.19.0 — 2026-12-23
- Enchant the gear in your plan: when your plan has items, the Enchants tab (under Evaluate) asks which gear to enchant, "With your plan" or "Without your plan". With your plan, it enchants the Best gear on your gear sheet, and each plan item is marked "in your plan".
- The enchants fit the plan item, such as two-handed weapon enchants for a planned staff, and "Sim every option" and "Sim my picks" sim them on that gear.

## 1.18.0 — 2026-12-22
- Hyjal Summit and The Barrow Deeps loot is listed under the boss that drops it, such as Vaelorian or Bandalar, Summit Guardian, with its drop chance per run. Before, most of it showed no source.
- Some creatures in these raids only have an id in the data so far. Their loot is still listed, as "creatures with no name in the data yet".
- If you turned these raids off under Filters → Raids in the game, tick them again to see their loot.
- Admins: the site downloads ForeverDB again by itself the first time it starts after this update. Until it finishes, the item sources pill says "downloading the newest…".

## 1.17.1 — 2026-12-22
- Fixed: the addon counted 0 Tarnished Undermine Reals, because WoW Forever keeps them in the Currency tab, not the bags. The addon (version 1.2.1) now reads the Currency tab. Reinstall it, then /reload.

## 1.17.0 — 2026-12-22
- Equipment sets: the Gear Finder Sync addon (version 1.2.0) now records the sets you saved in the game's Equipment Manager. Reinstall the addon, then /reload.
- Each set is a view on the gear sheet, next to Wearing and Best, with its points (set bonuses included) and "Sim this gear".
- Pick a set for each spec with "Gear for ..." above the gear sheet (for example your bear set for a feral tank): upgrades, points and sims for that spec are then measured against the set instead of what you happen to be wearing. What you wear that isn't in the set counts as gear you own.

## 1.16.2 — 2026-12-22
- Admins: when an update changes how WoWSims data is saved, the site downloads the same WoWSims version again by itself when it starts (about a minute), so there's no need to press Download WoWSims. While it does, the sim pages say so.

## 1.16.1 — 2026-12-22
- "First, equip what you already own" goes away once you press "Show on gear sheet" (the Best view on the sheet shows the same set). It comes back if the set changes, for example after new loot.

## 1.16.0 — 2026-12-22
- The Gear Finder Sync addon (version 1.1.0) now counts your Tarnished Undermine Reals in your bags, and in your bank when you open it. Pix Xizzix's items then show how many you have, for example "125 Reals (you have 40)", and effort counts only the Reals you still need. Reinstall the addon to get this.
- Fixed: the Enchants tab showed no enchants, and random-suffix items ("of the Eagle") lost their bonus stats, with newer WoWSims downloads, which store stats differently.
- Admins: WoWSims needs downloading again after this update (Update or Install WoWSims): copies saved before it are missing those stats.

## 1.15.0 — 2026-12-21
- The gear sheet has two views instead of four: **Wearing** and **Best**. Best is the best you can have: the best set from your bags and bank (the sim's pick once it has run) with the items on your plan put on. Slots from what you own are outlined in gold, slots from your plan in blue.
- Items from Pix Xizzix in Booty Bay show their price in Tarnished Undermine Reals: 125 for a trinket, 100 for a belt, 75 for a ring or cloak, 50 for an idol, totem or libram. Effort counts the dungeon runs to earn them (about 5 Reals a run, one per boss), so a 125-Real trinket is about 25 runs instead of a flat 3 hours.

## 1.14.0 — 2026-12-21
- Turn off raids that aren't in WoW Forever yet: untick them under Filters → Raids in the game, or press "Not in WoW Forever yet? Turn it off" on a raid's loot. Nothing from a raid that's off is suggested: its drops, its tier tokens, quests done there or that need its loot, and reputations only earned there.
- Raids you turn off are listed at the bottom of the dungeon and raid picker. Tick them again in Filters to bring them back.

## 1.13.0 — 2026-12-21
- Tier tokens count now. The tier sets you get by trading in a token (for druids, the Grovekeeper sets, such as the Grovekeeper Cowl from Onyxia's Corrupted Helm of the Warden) are scored as upgrades and listed under the boss that drops the token, with the token's drop chance.
- Hyjal Summit and The Barrow Deeps show up in the dungeon and raid picker when they drop a token for you.
- The leggings tokens aren't listed yet: no drop source is known for them.

## 1.12.0 — 2026-12-21
- Pick any dungeon or raid and see every upgrade you can get there: open "upgrades by dungeon or raid" on the Next dungeon card. Each upgrade shows its slot, gain, chance per run and which boss drops it, and you can sort by slot or put the biggest first.
- Raids are in the list even when your filters leave raids out, and "+ Plan" works on their loot too.
- Quest rewards whose quest is done inside a dungeon or raid are listed there too, with a link to the quest. Their effort lines also say which dungeon or raid the quest is done in.
- Dungeons with nothing for you are still in the picker, greyed out, so you can see they were checked.

## 1.11.0 — 2026-12-18
- "+ Plan" on Wowhead's BiS lists, both in Evaluate → BiS list and under each slot.
- Each slot has its own search: find any item for that slot by name (or a Wowhead link) and add it to your plan without leaving the slot.
- Adding an item that isn't a suggestion puts it in your picks too (that's how it gets scored), and you stay where you were instead of going back to the list.
- Items only WoW Forever has get their names from WoWSims when the item data has none.

## 1.10.1 — 2026-12-18
- Fixed "Some picked items aren't in the upgrade list any more" when simming a plan. Picks that have left the list (you're wearing them now, or they're hidden or filtered out) are left out of the plan, and the plan bar says so with a link to remove them.

## 1.10.0 — 2026-12-18
- On phones, every upgrade shows its effort and its Sim, "+ Plan" and details buttons (before, they were hidden), and the top bar scrolls away instead of covering a quarter of the screen.
- The top bar fits on one line on most screens. Sign out (or Stop) is now in the "Switch character" menu.
- Evaluate's "Sim my gear" tab is now "Sim upgrades", so it isn't mixed up with "Sim this gear" under the gear sheet.

## 1.9.1 — 2026-12-18
- Items that only exist in WoW Forever (Blizzard's item data doesn't have them, like Arcanoweave Cloak) are scored from WoWSims' stats. Before, they were left out of the upgrade list, or pinned ones said "can't be scored". Some characters will see new upgrades.

## 1.9.0 — 2026-12-18
- The talents page looks like the game's: talent icons with their ranks, arrows from the talents they need, locked ones greyed out, and the game's tooltip on hover (each rank's text, the next rank, mana and cast time, and what you still need to learn it).

## 1.8.1 — 2026-12-18
- Item icons show in the "From your bags & bank" list.

## 1.8.0 — 2026-12-18
- Click a slot on the gear sheet to see everything you have for it in your bags and bank, worse pieces included. "+ Plan" puts any of them on, so you can sim gear you own even when the points say it's worse. Pieces you wear that the best set swaps out are there too.

## 1.7.0 — 2026-12-18
- Evaluate → Talents shows your class's talent trees with your talents. Change them (click to add a point, right-click to take one off, or paste a talents string) and sim the build against the talents you play, on the gear you wear.
- "Use for all sims" saves a build for that character and spec: upgrades, plans, the gear sheet and stat weights all sim with it until you go back to the talents you play.

## 1.6.0 — 2026-12-18
- "Sim this gear" under the gear sheet sims exactly what the sheet shows (what you wear, your best owned set, the best set in sim, or the gear with your plan) in WoWSims and compares it with what you wear.

## 1.5.0 — 2026-12-18
- The version is at the bottom of the page, and "What's new" lists every change. A badge on it means something changed since you last looked.

## 1.4.0 — 2026-12-18
- Points now use stat weights measured in WoWSims for your character and gear: what one more point of each stat is really worth to you (hit near its cap counts less, for example). They're measured again when your gear changes.
- Filters shows your measured weights next to the standard ones, and can switch back to the standard ones.
- Feral: "+attack power in Cat form" on items now counts.

## 1.3.0 — 2026-12-18
- Set bonuses count: a set piece that turns a bonus on is worth more, and replacing a piece that turns one off costs it.
- Each suggestion says which set bonus it turns on or off.
- "Held back by set bonuses" lists upgrades that are only held back because they'd break a set bonus you have.
- Your best set from bags and bank keeps a set bonus when it's worth more than a better single item.
- "Improves your chance to hit / get a critical strike by 1%" on older items now counts.

## 1.2.0 — 2026-12-18
- Sims run several at a time, so checking upgrades in WoWSims is quicker.
- Admins: sims can run on a faster computer (Admin > Sim workers).

## 1.1.0 — 2026-12-18
- Admins: an Admin panel for invite links, data updates and characters.
- Admins: the server log shows every request, sign-in and job.

## 1.0.0 — 2026-12-18
- The gear finder as a shared site: sign in with your invite link.
- Suggestions from drops, quests, vendors, crafting and the auction house, ranked by how big the upgrade is against the effort to get it.
- WoWSims checks for most DPS and tank specs, including rogues, mages, warlocks and warriors.
- Your own hidden items and picks, and the Gear Finder Sync addon to download.
