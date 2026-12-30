#!/usr/bin/env python3
"""validate_windmodel.py — how well does each asymmetry option in windmodel.py reproduce the best-track
wind radii it was NOT fit to?

Both modes use only Vmax, the 34-kt quadrant radii, latitude and storm motion. The 50- and 64-kt
quadrant radii are therefore independent tests. Sample: NHC post-season best track (2004 on;
Atlantic + E/C Pacific) from data/basin_NA.json / basin_EP.json, synoptic times, tropical (IBTrACS
nature TS), centre >= 100 km from land. Model radii are defined like the best track: the maximum
extent of the wind speed within each quadrant.

  python3 validate_windmodel.py [N_POINTS]        # default 3000 random points (fixed seed)

Also checks that windmodel.vrot reproduces tcwindprofile.windprofile.generate_wind_profile.
"""
import json, math, os, random, sys
import numpy as np
import windmodel as W

HERE = os.path.dirname(os.path.abspath(__file__))


def check_profile():
    from tcwindprofile.windprofile import generate_wind_profile
    worst = 0.0
    for vmax, r34, lat, vt in [(140, 120, 25, 10), (65, 60, 30, 15), (45, 40, 28, 5), (110, 190, 35, 25)]:
        V = vmax * W.KT; Vm = V - 0.55 * vt * W.KT; R34m = 0.85 * r34 * W.KM_NM
        Rm = W._ck22(VmaxNHC_ms=V, R34ktmean_km=R34m, lat=lat)       # package default (v2.2.0: Eq. 8 blended in)
        rr, vv, _ = generate_wind_profile(Vm, Rm, R34m, lat)
        v2, _ = W.vrot(rr * 1000, Vm, Rm * 1000, W.V34, R34m * 1000, 2 * W.OMEGA * math.sin(math.radians(lat)))
        worst = max(worst, float(np.nanmax(np.abs(v2[1:] - vv[1:]))))
    print(f"windmodel.vrot vs tcwindprofile.generate_wind_profile: max |dV| = {worst:.1e} m/s")


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 3000
    check_profile()
    idx = json.load(open(os.path.join(HERE, "data", "index.json")))
    ix = {k: i for i, k in enumerate(idx["meta"]["fields"])}
    g = lambda p, k: p[ix[k]] if ix[k] < len(p) else None
    pts = []
    for b in ("NA", "EP"):
        for sid, P in json.load(open(os.path.join(HERE, "data", f"basin_{b}.json"))).items():
            if not 2004 <= int(sid[:4]) <= 2025:
                continue
            for p in P:
                if p[0][8:12] not in ("0000", "0600", "1200", "1800") or g(p, "nat") != "TS":
                    continue
                if (g(p, "d2l") or 0) < 100 or g(p, "ebt") == 1:
                    continue
                r34 = [g(p, f"r34{q}") for q in ("ne", "se", "sw", "nw")]
                if any(x is None for x in r34) or max(r34) <= 0 or g(p, "vmax") is None:
                    continue
                pts.append((b, sid, p))
    random.Random(1).shuffle(pts)
    pts = pts[:n]
    print(f"{len(pts)} over-water best-track points (2004-2025)")
    rows = []
    for b, sid, p in pts:
        r34 = [g(p, f"r34{q}") for q in ("ne", "se", "sw", "nw")]
        P = W.Point(g(p, "lat"), g(p, "lon"), g(p, "vmax"), r34, g(p, "spd"), g(p, "dir"))
        if not P.ok:
            continue
        for thr in (34, 50, 64):
            obs = [g(p, f"r{thr}{q}") for q in ("ne", "se", "sw", "nw")]
            if any(x is None for x in obs) or g(p, "vmax") < thr + 5:
                continue
            pr = {m: W.quadrant_radii_nm(P, thr, m) for m in W.MODES}
            sym = W.Point(g(p, "lat"), g(p, "lon"), g(p, "vmax"), r34, 0.0, 0.0)   # no motion: symmetric
            pr["symmetric"] = W.quadrant_radii_nm(sym, thr, "motion") if sym.ok else [np.nan] * 4
            rows.append((thr, obs, pr, g(p, "spd") or 0))
    for thr in (34, 50, 64):
        R = [r for r in rows if r[0] == thr]
        if not R:
            continue
        print(f"\nR{thr}: {len(R)} points x 4 quadrants" + ("   (fit target for 'quadfit')" if thr == 34 else "   (held out)"))
        print(f"  {'model':10s} {'MAE nm':>7s} {'bias nm':>8s} {'r(quad anomaly)':>16s} {'MAE nonzero obs':>16s}")
        for m in ("symmetric", "motion", "quadfit"):
            o = np.array([r[1] for r in R], float); q = np.array([r[2][m] for r in R], float)
            ok = np.isfinite(q).all(axis=1)
            o, q = o[ok], q[ok]
            err = q - o
            ao = o - o.mean(axis=1, keepdims=True); aq = q - q.mean(axis=1, keepdims=True)
            nz = o > 0
            c = np.corrcoef(ao.ravel(), aq.ravel())[0, 1] if aq.std() > 0 else float("nan")
            print(f"  {m:10s} {np.abs(err).mean():7.1f} {err.mean():8.1f} {c:16.2f} {np.abs(err[nz]).mean():16.1f}")


if __name__ == "__main__":
    main()
