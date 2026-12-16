#!/usr/bin/env python3
"""Carte de la hauteur de neige au sol d'ICON-CH1 (MétéoSuisse via Open-Meteo).

Interroge une grille régulière de points (lat/lon) en requêtes groupées, et
écrit data/snow_map.json : une grille de hauteurs de neige (cm) pour plusieurs
échéances. Aucune clé d'API : Open-Meteo est public. Si une requête échoue, les
points concernés restent vides (-1) ; si TOUT échoue, l'ancien fichier est conservé.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# Emprise : Alpes (du Mercantour au Valais / Mont-Blanc), maille ~5 km.
# Quota Open-Meteo gratuit : ~10 000 appels/jour (1 point = 1 appel). Avec
# ~3 500 points et 2 passages/jour on reste à ~7 000/jour ; ne pas descendre
# DLAT/DLON sans réduire l'emprise ou le nombre de passages.
LAT_MIN, LAT_MAX, DLAT = 43.8, 46.9, 0.045
LON_MIN, LON_MAX, DLON = 5.4, 8.4, 0.06
# Échéances (heures après maintenant). ICON-CH1 va à ~33 h.
FRAME_OFFSETS_H = [0, 6, 12, 18, 24, 30]
BATCH = 100
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "snow_map.json")


def frange(a, b, step):
    n = int(round((b - a) / step))
    return [round(a + i * step, 4) for i in range(n + 1)]


def get_json(url, tries=4):
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "trous-a-froid-snowmap"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as e:  # noqa
            last = e
            # 429 = limite de débit : on attend la minute suivante
            time.sleep(65 if "429" in str(e) else 3 * (k + 1))
    raise last


def fetch_batch(points, t_now):
    params = {
        "latitude": ",".join(str(p[0]) for p in points),
        "longitude": ",".join(str(p[1]) for p in points),
        "hourly": "snow_depth",
        "models": "meteoswiss_icon_ch1",
        "timezone": "UTC",
        "forecast_days": 3,
        "past_days": 1,
    }
    data = get_json("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params))
    if isinstance(data, dict):
        data = [data]
    return data


def depth_cm_at(loc, when_iso):
    hh = loc.get("hourly", {})
    times, vals = hh.get("time", []), hh.get("snow_depth", [])
    try:
        i = times.index(when_iso)
    except ValueError:
        return -1
    v = vals[i] if i < len(vals) else None
    return -1 if v is None else int(round(v * 100))   # m -> cm


def main():
    lats = frange(LAT_MIN, LAT_MAX, DLAT)[::-1]      # du nord au sud
    lons = frange(LON_MIN, LON_MAX, DLON)
    pts = [(la, lo) for la in lats for lo in lons]
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    frames_t = [(now + timedelta(hours=h)) for h in FRAME_OFFSETS_H]
    frames_iso = [t.strftime("%Y-%m-%dT%H:%M") for t in frames_t]
    grids = [[-1] * len(pts) for _ in frames_t]
    ok = 0
    for s in range(0, len(pts), BATCH):
        chunk = pts[s:s + BATCH]
        try:
            res = fetch_batch(chunk, now)
        except Exception as e:  # noqa
            print(f"[warn] lot {s}: {e}", file=sys.stderr)
            continue
        for j, loc in enumerate(res[:len(chunk)]):
            for f, iso in enumerate(frames_iso):
                grids[f][s + j] = depth_cm_at(loc, iso)
            ok += 1
        time.sleep(11)   # < 600 appels/minute (100 points par lot)
    valid = sum(1 for v in grids[0] if v >= 0)
    print(f"{ok}/{len(pts)} points reçus, {valid} valides à l'échéance 0")
    if valid == 0:
        print("Aucune donnée : fichier existant conservé.", file=sys.stderr)
        sys.exit(0)
    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model": "meteoswiss_icon_ch1",
        "lat_north": lats[0], "lon_west": lons[0],
        "dlat": DLAT, "dlon": DLON, "nlat": len(lats), "nlon": len(lons),
        "frames": [{"time": iso + "Z", "offset_h": h, "cm": g}
                   for iso, h, g in zip(frames_iso, FRAME_OFFSETS_H, grids)],
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(out, f, separators=(",", ":"))


if __name__ == "__main__":
    main()
