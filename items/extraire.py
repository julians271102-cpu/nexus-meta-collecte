"""Télécharge les données des objets (Riot Data Dragon fr_FR + données du jeu via CommunityDragon)
et garde seulement ce qui sert aux infobulles des objets. Sortie : dossier donné en argument."""
import json, sys, urllib.request, os
out = sys.argv[1]; os.makedirs(out, exist_ok=True)
def get(u):
    with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "nexus-meta-items"})) as r:
        return json.load(r)
v = get("https://ddragon.leagueoflegends.com/api/versions.json")[0]
dd = get(f"https://ddragon.leagueoflegends.com/cdn/{v}/data/fr_FR/item.json")
json.dump(dd, open(f"{out}/dd_fr_item.json", "w"), ensure_ascii=False)
en = get(f"https://ddragon.leagueoflegends.com/cdn/{v}/data/en_US/item.json")
json.dump({i: o["name"] for i, o in en["data"].items()}, open(f"{out}/dd_en_noms.json", "w"), ensure_ascii=False)
binj = get("https://raw.communitydragon.org/latest/game/items.cdtb.bin.json")
keep = ("itemID", "mDataValues", "mItemCalculations", "mItemDataClient")
items = {}
for k, o in binj.items():
    if k.startswith("Items/") and isinstance(o, dict) and "itemID" in o:
        items[k] = {kk: o[kk] for kk in keep if kk in o}
        # statistiques de l'objet (mFlatPhysicalDamageMod, mPercentBaseHPRegenMod...) : nombres seulement
        items[k]["stats"] = {kk: vv for kk, vv in o.items() if isinstance(vv, (int, float)) and not isinstance(vv, bool)}
        c = items[k].get("mItemDataClient")
        if isinstance(c, dict):
            items[k]["mItemDataClient"] = {kk: c[kk] for kk in ("mDescription", "mTooltipData") if kk in c}
json.dump(items, open(f"{out}/bin_items.json", "w"), ensure_ascii=False)
st = get("https://raw.communitydragon.org/latest/game/fr_fr/data/menu/en_us/lol.stringtable.json")
st = st.get("entries", st)
st = {k: s for k, s in st.items() if k.startswith(("item_", "generatedtip_item_", "items_"))}
json.dump(st, open(f"{out}/stringtable_items.json", "w"), ensure_ascii=False)
json.dump({"ddragon": v}, open(f"{out}/version.json", "w"))
print("Data Dragon", v, "| objets du jeu", len(items), "| textes", len(st))
