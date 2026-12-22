-- Gear Finder Sync
-- Remembers the equippable gear you wear, carry in your bags and keep in your
-- bank, so the Gear Upgrade Finder (python -m gearfinder) can pick your best
-- set from it. Blizzard's API can't see bags or the bank, so this addon does.
--
-- The bank is only readable while it's open: visit a banker once, then /reload
-- or log out so WoW writes the file the finder reads. /gfs export shows the
-- same data as text to paste into the finder instead. It also counts currencies
-- that are items (Tarnished Undermine Reals), for vendors that take them, and the
-- Equipment Manager's sets, so the finder can measure a spec against its set.

local f = CreateFrame("Frame")

local GetNumSlots = (C_Container and C_Container.GetContainerNumSlots) or GetContainerNumSlots
local GetLink = (C_Container and C_Container.GetContainerItemLink) or GetContainerItemLink
local IsEquippable = (C_Item and C_Item.IsEquippableItem) or IsEquippableItem

local EQUIP = {
  HEAD = 1, NECK = 2, SHOULDER = 3, CHEST = 5, WAIST = 6, LEGS = 7, FEET = 8, WRIST = 9,
  HANDS = 10, FINGER_1 = 11, FINGER_2 = 12, TRINKET_1 = 13, TRINKET_2 = 14, BACK = 15,
  MAIN_HAND = 16, OFF_HAND = 17, RANGED = 18,
}

local bankOpen = false

-- currencies: counted in the Currency tab, and as items in the bags (always) and the
-- bank (when it's open)
local CURRENCY = { [226404] = "Tarnished Undermine Real" }
local Count = (C_Item and C_Item.GetItemCount) or GetItemCount

-- WoW Forever keeps Reals in the Currency tab rather than the bags: find it there by
-- name (remembering its currency id, which also works while its header is collapsed)
local CI = C_CurrencyInfo
local function currencyCount(name)
  GearFinderSyncDB = GearFinderSyncDB or {}
  local ids = GearFinderSyncDB.currencyIds or {}
  GearFinderSyncDB.currencyIds = ids
  if ids[name] and CI and CI.GetCurrencyInfo then
    local info = CI.GetCurrencyInfo(ids[name])
    if info and info.name == name then return info.quantity or 0 end
  end
  local size = (CI and CI.GetCurrencyListSize and CI.GetCurrencyListSize())
               or (GetCurrencyListSize and GetCurrencyListSize()) or 0
  for i = 1, size do
    local nm, qty
    if CI and CI.GetCurrencyListInfo then
      local info = CI.GetCurrencyListInfo(i)
      if info then nm, qty = info.name, info.quantity end
    elseif GetCurrencyListInfo then
      local n, _, _, _, _, count = GetCurrencyListInfo(i)
      nm, qty = n, count
    end
    if nm == name then
      local link = CI and CI.GetCurrencyListLink and CI.GetCurrencyListLink(i)
      local id = link and tonumber(link:match("currency:(%d+)"))
      if id then ids[name] = id end
      return qty or 0
    end
  end
  return nil
end

local function entry(link)
  -- "item:id:enchant:...:bonusIds" plus the name, which carries any "of the Owl" suffix
  local s = link and link:match("item:[%-%d:]+")
  if not s then return nil end
  return s .. "~" .. (link:match("%[(.-)%]") or "")
end

local function me()
  GearFinderSyncDB = GearFinderSyncDB or {}
  GearFinderSyncDB.version = 1
  GearFinderSyncDB.chars = GearFinderSyncDB.chars or {}
  local guid = UnitGUID("player")
  if not guid then return nil end
  local c = GearFinderSyncDB.chars[guid] or {}
  GearFinderSyncDB.chars[guid] = c
  c.name = UnitName("player")
  c.fullName = (GetUnitName and GetUnitName("player", true)) or c.name
  c.pvpName = UnitPVPName and UnitPVPName("player") or nil
  c.class = select(2, UnitClass("player"))
  c.level = UnitLevel("player")
  return c
end

local function scan(ids)
  local out, seen = {}, {}
  for _, bag in ipairs(ids) do
    if not seen[bag] then
      seen[bag] = true
      for slot = 1, (GetNumSlots(bag) or 0) do
        local link = GetLink(bag, slot)
        if link and IsEquippable(link) then
          local e = entry(link)
          if e then out[#out + 1] = e end
        end
      end
    end
  end
  return out
end

local function lastBag()
  return NUM_TOTAL_EQUIPPED_BAG_SLOTS or NUM_BAG_SLOTS or 4
end

local function bagIds()
  local ids = {}
  for i = 0, lastBag() do ids[#ids + 1] = i end
  return ids
end

local function bankIds()
  local ids = { BANK_CONTAINER or -1 }
  local first = lastBag() + 1
  for i = first, first + (NUM_BANKBAGSLOTS or 7) - 1 do ids[#ids + 1] = i end
  if Enum and Enum.BagIndex then
    for i = 1, 6 do
      local tab = Enum.BagIndex["CharacterBankTab_" .. i]
      if tab then ids[#ids + 1] = tab end
    end
  end
  return ids
end

-- the Equipment Manager's sets: {name=..., items={SLOT=entry}}. A slot the set ignores
-- is left out (it keeps whatever you wear); an empty slot in the set is "".
local function sets(c)
  if not (C_EquipmentSet and C_EquipmentSet.GetEquipmentSetIDs) then return nil end
  local byId = {}
  local function add(e)
    local id = e and tonumber(e:match("^item:(%d+)"))
    if id and not byId[id] then byId[id] = e end
  end
  for _, e in pairs(c.equipped or {}) do add(e) end
  for _, e in ipairs(c.bags or {}) do add(e) end
  for _, e in ipairs(c.bank or {}) do add(e) end
  local out = {}
  for _, setID in ipairs(C_EquipmentSet.GetEquipmentSetIDs() or {}) do
    local name = C_EquipmentSet.GetEquipmentSetInfo(setID)
    local ids = C_EquipmentSet.GetItemIDs(setID) or {}
    local ignored = (C_EquipmentSet.GetIgnoredSlots and C_EquipmentSet.GetIgnoredSlots(setID)) or {}
    if name then
      local items = {}
      for slot, inv in pairs(EQUIP) do
        if not ignored[inv] then
          local id = ids[inv]
          if id and id > 0 then
            items[slot] = byId[id] or ("item:" .. id .. "~")
          else
            items[slot] = ""
          end
        end
      end
      out[#out + 1] = { name = name, items = items }
    end
  end
  return out
end

local function update()
  local c = me()
  if not c then return end
  c.equipped = {}
  for slot, id in pairs(EQUIP) do
    c.equipped[slot] = entry(GetInventoryItemLink("player", id))
  end
  c.bags = scan(bagIds())
  c.bagsTime = time()
  if bankOpen then
    c.bank = scan(bankIds())
    c.bankTime = time()
  end
  c.sets = sets(c)
  c.currency = c.currency or {}
  for id, name in pairs(CURRENCY) do
    local e = c.currency[id] or {}
    local bags = Count(id) or 0
    local cur = currencyCount(name)
    -- right after a login the Currency tab may not be filled in yet: keep the last count
    if cur ~= nil or bags > 0 or e.bags == nil then e.bags = bags + (cur or 0) end
    if bankOpen then e.bank = math.max(0, (Count(id, true) or 0) - bags) end
    c.currency[id] = e
  end
end

local pending = false
local function soon()
  if pending then return end
  pending = true
  C_Timer.After(1, function() pending = false; update() end)
end

f:RegisterEvent("PLAYER_LOGIN")
f:RegisterEvent("PLAYER_EQUIPMENT_CHANGED")
f:RegisterEvent("BAG_UPDATE_DELAYED")
f:RegisterEvent("BANKFRAME_OPENED")
f:RegisterEvent("BANKFRAME_CLOSED")
f:RegisterEvent("PLAYERBANKSLOTS_CHANGED")
f:RegisterEvent("PLAYER_LOGOUT")
f:RegisterEvent("EQUIPMENT_SETS_CHANGED")
f:RegisterEvent("CURRENCY_DISPLAY_UPDATE")
f:SetScript("OnEvent", function(_, event)
  if event == "BANKFRAME_OPENED" then
    bankOpen = true
    update()
    print("|cffe0b44cGear Finder Sync|r: bank recorded. /reload or log out to save it for the finder.")
  elseif event == "BANKFRAME_CLOSED" then
    update()
    bankOpen = false
  elseif event == "PLAYER_LOGOUT" then
    if bankOpen then update() end
  else
    soon()
  end
end)

-- /gfs: what's recorded.  /gfs export: the same as text, to paste into the finder.
local function exportText()
  local c = me()
  if not c then return "" end
  local lines = { table.concat({ "GFS1", c.fullName or "", c.class or "", c.level or 0,
                                 c.bagsTime or 0, c.bankTime or 0 }, ";") }
  for slot, e in pairs(c.equipped or {}) do lines[#lines + 1] = "E;" .. slot .. ";" .. e end
  for _, e in ipairs(c.bags or {}) do lines[#lines + 1] = "B;;" .. e end
  for _, e in ipairs(c.bank or {}) do lines[#lines + 1] = "K;;" .. e end
  for _, s in ipairs(c.sets or {}) do
    local name = (s.name or ""):gsub("[;\n]", " ")
    for slot, e in pairs(s.items or {}) do lines[#lines + 1] = "S;" .. name .. ";" .. slot .. ";" .. e end
  end
  for id, e in pairs(c.currency or {}) do
    lines[#lines + 1] = "C;" .. id .. ";" .. (e.bags or 0) .. ";" .. (e.bank or 0)
  end
  return table.concat(lines, "\n")
end

local box
local function showExport()
  if not box then
    box = CreateFrame("Frame", "GearFinderSyncExport", UIParent, "BackdropTemplate")
    box:SetSize(520, 340)
    box:SetPoint("CENTER")
    box:SetFrameStrata("DIALOG")
    if box.SetBackdrop then
      box:SetBackdrop({ bgFile = "Interface\\DialogFrame\\UI-DialogBox-Background",
                        edgeFile = "Interface\\DialogFrame\\UI-DialogBox-Border",
                        tile = true, tileSize = 32, edgeSize = 32,
                        insets = { left = 8, right = 8, top = 8, bottom = 8 } })
    end
    local title = box:CreateFontString(nil, "OVERLAY", "GameFontNormal")
    title:SetPoint("TOP", 0, -14)
    title:SetText("Gear Finder Sync: Ctrl+C, then paste into the finder")
    local scroll = CreateFrame("ScrollFrame", nil, box, "UIPanelScrollFrameTemplate")
    scroll:SetPoint("TOPLEFT", 16, -36)
    scroll:SetPoint("BOTTOMRIGHT", -34, 44)
    local edit = CreateFrame("EditBox", nil, scroll)
    edit:SetMultiLine(true)
    edit:SetFontObject(ChatFontNormal)
    edit:SetWidth(460)
    edit:SetAutoFocus(true)
    edit:SetScript("OnEscapePressed", function() box:Hide() end)
    scroll:SetScrollChild(edit)
    box.edit = edit
    local close = CreateFrame("Button", nil, box, "UIPanelButtonTemplate")
    close:SetSize(100, 22)
    close:SetPoint("BOTTOM", 0, 14)
    close:SetText(CLOSE or "Close")
    close:SetScript("OnClick", function() box:Hide() end)
  end
  update()
  box.edit:SetText(exportText())
  box.edit:HighlightText()
  box:Show()
end

SLASH_GEARFINDERSYNC1 = "/gfs"
SlashCmdList.GEARFINDERSYNC = function(msg)
  if (msg or ""):lower():match("export") then return showExport() end
  update()
  local c = me()
  local function n(t) return t and #t or 0 end
  print(string.format("|cffe0b44cGear Finder Sync|r: %d items in bags, %d in the bank%s.",
    n(c.bags), n(c.bank), c.bankTime and "" or " (open your bank once to record it)"))
  if c.sets and #c.sets > 0 then
    local names = {}
    for _, s in ipairs(c.sets) do names[#names + 1] = s.name end
    print("  Equipment sets: " .. table.concat(names, ", "))
  end
  for id, name in pairs(CURRENCY) do
    local e = (c.currency or {})[id] or {}
    local n = (e.bags or 0) + (e.bank or 0)
    if n > 0 then print(string.format("  %d %s%s", n, name, n == 1 and "" or "s")) end
  end
  print("  /reload saves it for the finder; /gfs export shows it as text to paste.")
end
