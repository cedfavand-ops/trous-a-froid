#!/usr/bin/env python3
"""Carte de la neige au sol d'ICON-CH1 sur la Haute-Savoie, maille 1 km.

Principe (pour tenir dans le quota gratuit d'Open-Meteo : 1 point = 1 appel) :
  1. ICON-CH1 est interrogé sur une grille de ~2 km (quelques centaines de
     points autour du département) : hauteur de neige + altitude du modèle.
  2. Une grille de 1 km est construite sur le département (masque = contour
     officiel) avec l'altitude réelle (MNT 90 m via l'API d'élévation
     d'Open-Meteo, mis en cache dans data/ha_dem.json).
  3. La neige de chaque maille de 1 km est estimée à partir des points voisins
     du modèle : moyenne pondérée + gradient d'altitude local (régression neige
     ~ altitude sur les voisins, borné), ce qui "affine" selon le relief réel.
Sortie : data/snow_map.json. Si tout échoue, l'ancien fichier est conservé.
"""
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "data")
POLY_FILE = os.path.join(DATA, "ha_polygon.json")
DEM_FILE = os.path.join(DATA, "ha_dem.json")
OUT = os.path.join(DATA, "snow_map.json")

# Grille fine (~1 km) : 0.009° de latitude ≈ 1,0 km ; 0.013° de longitude ≈ 1,0 km à 46°N
LAT_N, LAT_S, DLAT = 46.415, 45.675, 0.009
LON_W, LON_E, DLON = 5.80, 7.05, 0.013
# Grille modèle (~2 km), bornée aux abords du département
COARSE_STEP = 2            # une maille modèle toutes les 2 mailles fines
COARSE_MARGIN_KM = 5.0
FRAME_OFFSETS_H = [0, 6, 12, 18, 24, 30]
BATCH = 100
KM_LAT, KM_LON = 111.2, 77.3
RADIUS_KM, SIGMA_KM = 6.0, 3.0
GRAD_MAX_CM_PER_M = 0.5


def get_json(url, tries=4):
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "trous-a-froid-snowmap"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as e:  # noqa
            last = e
            time.sleep(65 if "429" in str(e) else 3 * (k + 1))
    raise last


def inside(poly, lon, lat):
    c = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            c = not c
        j = i
    return c


def dist_km(la1, lo1, la2, lo2):
    return math.hypot((la1 - la2) * KM_LAT, (lo1 - lo2) * KM_LON)


def build_grids(poly):
    nlat = int(round((LAT_N - LAT_S) / DLAT)) + 1
    nlon = int(round((LON_E - LON_W) / DLON)) + 1
    fine = []        # (r, c, lat, lon) uniquement dans le département
    for r in range(nlat):
        la = LAT_N - r * DLAT
        for c in range(nlon):
            lo = LON_W + c * DLON
            if inside(poly, lo, la):
                fine.append((r, c, la, lo))
    # points modèle : grille 2 km, gardés s'ils sont dans le département
    # ou à moins de COARSE_MARGIN_KM d'un sommet du contour
    coarse = []
    for r in range(-2, nlat + 2, COARSE_STEP):
        la = LAT_N - r * DLAT
        for c in range(-3, nlon + 3, COARSE_STEP):
            lo = LON_W + c * DLON
            if inside(poly, lo, la) or any(dist_km(la, lo, p[1], p[0]) < COARSE_MARGIN_KM for p in poly[::3]):
                coarse.append((round(la, 4), round(lo, 4)))
    return nlat, nlon, fine, coarse


def fetch_dem(fine):
    """Altitudes (m) des mailles fines, en cache dans ha_dem.json."""
    try:
        with open(DEM_FILE) as f:
            d = json.load(f)
        if d.get("n") == len(fine):
            return d["z"]
    except Exception:
        pass
    z = []
    try:
        for s in range(0, len(fine), BATCH):
            ch = fine[s:s + BATCH]
            q = urllib.parse.urlencode({"latitude": ",".join(f"{p[2]:.4f}" for p in ch),
                                        "longitude": ",".join(f"{p[3]:.4f}" for p in ch)})
            res = get_json("https://api.open-meteo.com/v1/elevation?" + q)
            z.extend(int(round(v)) for v in res["elevation"])
            time.sleep(1)
        with open(DEM_FILE, "w") as f:
            json.dump({"n": len(fine), "z": z}, f, separators=(",", ":"))
        return z
    except Exception as e:  # noqa
        print(f"[warn] MNT indisponible ({e}) : pas d'affinage par l'altitude", file=sys.stderr)
        return None


def fetch_coarse(points):
    """-> liste (elevation_modele, {iso: cm}) ou None par point."""
    out = []
    for s in range(0, len(points), BATCH):
        ch = points[s:s + BATCH]
        params = {
            "latitude": ",".join(str(p[0]) for p in ch),
            "longitude": ",".join(str(p[1]) for p in ch),
            "hourly": "snow_depth", "models": "meteoswiss_icon_ch1",
            "timezone": "UTC", "forecast_days": 3, "past_days": 1,
        }
        try:
            res = get_json("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params))
            if isinstance(res, dict):
                res = [res]
            for loc in res[:len(ch)]:
                hh = loc.get("hourly", {})
                m = {}
                for t, v in zip(hh.get("time", []), hh.get("snow_depth", [])):
                    if v is not None:
                        m[t] = v * 100.0        # m -> cm
                out.append((loc.get("elevation"), m))
            out.extend([None] * (len(ch) - len(res)))
        except Exception as e:  # noqa
            print(f"[warn] lot {s}: {e}", file=sys.stderr)
            out.extend([None] * len(ch))
        time.sleep(11)      # < 600 appels / minute
    return out


def downscale(fine, z_fine, coarse, cdata, iso):
    """Neige (cm, int) sur les mailles fines pour l'échéance `iso`."""
    pts = []
    for (la, lo), d in zip(coarse, cdata):
        if d is None or iso not in d[1]:
            continue
        pts.append((la, lo, d[0] if d[0] is not None else 0.0, d[1][iso]))
    res = []
    for i, (r, c, la, lo) in enumerate(fine):
        z = z_fine[i] if z_fine else None
        nb = []
        for (pla, plo, pz, s) in pts:
            dkm = dist_km(la, lo, pla, plo)
            if dkm <= RADIUS_KM:
                nb.append((math.exp(-(dkm / SIGMA_KM) ** 2), pz, s))
        if not nb:
            res.append(-1)
            continue
        sw = sum(w for w, _, _ in nb)
        sbar = sum(w * s for w, _, s in nb) / sw
        if z is None:
            res.append(int(round(sbar)))
            continue
        zbar = sum(w * pz for w, pz, _ in nb) / sw
        var = sum(w * (pz - zbar) ** 2 for w, pz, _ in nb) / sw
        b = 0.0
        if var > 400 and sbar > 0:       # écart-type d'altitude > 20 m
            cov = sum(w * (pz - zbar) * (s - sbar) for w, pz, s in nb) / sw
            b = max(0.0, min(GRAD_MAX_CM_PER_M, cov / var))
        pred = sbar + b * max(-800.0, min(800.0, z - zbar))
        smax = max(s for _, _, s in nb)
        pred = max(0.0, min(pred, 1.5 * smax + 20.0))
        res.append(int(round(pred)))
    return res


def main():
    with open(POLY_FILE) as f:
        poly = json.load(f)["geometry"]["coordinates"][0]
    nlat, nlon, fine, coarse = build_grids(poly)
    print(f"{len(fine)} mailles de 1 km, {len(coarse)} points modèle à interroger")
    z_fine = fetch_dem(fine)

    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    isos = [(now + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in FRAME_OFFSETS_H]
    cdata = fetch_coarse(coarse)
    got = sum(1 for d in cdata if d)
    print(f"{got}/{len(coarse)} points modèle reçus")
    if got == 0:
        print("Aucune donnée : fichier existant conservé.", file=sys.stderr)
        sys.exit(0)

    frames = []
    idx = [r * nlon + c for r, c, _, _ in fine]
    for h, iso in zip(FRAME_OFFSETS_H, isos):
        vals = downscale(fine, z_fine, coarse, cdata, iso)
        grid = [-1] * (nlat * nlon)
        for k, v in zip(idx, vals):
            grid[k] = v
        frames.append({"time": iso + "Z", "offset_h": h, "cm": grid})
    zgrid = None
    if z_fine:
        zgrid = [-1] * (nlat * nlon)
        for k, z in zip(idx, z_fine):
            zgrid[k] = z
    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model": "meteoswiss_icon_ch1", "downscaled": bool(z_fine),
        "lat_north": LAT_N, "lon_west": LON_W, "dlat": DLAT, "dlon": DLON,
        "nlat": nlat, "nlon": nlon, "elev_m": zgrid, "frames": frames,
    }
    os.makedirs(DATA, exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(out, f, separators=(",", ":"))


if __name__ == "__main__":
    main()
