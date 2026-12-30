#!/usr/bin/env python3
"""
build_impacts.py — build the data behind tcviewer.org/impacts/ ("Storm Hazards & Impacts").

For every Atlantic / East-Pacific storm since 1988 whose 34-kt wind radii touched a U.S. county,
writes impacts/data/storms/<slug>.json with county-level hazards and impacts, plus
impacts/data/index.json (the storm list with headline numbers).

    python3 build_impacts.py                 # build everything (downloads are cached)
    python3 build_impacts.py --only helene-2024 ian-2022
    python3 build_impacts.py --skip-rain     # skip the PRISM rainfall step (slowest download)
    python3 build_impacts.py --recent        # quick update of storms active in the last 30 days:
                                             # wind, landfall, rain, high-water marks only (used by the
                                             # 6-hourly refresh-data workflow); other data are kept

Needs: shapely>=2 numpy pandas openpyxl tifffile imagecodecs, and for the modeled wind tcwindprofile >= 2.2.0
(pip install --upgrade tcwindprofile; without it, or with an older release, each storm keeps its last modeled wind).

Inputs (all public; cached under .impacts_cache/, which is git-ignored):
  wind      data/basin_NA.json, data/basin_EP.json (IBTrACS, built by process_storms.py):
            34/50/64-kt wind-radii swaths, built exactly like the main viewer draws them;
            modeled wind field (windmodel.py, Chavas's tcwindprofile package) swept over a 0.05-deg land grid:
            per county peak wind, share reaching 34/50/64 kt and hours of each, for two asymmetry options
  rain      PRISM daily precipitation, 4 km (PRISM Group, Oregon State Univ.), CONUS only
  surge     USGS STN high-water marks (flood height above ground; coastal vs riverine),
            plus the peak observed / modeled surge per landfall from Klotzbach et al. (2026)
  outages   DOE/ORNL EAGLE-I county customers without power, every 15 min, Nov 2014 on (Figshare, CC BY 4.0)
  impacts   NCEI Storm Events (county deaths, injuries, property & crop damage, tornadoes),
            Muller et al. (2026) CONUS direct-fatality database (deaths by state & cause),
            normalized damage per storm and landfall (Mooney et al. 2026, Zenodo 19175457, 2023 USD)
  people    geo/county_pop.json (Census Vintage 2024)
"""
import argparse, datetime as dt, gzip, io, json, math, os, re, sys, time, urllib.request, zipfile
from collections import defaultdict

import numpy as np

try:
    import shapely
    from shapely.geometry import Polygon, MultiPolygon, Point, shape, mapping
    from shapely.ops import unary_union
    from shapely.strtree import STRtree
except ImportError:
    sys.exit("needs shapely >= 2:  pip install shapely")

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, ".impacts_cache")
OUT = os.path.join(HERE, "impacts", "data")
YEAR0 = 1988                         # wind radii: NHC best track from 2004; 1988-2003 from the Extended Best
                                     # Track (real-time operational estimates; Atlantic 1988+, E/C Pacific 1990+),
                                     # merged into data/basin_*.json by process_storms.py
SE_YEAR0 = 1996                      # NCEI Storm Events has tropical-storm/hurricane event types and narratives
                                     # only from 1996; earlier files hold just tornado/thunderstorm-wind/hail rows,
                                     # which can't be tied to a storm, so storms before 1996 get no Storm Events data
UA = {"User-Agent": "tcviewer.org impacts builder (Purdue Chavas lab)"}

KLOTZBACH_XLSX = "44304_2026_257_MOESM2_ESM1.xlsx"   # Klotzbach et al. (2026) supplementary table
MULLER_URL = ("https://raw.githubusercontent.com/DrJoMuller/CONUS-TC-Fatalities-1963-2024/main/"
              "GitHub_CONUS%20TC%20Fatalities%201963%E2%80%932024.xlsx")
SE_LIST = "https://www.ncei.noaa.gov/pub/data/swdi/stormevents/csvfiles/"
ZONES_URL = "https://www.weather.gov/source/gis/Shapefiles/County/bp16ap26.dbx"
STN = "https://api.waterdata.usgs.gov/stnservices/"   # moved from stn.wim.usgs.gov/STNServices (Oct 2026)
PRISM = "https://services.nacse.org/prism/data/get/us/4km/ppt/{ymd}"


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def fetch(url, dest, timeout=300, retries=3, refresh=False):
    """Download url to dest (cached unless refresh)."""
    if not refresh and os.path.exists(dest) and os.path.getsize(dest) > 0:
        return dest
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    for k in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r, open(dest + ".tmp", "wb") as f:
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    f.write(b)
            os.replace(dest + ".tmp", dest)
            return dest
        except Exception as e:
            log(f"  fetch failed ({k+1}/{retries}) {url}: {e}")
            time.sleep(3 * (k + 1))
    return None


# ----------------------------------------------------------------------------------------------
# geography
# ----------------------------------------------------------------------------------------------
def topo_features(path):
    topo = json.loads(gzip.open(path).read())
    obj = topo["objects"][next(iter(topo["objects"]))]
    tr = topo.get("transform")
    arcs = []
    for a in topo["arcs"]:
        if tr:
            (sx, sy), (tx, ty) = tr["scale"], tr["translate"]
            x = y = 0; pts = []
            for p in a:
                x += p[0]; y += p[1]; pts.append((x * sx + tx, y * sy + ty))
        else:
            pts = [tuple(p) for p in a]
        arcs.append(pts)

    def ring(idx):
        pts = []
        for i in idx:
            a = arcs[i] if i >= 0 else arcs[~i][::-1]
            pts.extend(a if not pts else a[1:])
        return pts

    out = []
    for g in obj["geometries"]:
        if g["type"] == "Polygon":
            polys = [g["arcs"]]
        elif g["type"] == "MultiPolygon":
            polys = g["arcs"]
        else:
            continue
        parts = []
        for p in polys:
            rings = [ring(r) for r in p]
            if len(rings[0]) >= 4:
                parts.append(Polygon(rings[0], [r for r in rings[1:] if len(r) >= 4]))
        geom = shapely.make_valid(MultiPolygon(parts) if len(parts) > 1 else parts[0])
        out.append((g.get("properties", {}), geom))
    return out


class Counties:
    def __init__(self):
        feats = topo_features(os.path.join(HERE, "geo", "counties.topo.json.gz"))
        pop = json.load(open(os.path.join(HERE, "geo", "county_pop.json")))["pop"]
        self.ids = [p["GEOID"] for p, _ in feats]
        self.name = {p["GEOID"]: p["NAME"] for p, _ in feats}
        self.st = {p["GEOID"]: p["STUSPS"] for p, _ in feats}
        self.geom = [g for _, g in feats]
        self.idx = {g: i for i, g in enumerate(self.ids)}
        self.pop = {g: pop.get(g) for g in self.ids}
        self.tree = STRtree(self.geom)
        self.area = np.array([g.area for g in self.geom])
        self.cent = np.array([[g.representative_point().x, g.representative_point().y] for g in self.geom])
        for g in self.geom:
            shapely.prepare(g)
        # name lookup for zone fallback: (state, normalised county name) -> GEOID
        self.by_name = {}
        for g in self.ids:
            self.by_name[(self.st[g], norm_name(self.name[g]))] = g

    def at(self, lon, lat, tol=0.0):
        """GEOID of the county containing (lon, lat); with tol>0 also the nearest within tol deg."""
        pt = Point(lon, lat)
        hit = self.tree.query(pt, predicate="intersects")
        if len(hit):
            return self.ids[int(hit[0])]
        if tol > 0:
            near = self.tree.query(pt.buffer(tol))
            if len(near):
                best = min(near, key=lambda i: self.geom[i].distance(pt))
                return self.ids[int(best)]
        return None


def norm_name(s):
    s = s.upper().replace("SAINT ", "ST ").replace("ST. ", "ST ").replace(".", "").replace("'", "")
    for w in (" COUNTY", " PARISH", " BOROUGH", " CENSUS AREA", " MUNICIPIO", " CITY AND BOROUGH"):
        s = s.replace(w, "")
    return re.sub(r"\s+", " ", s).strip()


# ----------------------------------------------------------------------------------------------
# wind-radii swaths — a port of the viewer's footprint()/swathPolys() (index.html)
# ----------------------------------------------------------------------------------------------
R_EARTH, NM2KM = 6371.0, 1.852


def dest(lat, lon, brg, dist_nm):
    d = dist_nm * NM2KM / R_EARTH
    br = math.radians(brg); la1 = math.radians(lat); lo1 = math.radians(lon)
    la2 = math.asin(math.sin(la1) * math.cos(d) + math.cos(la1) * math.sin(d) * math.cos(br))
    lo2 = lo1 + math.atan2(math.sin(br) * math.sin(d) * math.cos(la1), math.cos(d) - math.sin(la1) * math.sin(la2))
    d2 = (math.degrees(lo2) - lon + 540) % 360 - 180
    return math.degrees(la2), lon + d2


def radius_at(b, v):
    b %= 360
    x = (b - 45 + 360) % 360
    seg = int(x // 90); t = (x - seg * 90) / 90
    return v[seg] * (1 - t) + v[(seg + 1) % 4] * t


def footprint(lat, lon, radii):
    v = [0 if (r is None or r < 0) else r for r in radii]
    if not any(x > 0 for x in v):
        return None
    pts = []
    for b in range(0, 360, 3):
        r = radius_at(b, v)
        if r > 0:
            la, lo = dest(lat, lon, b, r); pts.append((lo, la))
        else:
            pts.append((lon, lat))
    if len(pts) < 3:
        return None
    p = Polygon(pts)
    return p if p.is_valid else p.buffer(0)


def hav_nm(la1, lo1, la2, lo2):
    p = math.pi / 180
    a = math.sin((la2 - la1) * p / 2) ** 2 + math.cos(la1 * p) * math.cos(la2 * p) * math.sin((lo2 - lo1) * p / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(min(1, a))) / NM2KM


def min_pos(r):
    v = [x for x in r if x is not None and x > 0]
    return min(v) if v else 0


def swath(items):
    """items[i] = (lat, lon, [ne,se,sw,nw]) or None -> shapely geometry (union) or None."""
    polys = []
    for i, a in enumerate(items):
        if not a:
            continue
        f = footprint(*a)
        if f is not None and not f.is_empty:
            polys.append(f)
        b = items[i + 1] if i + 1 < len(items) else None
        if not b:
            continue
        dnm = hav_nm(a[0], a[1], b[0], b[1])
        sc = min(min_pos(a[2]), min_pos(b[2]))
        if sc <= 0:
            continue
        n = min(200, max(0, math.ceil(dnm / (sc * 0.33)) - 1))
        for k in range(1, n + 1):
            t = k / (n + 1)
            rad = [((x or 0) + ((y or 0) - (x or 0)) * t) for x, y in zip(a[2], b[2])]
            f = footprint(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, rad)
            if f is not None and not f.is_empty:
                polys.append(f)
    if not polys:
        return None
    u = unary_union(polys)
    return u if not u.is_empty else None


# ----------------------------------------------------------------------------------------------
# storms
# ----------------------------------------------------------------------------------------------
def load_storms():
    idx = json.load(open(os.path.join(HERE, "data", "index.json")))
    F = idx["meta"]["fields"]; ix = {k: i for i, k in enumerate(F)}
    basins = {b: json.load(open(os.path.join(HERE, "data", f"basin_{b}.json"))) for b in ("NA", "EP")}
    out = []
    for s in idx["storms"]:
        if s["basin"] not in basins or (s.get("year") or 0) < YEAR0:
            continue
        pts = basins[s["basin"]].get(s["sid"])
        if not pts:
            continue
        P = []
        for p in pts:
            g = lambda k: p[ix[k]] if ix[k] < len(p) else None
            P.append({"t": g("t"), "lat": g("lat"), "lon": g("lon"), "vmax": g("vmax"), "pmin": g("pmin"),
                      "sshs": g("sshs"), "nat": g("nat"), "lf": g("lf"), "d2l": g("d2l"),
                      "spd": g("spd"), "dir": g("dir"),
                      "r34": [g("r34ne"), g("r34se"), g("r34sw"), g("r34nw")],
                      "r50": [g("r50ne"), g("r50se"), g("r50sw"), g("r50nw")],
                      "r64": [g("r64ne"), g("r64se"), g("r64sw"), g("r64nw")]})
        out.append({**s, "pts": P})
    return out


def tparse(t):
    return dt.datetime.strptime(t, "%Y%m%d%H%M").replace(tzinfo=dt.timezone.utc)


def near_us(p):
    la, lo = p["lat"], p["lon"]
    if la is None or lo is None:
        return False
    return ((14 <= la <= 52 and -128 <= lo <= -60) or (16 <= la <= 25 and -165 <= lo <= -150))


def slugify(name, year, sid):
    n = name.lower() if name and name != "UNNAMED" else sid.lower()
    return re.sub(r"[^a-z0-9]+", "-", n).strip("-") + f"-{year}"


def wind_stage(s, C):
    """Swaths, county wind fractions, U.S. time window, landfalls. None if no U.S. county touched."""
    P = [p for p in s["pts"] if p["lon"] is not None and p["lon"] < 0]
    if not any(near_us(p) for p in P):
        return None
    def items(k):
        return [((p["lat"], p["lon"], p[k]) if any(x and x > 0 for x in p[k]) else None) for p in P]
    u34 = swath(items("r34"))
    if u34 is None:
        return None
    cand = C.tree.query(u34, predicate="intersects")
    if not len(cand):
        return None
    u = {"r34": u34, "r50": swath(items("r50")), "r64": swath(items("r64"))}
    counties = {}
    for i in cand:
        g = C.geom[i]; a = C.area[i]
        f = []
        for k in ("r34", "r50", "r64"):
            f.append(0.0 if u[k] is None or not u[k].intersects(g) else round(g.intersection(u[k]).area / a, 4))
        if f[0] > 0:
            counties[C.ids[i]] = {"w": f}
    if not counties:
        return None
    us = unary_union([C.geom[C.idx[g]] for g in counties]); shapely.prepare(us)
    tin = []
    for p in P:
        if any(x and x > 0 for x in p["r34"]):
            fp = footprint(p["lat"], p["lon"], p["r34"])
            if fp is not None and us.intersects(fp):
                tin.append(p["t"])
    if not tin:
        tin = [P[0]["t"], P[-1]["t"]]
    lfs = []
    for p in P:
        if p["lf"] == 1:
            g = C.at(p["lon"], p["lat"], tol=0.3)
            if g:
                lfs.append({"t": p["t"], "lat": p["lat"], "lon": p["lon"], "vmax": p["vmax"], "pmin": p["pmin"],
                            "sshs": p["sshs"], "county": g, "st": C.st[g], "cname": C.name[g]})
    if not lfs and (is_recent(P[-1]["t"], 365) or (s.get("year") or 0) < 2004):
        lfs = track_landfalls(P, C)     # NHC adds landfall records only with its post-season best track, and
                                        # HURDAT2 lacks them for some pre-2004 storms (e.g. Iniki 1992 on Kauai)
    return {"u": u, "counties": counties, "t0": min(tin), "t1": max(tin), "landfalls": lfs, "P": P}


# ----------------------------------------------------------------------------------------------
# Modeled wind exposure: Chavas tcwindprofile wind field (windmodel.py) swept along the track over a
# 0.05-deg land grid; per county and per asymmetry option ("a" = motion, "q" = fit to the quadrant radii)
# ----------------------------------------------------------------------------------------------
WM_DOMAINS = {"conus": (-125.0, -66.5, 24.0, 50.0), "pr": (-68.2, -64.4, 17.5, 18.8),
              "hi": (-160.6, -154.6, 18.7, 22.4)}
WM_RES = 0.05            # deg
WM_STEP_KM, WM_STEP_H = 4.0, 0.5     # sub-step the track: <= 4 km of storm motion and <= 30 min
WM_THR = (34, 50, 64)    # kt  (39, 58, 74 mph)
WM_KEEP_KT = 30          # store counties whose modeled peak reaches this in either option
WM_KEYS = {"motion": "a", "quadfit": "q"}


class WindGrid:
    """Land cells (0.05 deg) of the U.S. counties in the CONUS, Puerto Rico and Hawaii domains, flattened,
    with their county index; counties too small to hold a cell centre get their representative point."""
    def __init__(self, C):
        lon, lat, cid = [], [], []
        for k, (x0, x1, y0, y1) in WM_DOMAINS.items():
            nx, ny = int(round((x1 - x0) / WM_RES)), int(round((y1 - y0) / WM_RES))
            X, Y = np.meshgrid(x0 + (np.arange(nx) + 0.5) * WM_RES, y0 + (np.arange(ny) + 0.5) * WM_RES)
            cache = os.path.join(CACHE, f"wm_{k}_county_index.npy")
            if os.path.exists(cache) and np.load(cache).size == X.size:
                c = np.load(cache)
            else:
                pi, gi = C.tree.query(shapely.points(X.ravel(), Y.ravel()), predicate="intersects")
                c = np.full(X.size, -1, np.int32); c[pi] = gi; np.save(cache, c)
            m = c >= 0
            lon.append(X.ravel()[m]); lat.append(Y.ravel()[m]); cid.append(c[m])
        cid = np.concatenate(cid)
        have = np.zeros(len(C.ids), bool); have[cid] = True
        inside = lambda x, y: any(x0 <= x <= x1 and y0 <= y <= y1 for x0, x1, y0, y1 in WM_DOMAINS.values())
        extra = [i for i in np.nonzero(~have)[0] if inside(*C.cent[i])]
        self.lon = np.concatenate(lon + [C.cent[extra, 0]]).astype(np.float64)
        self.lat = np.concatenate(lat + [C.cent[extra, 1]]).astype(np.float64)
        self.cid = np.concatenate([cid, np.array(extra, np.int32)])
        self.coslat = np.cos(np.radians(self.lat))
        self.n_county = np.bincount(self.cid, minlength=len(C.ids))


def _interp_track(P):
    """Track sub-steps: yields (weight_h, lat, lon, vmax, r34[4], spd_kt, dir_deg)."""
    Q = [p for p in P if p["lat"] is not None and p["lon"] is not None and p["vmax"] is not None]
    # Radii missing (None) at a track point -- e.g. landfall records between synoptic times, which the Extended
    # Best Track (pre-2004) never has -- are interpolated in time from the nearest points that have them
    # (within 12 h on both sides); a 0 radius is a real "no 34-kt winds" and is kept.
    tt = np.array([tparse(p["t"]).timestamp() / 3600 for p in Q])
    R34 = np.array([[np.nan if x is None else max(x, 0.0) for x in p["r34"]] for p in Q], float).reshape(-1, 4)
    for j in range(4):
        ok = np.isfinite(R34[:, j])
        if not ok.any():
            continue
        tv = tt[ok]
        for i in np.nonzero(~ok)[0]:
            k = np.searchsorted(tv, tt[i])
            if 0 < k < len(tv) and tt[i] - tv[k - 1] <= 12 and tv[k] - tt[i] <= 12:
                R34[i, j] = np.interp(tt[i], tv, R34[ok, j])
    R34 = np.nan_to_num(R34, nan=0.0)
    def uv(p):
        if p["spd"] is None or p["dir"] is None:
            return None
        d = math.radians(p["dir"]); return p["spd"] * math.sin(d), p["spd"] * math.cos(d)
    for i, (a, b) in enumerate(zip(Q[:-1], Q[1:])):
        h = tt[i + 1] - tt[i]
        if h <= 0 or h > 12:
            continue
        ra, rb = list(R34[i]), list(R34[i + 1])
        if max(ra) <= 0 and max(rb) <= 0:
            continue
        km = hav_nm(a["lat"], a["lon"], b["lat"], b["lon"]) * 1.852
        # segment motion, used where the best track has no speed/direction
        dy = (b["lat"] - a["lat"]) * 60; dx = (b["lon"] - a["lon"]) * 60 * math.cos(math.radians(0.5 * (a["lat"] + b["lat"])))
        seg = (dx / h, dy / h)
        ua, ub = uv(a) or seg, uv(b) or seg
        n = max(1, int(math.ceil(max(h / WM_STEP_H, km / WM_STEP_KM))))
        for k in range(n):
            w = k / n
            u = ua[0] + w * (ub[0] - ua[0]); v = ua[1] + w * (ub[1] - ua[1])
            yield (h / n, a["lat"] + w * (b["lat"] - a["lat"]), a["lon"] + w * (b["lon"] - a["lon"]),
                   a["vmax"] + w * (b["vmax"] - a["vmax"]), [x + w * (y - x) for x, y in zip(ra, rb)],
                   math.hypot(u, v), math.degrees(math.atan2(u, v)) % 360)


def wm_meta():
    import windmodel as WM
    try:
        from importlib.metadata import version
        ver = version("tcwindprofile")
    except Exception:
        ver = None
    return {"model": "tcwindprofile", "version": ver, "keys": {v: k for k, v in WM_KEYS.items()},
            "fields": ["peak_kt", "f34", "f50", "f64", "h34", "h50", "h64"], "res_deg": WM_RES,
            "wind": "1-min sustained, 10 m, open exposure (no land reduction)"}


def windmodel_stage(W, C, G):
    """Peak modeled wind, share of the county reaching 34/50/64 kt and the longest duration of each, for both
    asymmetry options. Returns {GEOID: {"a": [...], "q": [...]}} or None."""
    import windmodel as WM
    steps = [st for st in _interp_track(W["P"]) if near_us({"lat": st[1], "lon": st[2]})]
    if not steps:
        return None
    lo0, lo1 = min(s[2] for s in steps) - 12, max(s[2] for s in steps) + 12
    la0, la1 = min(s[1] for s in steps) - 10, max(s[1] for s in steps) + 10
    near = np.nonzero((G.lon > lo0) & (G.lon < lo1) & (G.lat > la0) & (G.lat < la1))[0]
    if not len(near):
        return None
    glon, glat, gcos = G.lon[near], G.lat[near], G.coslat[near]
    pk = {m: np.zeros(len(near), np.float32) for m in WM.MODES}
    hr = {m: np.zeros((len(WM_THR), len(near)), np.float32) for m in WM.MODES}
    thr = np.array(WM_THR, float)[:, None] * WM.KT
    R = 6371e3; used = 0
    for wh, la, lo, vm, r34, spd, dr in steps:
        Pt = WM.Point(la, lo, vm, r34, spd, dr)
        if not Pt.ok:
            continue
        dlat = Pt.rcut / R * 180 / math.pi
        sel = np.nonzero((np.abs(glat - la) < dlat) & (np.abs(glon - lo) * np.maximum(gcos, 0.2) < dlat))[0]
        if not len(sel):
            continue
        dy = np.radians(glat[sel] - la) * R
        dx = np.radians(glon[sel] - lo) * R * 0.5 * (gcos[sel] + math.cos(math.radians(la)))
        r = np.hypot(dx, dy); k = r < Pt.rcut
        sel, dx, dy = sel[k], dx[k], dy[k]
        if not len(sel):
            continue
        used += 1
        for m in WM.MODES:
            s = Pt.speed(dx, dy, m)
            pk[m][sel] = np.maximum(pk[m][sel], s / WM.KT)
            hr[m][:, sel] += wh * (s[None, :] >= thr)
    if not used:
        return None
    cid = G.cid[near]
    nC = len(C.ids); res = {}
    for m in WM.MODES:
        mx = np.zeros(nC, np.float32); np.maximum.at(mx, cid, pk[m])
        fr = [np.bincount(cid, weights=(pk[m] >= t), minlength=nC) / np.maximum(G.n_county, 1) for t in WM_THR]
        hx = []
        for j in range(len(WM_THR)):
            a = np.zeros(nC, np.float32); np.maximum.at(a, cid, hr[m][j]); hx.append(a)
        res[m] = [mx] + fr + hx                  # peak kt, share >= 34/50/64 kt, longest hours >= 34/50/64 kt
    out = {}
    for i in np.nonzero(np.maximum(*[res[m][0] for m in WM.MODES]) >= WM_KEEP_KT)[0]:
        out[C.ids[i]] = {WM_KEYS[m]: [round(float(res[m][0][i]), 1)] + [round(float(f[i]), 3) for f in res[m][1:4]]
                         + [round(float(h[i]), 1) for h in res[m][4:]] for m in WM.MODES}
    return out or None


def is_recent(t, days):
    return tparse(t) >= dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)


def sshs_of(v):
    if v is None:
        return None
    return -1 if v < 34 else 0 if v < 64 else 1 if v < 83 else 2 if v < 96 else 3 if v < 113 else 4 if v < 137 else 5


def track_landfalls(P, C):
    """Estimated U.S. landfalls for a track without official landfall records (operational or provisional
    best track): wherever the centre moves from water onto a U.S. county, found by bisecting the segment
    (a centre already over land elsewhere, e.g. crossing from Mexico, is not a landfall).
    A new crossing within 12 h of the previous one (the centre wobbling along the coast) is ignored."""
    out, last = [], None
    pts = [p for p in P if p["lat"] is not None and p["lon"] is not None]
    for a, b in zip(pts, pts[1:]):
        if a.get("d2l") == 0 or C.at(a["lon"], a["lat"]):
            continue                    # must come from water (IBTrACS distance-to-land 0 = over land, e.g. Mexico)
        end = 1.0 if C.at(b["lon"], b["lat"]) else None
        if end is None:                 # both ends over water: the centre may still cross a small island between fixes
            end = next((k / 24 for k in range(1, 24)
                        if C.at(a["lon"] + k / 24 * (b["lon"] - a["lon"]), a["lat"] + k / 24 * (b["lat"] - a["lat"]))), None)
            if end is None:
                continue
        lo, hi = 0.0, end
        for _ in range(14):
            m = (lo + hi) / 2
            if C.at(a["lon"] + m * (b["lon"] - a["lon"]), a["lat"] + m * (b["lat"] - a["lat"])):
                hi = m
            else:
                lo = m
        la, ln = a["lat"] + hi * (b["lat"] - a["lat"]), a["lon"] + hi * (b["lon"] - a["lon"])
        ta, tb = tparse(a["t"]), tparse(b["t"])
        t = ta + (tb - ta) * hi
        if last and (t - last).total_seconds() < 12 * 3600:
            continue
        last = t
        mix = lambda k: None if a[k] is None or b[k] is None else a[k] + hi * (b[k] - a[k])
        v = mix("vmax"); v = None if v is None else int(round(v / 5) * 5)
        pm = mix("pmin"); pm = None if pm is None else int(round(pm))
        cat = sshs_of(v) if min(a["sshs"] if a["sshs"] is not None else 0, b["sshs"] if b["sshs"] is not None else 0) > -2 else b["sshs"]
        g = C.at(ln, la, tol=0.05)
        if g:
            out.append({"t": t.strftime("%Y%m%d%H%M"), "lat": round(la, 2), "lon": round(ln, 2), "vmax": v, "pmin": pm,
                        "sshs": cat, "county": g, "st": C.st[g], "cname": C.name[g], "est": 1})
    return out


def geo_out(g, tol=0.02):
    """Simplified geometry -> list of polygons, each a list of rings of [lon,lat] (3 decimals)."""
    if g is None:
        return []
    g = g.simplify(tol, preserve_topology=True)
    polys = [g] if g.geom_type == "Polygon" else [x for x in getattr(g, "geoms", []) if x.geom_type == "Polygon"]
    out = []
    for p in polys:
        if p.area < 1e-4:
            continue
        rings = [p.exterior] + list(p.interiors)
        out.append([[[round(x, 3), round(y, 3)] for x, y in r.coords] for r in rings])
    return out


# ----------------------------------------------------------------------------------------------
# NCEI Storm Events: deaths, injuries, damage, tornadoes per county
# ----------------------------------------------------------------------------------------------
TC_TYPES = {"Hurricane", "Hurricane (Typhoon)", "Tropical Storm", "Tropical Depression", "Storm Surge/Tide"}
SE_COLS = ["BEGIN_YEARMONTH", "BEGIN_DAY", "BEGIN_TIME", "EVENT_ID", "EPISODE_ID", "STATE_FIPS", "EVENT_TYPE",
           "CZ_TYPE", "CZ_FIPS", "CZ_NAME", "CZ_TIMEZONE", "INJURIES_DIRECT", "INJURIES_INDIRECT",
           "DEATHS_DIRECT", "DEATHS_INDIRECT", "DAMAGE_PROPERTY", "DAMAGE_CROPS", "TOR_F_SCALE",
           "BEGIN_LAT", "BEGIN_LON", "EPISODE_NARRATIVE", "EVENT_NARRATIVE", "MAGNITUDE", "STATE"]
KEYWORDS = re.compile(r"hurricane|tropical|remnant|post-tropical|subtropical", re.I)
ZONE_WORDS = re.compile(r"\b(COASTAL|INLAND|NORTHERN|SOUTHERN|EASTERN|WESTERN|CENTRAL|UPPER|LOWER|INTERIOR|"
                        r"MAINLAND|NORTHWEST|NORTHEAST|SOUTHWEST|SOUTHEAST|NORTH|SOUTH|EAST|WEST|OUTER|"
                        r"BARRIER ISLANDS?|ISLANDS?|BEACHES|COUNTY|PARISH|LOWLANDS|MOUNTAINS|PIEDMONT|TIDAL|HIGHER ELEVATIONS)\b")


def money(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return 0.0
    s = str(v).strip().upper()
    if not s:
        return 0.0
    m = re.match(r"^([0-9.]*)\s*([KMBH]?)$", s)
    if not m:
        return 0.0
    x = float(m.group(1)) if m.group(1) not in ("", ".") else (1.0 if m.group(2) else 0.0)
    return x * {"": 1, "H": 100, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2)]


def load_storm_events(C):
    import pandas as pd
    cache = os.path.join(CACHE, "se_tc.pkl")
    files = sorted(f for f in os.listdir(os.path.join(CACHE, "se")) if f.endswith(".csv.gz")) \
        if os.path.isdir(os.path.join(CACHE, "se")) else []
    have_years = {int(re.search(r"_d(\d{4})_", f).group(1)) for f in files}
    lst = urllib.request.urlopen(urllib.request.Request(SE_LIST, headers=UA), timeout=60).read().decode()
    names = sorted(set(re.findall(r"StormEvents_details-ftp_v1\.0_d(\d{4})_c(\d{8})\.csv\.gz", lst)))
    want = {}
    for y, c in names:
        if int(y) >= max(YEAR0, SE_YEAR0):
            want[int(y)] = f"StormEvents_details-ftp_v1.0_d{y}_c{c}.csv.gz"
    stale = False
    for y, f in want.items():
        p = os.path.join(CACHE, "se", f)
        if not os.path.exists(p):
            for old in [x for x in files if f"_d{y}_" in x]:
                os.remove(os.path.join(CACHE, "se", old))
            log(f"  Storm Events {y}: downloading {f}")
            fetch(SE_LIST + f, p); stale = True
    if os.path.exists(cache) and not stale:
        return pd.read_pickle(cache)
    parts = []
    for y, f in sorted(want.items()):
        d = pd.read_csv(os.path.join(CACHE, "se", f), usecols=lambda c: c in SE_COLS, dtype=str, low_memory=False)
        narr = (d["EPISODE_NARRATIVE"].fillna("") + " " + d["EVENT_NARRATIVE"].fillna(""))
        keep = d["EVENT_TYPE"].isin(TC_TYPES) | narr.str.contains(KEYWORDS)
        parts.append(d[keep])
    d = pd.concat(parts, ignore_index=True)
    # UTC begin time
    tz = d["CZ_TIMEZONE"].fillna("").str.extract(r"(-?\d+)")[0].astype(float).fillna(-5)
    hhmm = d["BEGIN_TIME"].fillna("0").astype(int)
    loc = pd.to_datetime(d["BEGIN_YEARMONTH"] + d["BEGIN_DAY"].str.zfill(2), format="%Y%m%d") \
        + pd.to_timedelta(hhmm // 100, unit="h") + pd.to_timedelta(hhmm % 100, unit="m")
    d["T"] = (loc - pd.to_timedelta(tz, unit="h")).dt.tz_localize("UTC")
    d["NARR"] = d["EPISODE_NARRATIVE"].fillna("") + " \n " + d["EVENT_NARRATIVE"].fillna("")
    for c in ("INJURIES_DIRECT", "INJURIES_INDIRECT", "DEATHS_DIRECT", "DEATHS_INDIRECT"):
        d[c] = pd.to_numeric(d[c], errors="coerce").fillna(0)
    d["PD"] = d["DAMAGE_PROPERTY"].map(money); d["CD"] = d["DAMAGE_CROPS"].map(money)
    d["GEOIDS"] = map_counties(d, C)
    d = d.drop(columns=["EPISODE_NARRATIVE", "EVENT_NARRATIVE", "DAMAGE_PROPERTY", "DAMAGE_CROPS"])
    d.to_pickle(cache)
    return d


def map_counties(d, C):
    """Storm Events county ('C') or forecast-zone ('Z') -> list of GEOIDs."""
    zfile = fetch(ZONES_URL, os.path.join(CACHE, os.path.basename(ZONES_URL)))
    zmap = defaultdict(set)
    for line in open(zfile, encoding="latin-1"):
        f = line.rstrip("\n").split("|")
        if len(f) > 6 and f[6].strip():
            zmap[(f[0], int(f[1]))].add(f[6].strip().zfill(5))
    st_of = {}
    for g in C.ids:
        st_of[g[:2]] = C.st[g]
    out, miss = [], 0
    for sf, typ, cz, nm in zip(d["STATE_FIPS"], d["CZ_TYPE"], d["CZ_FIPS"], d["CZ_NAME"]):
        try:
            sf2 = str(int(float(sf))).zfill(2); czi = int(float(cz))
        except Exception:
            out.append([]); continue
        if typ == "C":
            g = sf2 + str(czi).zfill(3)
            out.append([g] if g in C.idx else []); continue
        if typ != "Z":
            out.append([]); continue
        st = st_of.get(sf2)
        gs = [g for g in zmap.get((st, czi), ()) if g in C.idx]
        if not gs and st and isinstance(nm, str):          # zone renumbered since: match by name
            base = ZONE_WORDS.sub(" ", nm.upper().replace("/", " ").replace("-", " "))
            for part in re.split(r"\bAND\b|,", base):
                g = C.by_name.get((st, norm_name(part)))
                if g:
                    gs.append(g)
        if not gs:
            miss += 1
        out.append(sorted(set(gs)))
    log(f"  Storm Events zone->county: {miss} zone rows unmapped of {len(out)}")
    return out


def name_regex(name):
    n = re.escape(name.title())
    ctx = (r"(?:hurricane|tropical storm|tropical depression|post-tropical(?: cyclone)?|potential tropical cyclone|"
           r"subtropical storm|tropical cyclone|remnants? of(?: former)?(?: hurricane| tropical storm| tropical depression)?|"
           r"remnant low|ex-|former)\s*")
    return re.compile(rf"(?:(?i:{ctx}){n}\b|\b{n}(?:'s|’s)?\s+(?i:remnants|moved|made landfall|came ashore|brought|produced|caused|tracked|passed|weakened))")


def km_to_track(lat, lon, tlat, tlon):
    """min great-circle distance (km) from each (lat,lon) to any track point."""
    la = np.radians(np.asarray(lat, float))[:, None]; lo = np.radians(np.asarray(lon, float))[:, None]
    ta = np.radians(np.asarray(tlat, float))[None, :]; to = np.radians(np.asarray(tlon, float))[None, :]
    a = np.sin((ta - la) / 2) ** 2 + np.cos(la) * np.cos(ta) * np.sin((to - lo) / 2) ** 2
    return (2 * 6371 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))).min(axis=1)


def match_storm_events(storms, d, C):
    """Assign Storm Events rows to storms. Returns {slug: DataFrame}."""
    import pandas as pd
    d = d.sort_values("T").reset_index(drop=True)
    T = d["T"].values
    best = {}                                     # row -> (score, -dist, slug)
    for s in storms:
        W = s["W"]
        t0 = pd.Timestamp(tparse(W["t0"])); t1 = pd.Timestamp(tparse(W["t1"]))
        lo_i = np.searchsorted(T, (t0 - pd.Timedelta(hours=48)).to_datetime64())
        hi_i = np.searchsorted(T, (t1 + pd.Timedelta(hours=120)).to_datetime64())
        if hi_i <= lo_i:
            continue
        sub = d.iloc[lo_i:hi_i]
        P = W["P"]
        tla = [p["lat"] for p in P]; tlo = [p["lon"] for p in P]
        lat = []; lon = []
        for gs, bla, blo in zip(sub["GEOIDS"], sub["BEGIN_LAT"], sub["BEGIN_LON"]):
            if gs:
                c = C.cent[C.idx[gs[0]]]; lat.append(c[1]); lon.append(c[0])
            else:
                try:
                    lat.append(float(bla)); lon.append(float(blo))
                except Exception:
                    lat.append(np.nan); lon.append(np.nan)
        dist = km_to_track(lat, lon, tla, tlo)
        rx = name_regex(s["name"]) if s["name"] not in ("UNNAMED", "") else None
        named = sub["NARR"].str.contains(rx) if rx is not None else pd.Series(False, index=sub.index)
        inA = sub["EVENT_TYPE"].isin(TC_TYPES) & (sub["T"] >= t0 - pd.Timedelta(hours=24)) & \
            (sub["T"] <= t1 + pd.Timedelta(hours=24)) & (np.nan_to_num(dist, nan=9e9) <= 400)
        inB = named & (np.nan_to_num(dist, nan=0) <= 1200)
        for ri, a, b, dd in zip(sub.index, inA, inB, dist):
            if not (a or b):
                continue
            sc = (2 if b else 1, -(0 if np.isnan(dd) else dd))
            if ri not in best or sc > best[ri][:2]:
                best[ri] = (sc[0], sc[1], s["slug"])
    out = defaultdict(list)
    for ri, (_, _, slug) in best.items():
        out[slug].append(ri)
    return {k: d.loc[sorted(v)] for k, v in out.items()}


def se_summarise(rows, C):
    """County aggregates + storm totals + tornado points from matched Storm Events rows."""
    cty = defaultdict(lambda: {"dd": 0.0, "di": 0.0, "id": 0.0, "ii": 0.0, "pd": 0.0, "cd": 0.0,
                               "n": 0, "tor": 0, "ef": -1, "types": defaultdict(int)})
    tot = {"dd": 0, "di": 0, "id": 0, "ii": 0, "pd": 0.0, "cd": 0.0, "n": 0, "tor": 0,
           "unmapped": {"dd": 0, "di": 0, "pd": 0.0, "n": 0}}
    types = defaultdict(lambda: {"n": 0, "dd": 0, "di": 0, "pd": 0.0})
    tors = []
    for _, r in rows.iterrows():
        gs = r["GEOIDS"]; k = len(gs)
        dd, di, ij, ii, pdm, cdm = (r["DEATHS_DIRECT"], r["DEATHS_INDIRECT"], r["INJURIES_DIRECT"],
                                    r["INJURIES_INDIRECT"], r["PD"], r["CD"])
        et = r["EVENT_TYPE"]
        tot["dd"] += dd; tot["di"] += di; tot["id"] += ij; tot["ii"] += ii; tot["pd"] += pdm; tot["cd"] += cdm
        tot["n"] += 1
        types[et]["n"] += 1; types[et]["dd"] += dd; types[et]["di"] += di; types[et]["pd"] += pdm
        ef = -1
        if et == "Tornado":
            tot["tor"] += 1
            m = re.search(r"(\d)", str(r["TOR_F_SCALE"]))
            ef = int(m.group(1)) if m else -1
            try:
                la, lo = float(r["BEGIN_LAT"]), float(r["BEGIN_LON"])
                if math.isfinite(la) and math.isfinite(lo):   # some reports have no begin point
                    tors.append([round(la, 3), round(lo, 3), ef])
            except Exception:
                pass
        if not k:
            u = tot["unmapped"]; u["dd"] += dd; u["di"] += di; u["pd"] += pdm; u["n"] += 1
            continue
        for g in gs:
            c = cty[g]
            c["dd"] += dd / k; c["di"] += di / k; c["id"] += ij / k; c["ii"] += ii / k
            c["pd"] += pdm / k; c["cd"] += cdm / k; c["n"] += 1; c["types"][et] += 1
            if et == "Tornado":
                c["tor"] += 1; c["ef"] = max(c["ef"], ef)
    cout = {}
    for g, c in cty.items():
        cout[g] = {"dd": round(c["dd"], 2), "di": round(c["di"], 2), "id": round(c["id"], 2), "ii": round(c["ii"], 2),
                   "pd": round(c["pd"]), "cd": round(c["cd"]), "n": c["n"], "tor": c["tor"], "ef": c["ef"],
                   "types": dict(sorted(c["types"].items(), key=lambda x: -x[1]))}
    tot["types"] = {k: {**v, "pd": round(v["pd"])} for k, v in sorted(types.items(), key=lambda x: -x[1]["n"])}
    for k in ("dd", "di", "id", "ii"):
        tot[k] = int(round(tot[k]))
    tot["pd"] = round(tot["pd"]); tot["cd"] = round(tot["cd"])
    tot["unmapped"] = {k: (round(v) if isinstance(v, float) else int(v)) for k, v in tot["unmapped"].items()}
    return cout, tot, tors


# ----------------------------------------------------------------------------------------------
# USGS STN high-water marks (flood height above ground, coastal & riverine)
# ----------------------------------------------------------------------------------------------
HWM_MAX_FT = 40      # deepest plausible flood above ground; larger values are data-entry errors
SURGE_MAX_FT = 32    # highest plausible storm-tide water level (NAVD88); Katrina's U.S. record is ~28 ft
SURGE_GROUND_MAX_FT = 20   # a still-water "coastal" mark on ground higher than this is rain/river flooding, not surge


def load_json_list(p, what):
    """A downloaded JSON list, or None (with a warning) if the service sent something else, e.g. an HTML page."""
    try:
        d = json.load(open(p)) if p else None
    except ValueError:
        d = None
    if not isinstance(d, list):
        log(f"  {what}: unexpected response, skipped" + (f" (see {p})" if p else ""))
        if p:
            os.replace(p, p + ".bad")              # don't keep a bad download in the cache
        return None
    return d


def stn_events(refresh=False):
    """USGS STN hurricane events by (year, NAME). Accepts the new API's field names and the old ones."""
    p = fetch(STN + "events/", os.path.join(CACHE, "stn", "events_v2.json"), refresh=refresh)
    ev = {}
    for e in load_json_list(p, "USGS STN events") or []:
        m = re.match(r"^(\d{4})\s+([A-Za-z]+)$", (e.get("name") or e.get("event_name") or "").strip())
        if m and e.get("event_type", e.get("event_type_id")) == 2:
            ev[(int(m.group(1)), m.group(2).upper())] = e.get("id", e.get("event_id"))
    return ev


_WAVE = None


def stn_wave_ids():
    """HWM ids USGS flagged wave-affected; the new STN API dropped the stillwater field, so these were saved
    from the old API (impacts/sources/stn_wave_affected.json)."""
    global _WAVE
    if _WAVE is None:
        p = os.path.join(HERE, "impacts", "sources", "stn_wave_affected.json")
        _WAVE = set(json.load(open(p))["wave_affected_hwm_ids"]) if os.path.exists(p) else set()
    return _WAVE


def stn_stage(s, C, ev, refresh=False):
    eid = ev.get((s["year"], s["name"]))
    if not eid:
        return None
    p = fetch(STN + f"hwms/filteredhwms/?event={eid}", os.path.join(CACHE, "stn", f"hwm_v2_{eid}.json"), refresh=refresh)
    H = load_json_list(p, f"USGS high-water marks for event {eid}")
    if H is None:
        return None
    pts, cty = [], {}
    for h in H:
        la, lo = h.get("latitude_dd") or h.get("latitude"), h.get("longitude_dd") or h.get("longitude")
        if not (isinstance(la, (int, float)) and isinstance(lo, (int, float)) and math.isfinite(la) and math.isfinite(lo)):
            continue                                   # a few STN marks have NaN coordinates
        hag, el = h.get("height_above_ground", h.get("height_above_gnd")), h.get("elev_ft")
        if hag is not None and not (-1 <= hag <= HWM_MAX_FT):
            hag = None                                 # obvious entry errors (e.g. 152 ft above ground)
        if el is not None and not (-20 <= el <= 2000):
            el = None
        env = "c" if (h.get("environment") or h.get("hwm_environment") or "").lower().startswith("coast") else "r"
        g = C.at(lo, la, tol=0.05)
        q = (h.get("hwm_quality_name") or h.get("hwmQualityName") or "").split(":")[0]
        still = h["stillwater"] if "stillwater" in h else (0 if h.get("id", h.get("hwm_id")) in stn_wave_ids() else None)
        wave = 1 if env == "c" and still == 0 else 0   # USGS flag: mark raised by waves, not still water
        pts.append([round(la, 4), round(lo, 4), None if hag is None else round(hag, 1),
                    None if el is None else round(el, 1), env, g, q,
                    (h.get("site_description") or h.get("siteDescription") or "")[:60], wave])
        if el is not None and "NAVD" not in (h.get("vertical_datum_name") or h.get("verticalDatumName") or ""):
            el = None                                  # only compare elevations on one datum
            pts[-1][3] = None
        if env == "c" and el is not None and (el > SURGE_MAX_FT or (not wave and hag is not None and el - hag > SURGE_GROUND_MAX_FT)):
            env = "r"; pts[-1][4] = "r"; pts[-1][8] = 0   # labelled coastal but not surge: far above any surge (Harvey's Houston
                                                          # reservoirs, 109 ft) or still water on high ground (Harvey's Austwell, 30 ft)
        if g and (hag is not None or el is not None):
            c = cty.setdefault(g, {"hc": None, "hr": None, "ec": None, "er": None, "n": 0, "ecw": None})
            for k, v in (("h" + env, hag), ("e" + env + ("w" if wave and env == "c" else ""), el)):
                if v is not None:
                    c[k] = v if c[k] is None else max(c[k], v)
            c["n"] += 1
    for c in cty.values():                             # surge level: still-water marks; wave-affected only if a county has nothing else
        w = c.pop("ecw")
        if c["ec"] is None and w is not None:
            c["ec"], c["ew"] = w, 1
    return {"event": eid, "pts": pts, "cty": cty}


# ----------------------------------------------------------------------------------------------
# storm-level tables: Muller et al. (2026) fatalities; Klotzbach et al. (2026) landfalls
# ----------------------------------------------------------------------------------------------
def load_muller():
    import openpyxl
    p = fetch(MULLER_URL, os.path.join(CACHE, "muller_fat.xlsx"))
    rows = list(openpyxl.load_workbook(p, read_only=True, data_only=True).worksheets[0].iter_rows(values_only=True))
    H = rows[0]; out = {}
    causes = ["surge", "surf", "rough_seas", "rip_current", "freshwater_floods", "wind", "tree_fall",
              "tornado", "lightning", "unknown"]
    for r in rows[1:]:
        if not r or not r[1]:
            continue
        rec = dict(zip(H, r))
        tot = rec.get("Direct Deaths CONUS")
        try:
            tot = int(tot)
        except Exception:
            continue
        by = {}
        for c in causes:
            n = rec.get(c)
            try:
                n = int(n)
            except Exception:
                continue
            if n <= 0:
                continue
            by[c] = {"n": n, "where": parse_where(rec.get(c + "_location"), n)}
        out[str(rec["HURDAT Code"]).strip().upper()] = {"total": tot, "by": by,
                                                         "src": (rec.get("Source Link") or "").strip()}
    return out


def parse_where(s, n):
    """'78 NC, 15 TN, 2 SC' -> {'NC':78,...}; 'FL' -> {'FL': n}."""
    if not s:
        return {}
    s = str(s); out = {}
    for part in re.split(r"[,;]", s):
        m = re.match(r"^\s*(\d+)\s+([A-Z]{2})\b", part.strip())
        if m:
            out[m.group(2)] = out.get(m.group(2), 0) + int(m.group(1))
    if not out:
        sts = re.findall(r"\b([A-Z]{2})\b", s)
        if len(sts) == 1:
            out[sts[0]] = n
    return out


MOONEY_DIR = os.path.join(HERE, "impacts", "sources", "mooney2026")   # Zenodo 19175457, CC BY 4.0 (see SOURCE.md)
MOONEY_KIND = {"LF": "landfall", "DIL": "inland", "ID": "indirect"}


def load_mooney():
    """Mooney et al. (2026) normalized damage, 2023 USD, per storm (MMH23 housing-unit method, plus MMP23 population
    method) and per landfall part (LF direct landfall, DIL direct inland landfall, ID indirect landfall; with state)."""
    import csv
    agg_p = os.path.join(MOONEY_DIR, "8_aggregated_losses_2023usd.csv")
    if not os.path.exists(agg_p):
        log("  (Mooney et al. normalized damage not found at impacts/sources/mooney2026/ — skipping)")
        return {}
    num = lambda v: float(str(v).replace(",", "")) if str(v).strip() not in ("", "NA") else None
    st = {}
    for r in csv.reader(open(os.path.join(MOONEY_DIR, "1_base_economic_damages.csv"), encoding="utf-8-sig")):
        if r and r[0].startswith(("AL", "EP")):
            st[(r[0].strip(), r[3].strip())] = r[4].strip()
    out = {}
    for r in csv.DictReader(open(agg_p, encoding="utf-8-sig")):
        nm = re.sub(r"^TS\s+", "", r["storm_name"].strip().upper())
        out[r["hurdatId"].strip().upper()] = {"total": num(r["mmh23"]), "total_pop": num(r["mmp23"]), "usd": 2023,
                                              "src": "mooney", "name": nm, "year": int(r["storm_year"]), "parts": []}
    for r in csv.DictReader(open(os.path.join(MOONEY_DIR, "7_disaggregated_losses_2023usd.csv"), encoding="utf-8-sig")):
        a = r["hurdatId"].strip().upper(); lid = r["full_lf_id"].strip()
        if a in out:
            k = re.match(r"[A-Z]+", lid).group(0)
            out[a]["parts"].append({"id": lid, "kind": MOONEY_KIND.get(k, k), "st": st.get((a, lid)),
                                    "v": num(r["mmh23"]), "vp": num(r["mmp23"])})
    for v in out.values():
        v["parts"].sort(key=lambda x: -(x["v"] or 0))
    return out


def damage_norm_for(MOO, atcf, name, year, klo):
    """Normalized damage for a storm: Mooney et al. (2026) by ATCF id, checked against the storm name (their file
    lists Idalia 2023 under Harold's id AL092023), else by name + year; storms after 2023 fall back to the
    Klotzbach et al. (2026) table, which extends the same housing-unit method (MMH) to 2024 in 2024 dollars."""
    m = MOO.get(atcf)
    if m and not m["name"].startswith("STORM") and name and m["name"] != name.upper():
        m = None
    if not m:
        m = next((v for v in MOO.values() if v["name"] == (name or "").upper() and v["year"] == year), None)
    if m:
        return {k: v for k, v in m.items() if k not in ("name", "year")}
    parts = [{"id": f"K{i + 1}", "kind": "landfall", "st": x["st"], "v": x["dmg"]} for i, x in enumerate(klo) if x.get("dmg")]
    if parts:
        return {"total": sum(x["v"] for x in parts), "usd": 2024, "src": "klotzbach",
                "parts": sorted(parts, key=lambda x: -x["v"])}
    return None


def load_klotzbach():
    import openpyxl
    p = os.path.join(HERE, "impacts", "sources", KLOTZBACH_XLSX)
    if not os.path.exists(p):
        log("  (Klotzbach et al. landfall table not found at impacts/sources/ — skipping)")
        return {}
    rows = list(openpyxl.load_workbook(p, read_only=True, data_only=True)["Raw Data"].iter_rows(values_only=True))
    H = rows[0]; out = defaultdict(list)
    for r in rows[1:]:
        if not r or not r[0]:
            continue
        x = dict(zip(H, r))
        f = lambda k: (None if x.get(k) in (None, "", "NA") else x.get(k))
        out[str(x["ATCF"]).upper()].append({
            "date": f"{x['Landfall_Year']}-{int(x['Landfall_Month']):02d}-{int(x['Landfall_Day']):02d}",
            "st": x["Landfall_State"], "lat": f("Landfall_Lat"), "lon": f("Landfall_Lon"),
            "vmax": f("Landfall Wind_Kt"), "pmin": f("Landfall_MSLP_hPa"),
            "dmg": f("Muller Current Damage ($2024, MMH)"),
            "surge_obs": f("Observed Surge (m)"), "surge_obs_ll": [f("Obs_Surge_Lat"), f("Obs_Surge_Lon")],
            "surge_mod": f("Modeled Max Surge (m)"), "surge_mod_ll": [f("Mod_Surge_Lat"), f("Mod_Surge_Lon")],
            "deaths": f("Direct Fatalities"), "deaths_surge": f("Surge Fatalities")})
    return out


# ----------------------------------------------------------------------------------------------
# PRISM daily precipitation (CONUS, 4 km): storm-period totals per county
# ----------------------------------------------------------------------------------------------
def rain_days(W):
    """Dates covering the storm's U.S. period. PRISM's day is the 24 h ending 12 UTC on the date,
    so take the first date after the storm reaches the U.S. through 2 days after it leaves."""
    d0 = tparse(W["t0"]).date(); d1 = (tparse(W["t1"]) + dt.timedelta(hours=12)).date() + dt.timedelta(days=2)
    out = []
    while d0 <= d1:
        out.append(d0.strftime("%Y%m%d")); d0 += dt.timedelta(days=1)
    return out


def prism_get(ymd):
    dest = os.path.join(CACHE, "prism", f"{ymd}.zip")
    # recent days are provisional and get revised: re-download them, but at most once a day
    # (PRISM asks that each file not be downloaded more than twice in 24 h)
    age = time.time() - os.path.getmtime(dest) if os.path.exists(dest) else 0
    fresh = dt.datetime.strptime(ymd, "%Y%m%d").date() >= dt.date.today() - dt.timedelta(days=14)
    p = fetch(PRISM.format(ymd=ymd), dest, timeout=120, refresh=fresh and age > 20 * 3600)
    if p and not zipfile.is_zipfile(p):          # not published yet (PRISM returns an HTML/text error)
        os.remove(p); return None
    return p


def prism_read(path):
    import tifffile
    z = zipfile.ZipFile(path)
    tn = next(n for n in z.namelist() if n.endswith(".tif"))
    with tifffile.TiffFile(io.BytesIO(z.read(tn))) as t:
        p = t.pages[0]; a = p.asarray().astype(np.float32)
        sx, sy = p.tags[33550].value[:2]; tp = p.tags[33922].value
    a[a < -9000] = np.nan
    return a, (tp[3], tp[4], sx, sy)            # x0 (west edge), y0 (north edge), dx, dy


class RainGrid:
    """Maps PRISM cells to counties once (cell centre in county)."""
    def __init__(self, C, shape, gt):
        cache = os.path.join(CACHE, "prism_county_index.npy")
        H, Wd = shape; x0, y0, dx, dy = gt
        if os.path.exists(cache):
            self.cid = np.load(cache)
        else:
            xs = x0 + (np.arange(Wd) + 0.5) * dx; ys = y0 - (np.arange(H) + 0.5) * dy
            X, Y = np.meshgrid(xs, ys)
            pts = shapely.points(X.ravel(), Y.ravel())
            pi, gi = C.tree.query(pts, predicate="intersects")
            cid = np.full(H * Wd, -1, np.int32); cid[pi] = gi
            self.cid = cid.reshape(H, Wd); np.save(cache, self.cid)
        self.gt = gt


RAIN_KM = 500        # count a day's rain only within this distance of the storm centre that day


def rain_stage(W, C, grid_holder):
    """Storm-total rain: sum PRISM days, each masked to cells within RAIN_KM of where the storm
    centre was from 6 h before that PRISM day (24 h ending 12 UTC) to 30 h after it — the rain shield
    (and any predecessor rain event) runs well ahead of the centre."""
    days = rain_days(W)
    tot = None; any_day = False
    P = [p for p in W["P"] if p["lat"] is not None]
    pt = np.array([tparse(p["t"]).timestamp() for p in P])
    for ymd in days:
        p = prism_get(ymd)
        if not p:
            return None
        a, gt = prism_read(p)
        if grid_holder.get("g") is None:
            grid_holder["g"] = RainGrid(C, a.shape, gt)
            H, Wd = a.shape; x0, y0, dx, dy = gt
            grid_holder["lat"] = np.repeat(y0 - (np.arange(H) + 0.5) * dy, Wd)
            grid_holder["lon"] = np.tile(x0 + (np.arange(Wd) + 0.5) * dx, H)
        end = dt.datetime.strptime(ymd, "%Y%m%d").replace(hour=12, tzinfo=dt.timezone.utc).timestamp()
        sel = (pt >= end - 30 * 3600) & (pt <= end + 30 * 3600)   # +30 h: rain runs ahead of the centre
        if tot is None:
            tot = np.zeros_like(a)
        if not sel.any():
            continue
        tla = np.array([P[i]["lat"] for i in np.nonzero(sel)[0]]); tlo = np.array([P[i]["lon"] for i in np.nonzero(sel)[0]])
        la = grid_holder["lat"]; lo = grid_holder["lon"]
        box = (la > tla.min() - 5) & (la < tla.max() + 5) & (lo > tlo.min() - 6) & (lo < tlo.max() + 6)
        idx = np.nonzero(box & ~np.isnan(a.ravel()))[0]
        if not len(idx):
            continue
        dkm = km_to_track(la[idx], lo[idx], tla, tlo)
        keep = idx[dkm <= RAIN_KM]
        flat = tot.ravel(); flat[keep] += a.ravel()[keep]; any_day = True
    if not any_day:
        return None
    G = grid_holder["g"]
    mm = np.nan_to_num(tot, nan=-1)
    cid = G.cid.ravel(); v = mm.ravel()
    ok = (cid >= 0) & (v >= 0)
    cid = cid[ok]; v = v[ok]
    n = np.bincount(cid, minlength=len(C.ids)); s = np.bincount(cid, weights=v, minlength=len(C.ids))
    mx = np.full(len(C.ids), -1.0); np.maximum.at(mx, cid, v)
    out = {}
    for i in np.nonzero(n)[0]:
        mean_in = s[i] / n[i] / 25.4; max_in = mx[i] / 25.4
        if max_in >= 0.5:
            out[C.ids[i]] = [round(mean_in, 2), round(max_in, 2)]
    if not out:
        return None
    # storm-wide peak cell
    k = int(np.nanargmax(tot)); r, c = divmod(k, tot.shape[1]); x0, y0, dx, dy = G.gt
    peak = {"in": round(float(tot[r, c]) / 25.4, 1), "lat": round(y0 - (r + 0.5) * dy, 3),
            "lon": round(x0 + (c + 0.5) * dx, 3)}
    # coarse grid for a map overlay: 0.25 deg max-pool, inches, only cells >= 1"
    f = 6
    Hc, Wc = tot.shape[0] // f, tot.shape[1] // f
    blk = np.nan_to_num(tot[:Hc * f, :Wc * f], nan=0).reshape(Hc, f, Wc, f).mean(axis=(1, 3)) / 25.4
    cells = [[round(y0 - (i + 0.5) * f * dy, 3), round(x0 + (j + 0.5) * f * dx, 3), round(float(blk[i, j]), 1)]
             for i, j in zip(*np.nonzero(blk >= 1.0))]
    return {"days": [days[0], days[-1]], "cty": out, "peak": peak,
            "grid": {"res": round(f * dx, 4), "cells": cells}}


# ----------------------------------------------------------------------------------------------
# Power outages: DOE/ORNL EAGLE-I county customers-out every 15 min, 2014-11 → (CC BY 4.0, Figshare)
# ----------------------------------------------------------------------------------------------
EAGLEI_ARTICLE = "https://api.figshare.com/v2/articles/24237376"
OUT_BASE_DAYS = 4          # baseline = median customers out over [t0-4 d, t0-1 d] (routine outages)
OUT_AFTER_DAYS = 12        # follow restoration this long after the storm leaves the U.S.


def eaglei_index():
    meta = json.loads(urllib.request.urlopen(urllib.request.Request(EAGLEI_ARTICLE, headers=UA), timeout=60).read())
    files = {f["name"]: f["download_url"] for f in meta["files"]}
    years = {int(m.group(1)): u for n, u in files.items() for m in [re.match(r"eaglei_outages_(\d{4})\.csv$", n)] if m}
    return years, files.get("MCC.csv")


def eaglei_mcc(url):
    p = fetch(url, os.path.join(CACHE, "eaglei", "MCC.csv"))
    out = {}
    for i, line in enumerate(open(p, encoding="utf-8-sig")):
        if i == 0:
            continue
        f = line.strip().split(",")
        if len(f) >= 2 and f[0] and f[1]:
            out[f[0].zfill(5)] = int(float(f[1]))
    return out


def storm_out_window(W):
    t0 = tparse(W["t0"]); t1 = tparse(W["t1"])
    return t0 - dt.timedelta(days=OUT_BASE_DAYS), t1 + dt.timedelta(days=OUT_AFTER_DAYS)


def eaglei_extract(year, url, windows):
    """Rows of one EAGLE-I year inside any storm window -> DataFrame(fips, out, t). Cached per year+windows."""
    import pandas as pd, hashlib
    key = hashlib.md5(repr(sorted(windows)).encode()).hexdigest()[:10]
    cp = os.path.join(CACHE, "eaglei", f"extract_{year}_{key}.pkl")
    if os.path.exists(cp):
        return pd.read_pickle(cp)
    raw = os.path.join(CACHE, "eaglei", f"eaglei_outages_{year}.csv")
    if not fetch(url, raw, timeout=3600):
        return None
    ws = [(a.strftime("%Y-%m-%d %H:%M:%S"), b.strftime("%Y-%m-%d %H:%M:%S")) for a, b in windows]
    hdr = open(raw).readline().strip().split(",")
    oc = "customers_out" if "customers_out" in hdr else "sum"          # the 2023 file calls it "sum"
    parts = []
    for ch in pd.read_csv(raw, usecols=["fips_code", oc, "run_start_time"], chunksize=4_000_000,
                          dtype={"fips_code": "int32", oc: "float32", "run_start_time": str}):
        ch = ch.rename(columns={oc: "customers_out"})
        t = ch["run_start_time"]
        m = np.zeros(len(ch), bool)
        for a, b in ws:
            m |= ((t >= a) & (t <= b)).to_numpy()
        if m.any():
            c = ch[m]
            parts.append(pd.DataFrame({"fips": c["fips_code"].to_numpy(), "out": c["customers_out"].fillna(0).to_numpy(),
                                       "t": pd.to_datetime(c["run_start_time"], format="%Y-%m-%d %H:%M:%S")}))
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame({"fips": [], "out": [], "t": []})
    df.to_pickle(cp)
    # keep only the small per-storm extract: drop older extracts of this year and (unless
    # KEEP_EAGLEI_RAW is set) the 0.6–1.4 GB raw year file — it is re-downloaded only if the
    # year's storm list changes
    import glob
    for old in glob.glob(os.path.join(CACHE, "eaglei", f"extract_{year}_*.pkl")):
        if old != cp:
            os.remove(old)
    if not os.environ.get("KEEP_EAGLEI_RAW"):
        os.remove(raw)
    return df


def outage_stage(W, X, mcc, keep):
    """County peak outage, % of customers, customer-hours, restoration time; storm-wide hourly series."""
    import pandas as pd
    if X is None or not len(X):
        return None
    t0 = pd.Timestamp(tparse(W["t0"])).tz_localize(None); t1 = pd.Timestamp(tparse(W["t1"])).tz_localize(None)
    b0, b1 = t0 - pd.Timedelta(days=OUT_BASE_DAYS), t0 - pd.Timedelta(days=1)
    s0, s1 = t0 - pd.Timedelta(hours=12), t1 + pd.Timedelta(days=OUT_AFTER_DAYS)
    sub = X[(X["t"] >= b0) & (X["t"] <= s1)]
    if not len(sub):
        return None
    sub = sub.assign(g=sub["fips"].astype(int).astype(str).str.zfill(5))
    sub = sub[sub["g"].isin(keep)]
    if not len(sub):
        return None
    base = sub[(sub["t"] >= b0) & (sub["t"] <= b1)].groupby("g")["out"].median()
    st = sub[(sub["t"] >= s0) & (sub["t"] <= s1)]
    grid = pd.date_range(s0.ceil("15min"), s1.floor("15min"), freq="15min")
    piv = st.pivot_table(index="t", columns="g", values="out", aggfunc="max").reindex(grid)
    # EAGLE-I skips reports now and then: carry the last value across gaps up to 2 h (a missing
    # report is not a restoration); longer absences mean no outages reported -> 0
    piv = piv.ffill(limit=8).fillna(0)
    # single-report spikes (counts briefly doubling) -> 75-min running median
    piv = piv.rolling(5, center=True, min_periods=1).median()
    piv = (piv - base.reindex(piv.columns).fillna(0)).clip(lower=0)
    on0, on1 = t0 - pd.Timedelta(hours=12), t1 + pd.Timedelta(hours=48)
    cty = {}
    for g in piv.columns:
        v = piv[g].to_numpy(); k = int(v.argmax()); pk = float(v[k])
        n = mcc.get(g)
        if n:
            pk = min(pk, float(n)); v = np.minimum(v, n)
        if pk < 100 or (n and pk < 0.01 * n):
            continue
        if not (on0 <= grid[k] <= on1):          # peak while this storm was over the U.S. (+2 d)
            continue
        after = np.nonzero(v[k:] < 0.1 * pk)[0]
        rest_h = round(after[0] * 0.25, 1) if len(after) else None
        cty[g] = {"pk": int(pk), "pct": None if not n else round(min(1.0, pk / n), 4),
                  "ch": int(v.sum() * 0.25), "t": grid[k].strftime("%Y%m%d%H%M"), "rest": rest_h,
                  "cens": None if len(after) else round((len(v) - k) * 0.25, 1)}
    if not cty:
        return None
    tot = piv[list(cty)].clip(upper=pd.Series({g: mcc.get(g, np.inf) for g in cty}), axis=1).sum(axis=1).resample("1h").max()
    pk_i = int(tot.to_numpy().argmax())
    vals = tot.to_numpy()
    nz = np.nonzero(vals >= 0.01 * vals.max())[0]
    i0, i1 = (nz[0], nz[-1] + 1) if len(nz) else (0, len(vals))
    i0 = max(0, i0 - 6)
    return {"cty": cty, "series": {"t0": tot.index[i0].strftime("%Y%m%d%H%M"), "step_h": 1,
                                    "v": [int(round(x, -1)) for x in vals[i0:i1]]},
            "peak": {"n": int(vals[pk_i]), "t": tot.index[pk_i].strftime("%Y%m%d%H%M")},
            "cust_hours": int(sum(c["ch"] for c in cty.values())),
            "n10": sum(1 for c in cty.values() if c["pct"] and c["pct"] >= 0.10),
            "years": [int(W["t0"][:4])]}


# ----------------------------------------------------------------------------------------------
# assemble
# ----------------------------------------------------------------------------------------------
def r1(x, n=2):
    return None if x is None else round(float(x), n)


def clean_nan(x):
    """NaN/inf -> None, recursively: browsers' JSON.parse rejects NaN, so one bad value breaks a whole storm."""
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, dict):
        return {k: clean_nan(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean_nan(v) for v in x]
    return x


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--only", nargs="*", help="slugs to (re)build, e.g. helene-2024")
    ap.add_argument("--skip-rain", action="store_true")
    ap.add_argument("--skip-windmodel", action="store_true", help="skip the modeled wind field (tcwindprofile)")
    ap.add_argument("--skip-outages", action="store_true", help="skip EAGLE-I power outages (~13 GB download)")
    ap.add_argument("--recent", type=int, nargs="?", const=30, metavar="DAYS",
                    help="quick update of storms whose track reaches into the last DAYS days (default 30): "
                         "wind, landfall, rain and high-water marks; Storm Events, deaths, damage and outages are kept "
                         "from the last full build. Writes only files whose content changed.")
    a = ap.parse_args()
    if a.recent:
        a.skip_outages = True
    os.makedirs(os.path.join(OUT, "storms"), exist_ok=True)
    log("counties…"); C = Counties()
    log("storms & wind swaths…")
    storms = []
    ip = os.path.join(OUT, "index.json")
    prev = json.load(open(ip))["storms"] if os.path.exists(ip) else []
    cands = load_storms()
    if a.recent:
        cands = [s for s in cands if s["pts"] and is_recent(s["pts"][-1]["t"], a.recent)]
        log(f"  {len(cands)} Atlantic/East-Pacific storms with track in the last {a.recent} days")
    for s in cands:
        W = wind_stage(s, C)
        if W:
            s["W"] = W; s["slug"] = slugify(s["name"], s["year"], s["sid"]); storms.append(s)
    seen = defaultdict(int)                       # unique slugs (e.g. two UNNAMED in a year)
    by_sid = {x.get("sid"): x["slug"] for x in prev} if a.recent else {}
    for s in storms:
        if s["sid"] in by_sid:                    # --recent: keep the slug already published
            s["slug"] = by_sid[s["sid"]]; continue
        seen[s["slug"]] += 1
        if seen[s["slug"]] > 1:
            s["slug"] += f"-{seen[s['slug']]}"
    log(f"  {len(storms)} storms touched U.S. counties with 34-kt winds since {YEAR0}")
    todo = [s for s in storms if not a.only or s["slug"] in a.only]

    if not todo:
        log("nothing to update"); return
    if a.recent:                                  # these lag weeks to months; keep what the last full build had
        SEM, MUL, KLO, MOO = {}, {}, {}, {}
        log("USGS high-water marks…"); ev = stn_events(refresh=True)
    else:
        log("Storm Events…"); SE = load_storm_events(C); SEM = match_storm_events(storms, SE, C)
        log("USGS high-water marks, fatality and landfall tables…")
        ev = stn_events(); MUL = load_muller(); KLO = load_klotzbach(); MOO = load_mooney()

    if not a.skip_rain:                           # fetch PRISM days in parallel first
        from concurrent.futures import ThreadPoolExecutor
        days = sorted({d for s in todo for d in rain_days(s["W"])})
        need = days                               # prism_get skips cached days (and refreshes provisional ones)
        log(f"PRISM: {len(days)} days needed…")
        with ThreadPoolExecutor(4) as ex:
            for i, _ in enumerate(ex.map(prism_get, need)):
                if i % 50 == 49:
                    log(f"  {i+1}/{len(need)}")
    # power outages: extract each EAGLE-I year once for all of that year's storm windows
    OUTX, MCC = {}, {}
    if not a.skip_outages:
        try:
            ey, mcc_url = eaglei_index(); MCC = eaglei_mcc(mcc_url)
            byyear = defaultdict(list)
            for s in todo:
                w0, w1 = storm_out_window(s["W"])
                if w0.year in ey:
                    byyear[w0.year].append((w0, w1))
            for y in sorted(byyear):
                log(f"EAGLE-I {y}: extracting {len(byyear[y])} storm windows…")
                try:
                    OUTX[y] = eaglei_extract(y, ey[y], byyear[y])
                except Exception as e:
                    log(f"  EAGLE-I {y} skipped: {e}")
        except Exception as e:
            log(f"  power outages skipped: {e}")
    WMG = None                                    # modeled wind exposure needs the tcwindprofile package
    if not a.skip_windmodel:
        import windmodel
        if windmodel.HAVE_TCWINDPROFILE:
            log("wind model grid…"); WMG = WindGrid(C)
        else:
            log(f"  wind model unavailable ({windmodel.IMPORT_ERROR}; pip install --upgrade tcwindprofile): "
                "modeled wind skipped, each storm keeps its last modeled values")
    gh = {}
    index = []
    old = {x["slug"]: x for x in prev} if (a.only or a.recent) else {}
    changed = 0
    for s in storms:
        if s not in todo:
            if s["slug"] in old:
                index.append(old[s["slug"]])
            continue
        W = s["W"]; P = W["P"]
        log(f"  {s['slug']}")
        cty = {g: dict(v) for g, v in W["counties"].items()}
        se_c, se_t, tors = ({}, None, [])
        if s["slug"] in SEM:
            se_c, se_t, tors = se_summarise(SEM[s["slug"]], C)
        for g, v in se_c.items():
            cty.setdefault(g, {})["se"] = v
        stn = stn_stage(s, C, ev, refresh=bool(a.recent))
        if stn:
            for g, v in stn["cty"].items():
                cty.setdefault(g, {})["h"] = {k: r1(x, 1) for k, x in v.items()}
        wm = None
        if WMG is not None:
            try:
                wm = windmodel_stage(W, C, WMG)
            except Exception as e:
                log(f"    wind model failed: {e}")
        if wm:
            for g, v in wm.items():
                cty.setdefault(g, {})["m"] = v
        rain = None
        if not a.skip_rain and any(C.st[g] not in ("PR", "HI", "AK", "VI") for g in W["counties"]):
            try:
                rain = rain_stage(W, C, gh)
            except Exception as e:
                log(f"    rain failed: {e}")
        if rain:
            for g, v in rain["cty"].items():
                cty.setdefault(g, {})["r"] = v
            rain_out = {k: rain[k] for k in ("days", "peak", "grid")}
        else:
            rain_out = None
        outage = None
        w0, _ = storm_out_window(W)
        if w0.year in OUTX:
            try:
                keep = {g for g, v in cty.items() if v.get("w") or v.get("se") or v.get("h") or (v.get("r") and v["r"][1] >= 1.0)}
                outage = outage_stage(W, OUTX[w0.year], MCC, keep)
            except Exception as e:
                log(f"    outages failed: {e}")
        if outage:
            for g, v in outage.pop("cty").items():
                cty.setdefault(g, {})["o"] = v
        atcf = (s.get("atcf") or "").upper()
        mul = MUL.get(atcf); klo = KLO.get(atcf, [])
        smax = max([p["sshs"] for p in P if p["sshs"] is not None] or [-1])
        vmax = max([p["vmax"] for p in P if p["vmax"] is not None] or [0])
        pmin = min([p["pmin"] for p in P if p["pmin"] is not None] or [None]) if any(p["pmin"] for p in P) else None
        lf = W["landfalls"]
        n64 = [g for g, v in W["counties"].items() if v["w"][2] > 0]
        rec = {
            "v": 1, "slug": s["slug"], "sid": s["sid"], "atcf": atcf, "name": s["name"], "year": s["year"],
            "basin": s["basin"], "t": [P[0]["t"], P[-1]["t"]], "us": [W["t0"], W["t1"]],
            "peak": {"vmax": vmax, "pmin": pmin, "sshs": smax},
            "track": [[p["t"], p["lat"], p["lon"], p["vmax"], p["pmin"], p["sshs"], p["nat"]] for p in P],
            "swaths": {k: geo_out(W["u"][k]) for k in ("r34", "r50", "r64")},
            "landfalls": lf, "counties": cty,
            "hwm": stn["pts"] if stn else [], "stn_event": stn["event"] if stn else None,
            "tor": tors, "rain": rain_out, "se": se_t, "fatalities": mul, "landfall_table": klo,
            "outage": outage, "damage_norm": damage_norm_for(MOO, atcf, s["name"], s["year"], klo),
            "windmodel": wm_meta() if wm else None,
        }
        rec["prelim"] = 1 if is_recent(P[-1]["t"], PRELIM_DAYS) else 0
        sp = os.path.join(OUT, "storms", s["slug"] + ".json")
        if a.recent and os.path.exists(sp):
            carry_over(rec, json.load(open(sp)))
        elif WMG is None and os.path.exists(sp):      # full build without the wind model: don't wipe it
            keep_model(rec, json.load(open(sp)))
        out = json.dumps(clean_nan(rec), separators=(",", ":"), allow_nan=False)
        if not (os.path.exists(sp) and open(sp).read() == out):
            with open(sp, "w") as f:
                f.write(out)
            changed += 1
        # headline numbers, from the record (so carried-over pieces count too)
        se_t, mul, klo, outage, rain = rec["se"], rec["fatalities"], rec["landfall_table"] or [], rec["outage"], rec["rain"]
        pts = rec["hwm"]
        dmg = (rec["damage_norm"] or {}).get("total")     # Mooney et al. (2026), 2023 USD
        surge = max([x["surge_obs"] for x in klo if x.get("surge_obs")] or [None]) if klo else None
        hwmx = max([p[2] for p in pts if p[2] is not None] or [None]) if pts else None
        hwme = max([p[3] for p in pts if p[3] is not None and p[4] == "c"] or [None]) if pts else None
        index[:] = [x for x in index if x["slug"] != s["slug"]]
        index.append({
            "slug": s["slug"], "sid": s["sid"], "name": s["name"], "year": s["year"], "basin": s["basin"], "atcf": atcf,
            "t": rec["t"], "sshs": smax, "vmax": vmax,
            "lf": [{"st": x["st"], "sshs": x["sshs"], "vmax": x["vmax"], "t": x["t"], "cname": x["cname"]} for x in lf],
            "states": sorted({C.st[g] for g in W["counties"]}),
            "n34": len(W["counties"]), "n64": len(n64), "pop64": sum(C.pop.get(g) or 0 for g in n64),
            "deaths": mul["total"] if mul else (se_t["dd"] if se_t else None),
            "deaths_src": "muller" if mul else ("se" if se_t else None),
            "dmg_norm": dmg, "dmg_se": (se_t["pd"] + se_t["cd"]) if se_t else None,
            "rain": rain["peak"]["in"] if rain else None, "surge_m": surge, "hwm_ft": hwmx, "hwm_elev": hwme,
            "tor": se_t["tor"] if se_t else 0,
            "out_peak": outage["peak"]["n"] if outage else None, "prelim": rec["prelim"],
        })
    if a.recent:                                  # untouched storms keep their published entries
        mine = {x["slug"] for x in index}
        index += [x for x in prev if x["slug"] not in mine]
    index.sort(key=lambda x: (x["t"][0]), reverse=True)
    body = {"year0": YEAR0, "storms": index}
    if a.recent and os.path.exists(ip):
        o = json.load(open(ip)); o.pop("built", None)
        if json.dumps(clean_nan(o), sort_keys=True) == json.dumps(clean_nan(body), sort_keys=True) and not changed:
            log("no changes"); return
    with open(ip, "w") as f:
        json.dump(clean_nan({"built": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), **body}),
                  f, separators=(",", ":"), allow_nan=False)
    log(f"wrote {len(index)} storms ({changed} storm files changed) -> {os.path.relpath(OUT, HERE)}")


PRELIM_DAYS = 180    # storms this recent are flagged preliminary: reports, marks, deaths, outages still coming in


def keep_model(rec, old):
    """Full build with the wind-model stage skipped (tcwindprofile missing or too old, or --skip-windmodel):
    keep each storm's previous modeled wind instead of dropping it."""
    if old.get("windmodel"):
        rec["windmodel"] = old["windmodel"]
        for g, v in old.get("counties", {}).items():
            if "m" in v:
                rec["counties"].setdefault(g, {})["m"] = v["m"]


def carry_over(rec, old):
    """--recent: keep the slow-arriving pieces from the last full build."""
    for k in ("se", "tor", "fatalities", "landfall_table", "outage", "damage_norm"):
        if not rec.get(k) and old.get(k):
            rec[k] = old[k]
    if not rec.get("hwm") and old.get("hwm"):
        rec["hwm"], rec["stn_event"] = old["hwm"], old.get("stn_event")
    if not rec.get("rain") and old.get("rain"):   # e.g. a PRISM day not published yet: keep the last complete total
        rec["rain"] = old["rain"]
    if not rec.get("windmodel") and old.get("windmodel"):   # tcwindprofile missing on this run
        rec["windmodel"] = old["windmodel"]
    keep = [k for k, has in (("se", True), ("o", True), ("m", rec["windmodel"] is old.get("windmodel")),
                              ("h", rec["hwm"] is old.get("hwm")),
                              ("r", rec["rain"] is old.get("rain"))) if has]
    for g, v in old.get("counties", {}).items():
        for k in keep:
            if k in v and k not in rec["counties"].get(g, {}):
                rec["counties"].setdefault(g, {})[k] = v[k]


if __name__ == "__main__":
    main()
