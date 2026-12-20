"""Sestaví seznam měst do meteogram/cities.json: obce s rozšířenou působností (205 ORP) a Praha.

Seznam ORP a jejich správní obce bere z RÚIAN (ČÚZK), polohu středu města z Geografických názvů ČÚZK
(bod jména města leží v centru, např. Krnov na Hlavním náměstí) a výšku z modelu terénu EU-DEM 25 m.
Kraj a okres jen jako údaj pro řazení a podtitulek.
Města mají vlastní část webu /mesta/<město>/, adresy se proto nekryjí se stanicemi ani středisky.
Zatím vývojová verze: fetch.py města zpracuje jen s METEOGRAMY_MESTA=1 (lokální server), na produkci se nic nemění.
Spouští se ručně, když chceme seznam obnovit:  .venv/bin/python meteogram/build_cities.py
"""

import json
import urllib.parse
from pathlib import Path

from build_places import slug
from build_resorts import elevations, get

HERE = Path(__file__).resolve().parent
OUT = HERE / "cities.json"
RUIAN = "https://ags.cuzk.cz/arcgis/rest/services/RUIAN/MapServer/{}/query"
GEONAMES = "https://ags.cuzk.cz/arcgis/rest/services/GEONAMES/Geonames/MapServer/0/query"
ORP, OBEC, OKRES, KRAJ = 14, 12, 15, 17


def query(url, where, fields, geometry=False):
    params = {"where": where, "outFields": fields, "returnGeometry": str(geometry).lower(), "outSR": 4326, "f": "json"}
    return [f for f in get(url + "?" + urllib.parse.urlencode(params))["features"]]


def main():
    orp = [f["attributes"] for f in query(RUIAN.format(ORP), "1=1", "kod,nazev,spravniobeckod,okres,vusc")]
    obce = {f["attributes"]["kod"]: f["attributes"] for f in query(
        RUIAN.format(OBEC), f"kod in ({','.join(str(o['spravniobeckod']) for o in orp)})", "kod,nazev,okres")}
    okresy = {f["attributes"]["kod"]: f["attributes"] for f in query(RUIAN.format(OKRES), "1=1", "kod,nazev,vusc")}
    kraje = {f["attributes"]["kod"]: f["attributes"]["nazev"] for f in query(RUIAN.format(KRAJ), "1=1", "kod,nazev")}

    names = sorted({obce[o["spravniobeckod"]]["nazev"] for o in orp})
    points = {}
    for i in range(0, len(names), 50):
        chunk = ",".join("'" + n.replace("'", "''") + "'" for n in names[i:i + 50])
        for f in query(GEONAMES, f"jmeno in ({chunk})", "jmeno,druh,lokalizace", geometry=True):
            a = f["attributes"]
            points.setdefault(a["jmeno"], []).append((a["lokalizace"], f["geometry"]["y"], f["geometry"]["x"], a["druh"]))

    cities, problems = [], []
    for o in orp:
        ob = obce[o["spravniobeckod"]]
        okres = okresy.get(ob["okres"]) if ob["okres"] else None
        kraj = kraje[okres["vusc"] if okres else o["vusc"]]
        okres_name = okres["nazev"] if okres else "Hlavní město Praha"
        # stejné jméno má víc obcí: správná je ta v okrese ORP
        cand = [p for p in points.get(ob["nazev"], []) if f"okr. {okres_name};" in p[0] and p[3] != "Část obce"]
        if len(cand) != 1:
            problems.append(f"{ob['nazev']} ({okres_name}): {len(cand)} bodů jména")
            if not cand:
                continue
        _, lat, lon, druh = cand[0]
        pid = slug(ob["nazev"])
        cities.append({"id": pid, "name": ob["nazev"], "kraj": kraj, "okres": okres_name, "lat": round(lat, 5),
                       "lon": round(lon, 5), "kind": "city", "druh": druh, "orp": o["kod"], "obec": ob["kod"]})

    elev = elevations({(c["lat"], c["lon"]) for c in cities})
    for c in cities:
        c["alt"] = round(elev[(c["lat"], c["lon"])])
    # dvě města na jedné adrese by se přepsala
    seen = {}
    for c in cities:
        if c["id"] in seen:
            problems.append(f"{c['name']}: stejná adresa jako {seen[c['id']]}")
        seen[c["id"]] = c["name"]
    cities.sort(key=lambda c: (c["kraj"], c["name"]))
    OUT.write_text(json.dumps(cities, ensure_ascii=False, indent=1))
    print(f"měst: {len(cities)} z {len(orp)} ORP -> {OUT}")
    for p in problems:
        print("  !", p)


if __name__ == "__main__":
    main()
