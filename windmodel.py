"""windmodel.py — 2-D surface wind field of a tropical cyclone from best-track data, built on
Dan Chavas's `tcwindprofile` model (pip install tcwindprofile; https://pypi.org/project/tcwindprofile/).

Used by build_impacts.py for the modeled wind-exposure layers on tcviewer.org/impacts/, and by
validate_windmodel.py. Two versions of the asymmetry, selectable everywhere by `mode`:

  "motion"  (theory only)  azimuthal-mean profile + motion asymmetry. The mean profile is the
            tcwindprofile model: Vmax_mean = Vmax - 0.55*Vtrans (Lin & Chavas 2012), mean R34 =
            0.85 x the mean of the four quadrant radii (quadrant radii are maxima within each
            quadrant), Rmax from R34 by Chavas & Knaff (2022, via tcwindprofile), and the complete
            analytic profile of Tao et al. (2026). Total wind = rotating wind + 0.55 x the
            translation vector rotated 20 deg toward the low (surface inflow) -- exactly as the JS
            port on the windfield pages (www/extremewx/tc/windfield/track.html, speedAt()).

  "quadfit" (fit to the quadrant radii) the same mean profile, but the outer wind field bends to
            match the best-track 34-kt quadrant radii, the standard approach of the asymmetric
            Holland models used for storm-surge forcing (Mattocks & Forbes 2008; the Generalized
            Asymmetric Holland Model in ADCIRC):
              1. R34(theta): exact wavenumber-0/1/2 Fourier interpolation through the four
                 quadrant values placed at the quadrant centres (45/135/225/315 deg), times 0.85,
                 so its azimuthal mean is the same mean R34 the model uses.
              2. Motion is removed before fitting: at each azimuth the ROTATING wind must equal
                 the speed that, added to the translation vector, gives a total of 34 kt there.
              3. The rotating profile at each azimuth is the same analytic profile, with the same
                 Vmax_mean and Rmax, anchored at (R34(theta), that rotating speed) instead of
                 (mean R34, 34 kt). The total wind then crosses 34 kt at the observed radius in
                 every direction, and its peak is still the best-track Vmax.
              4. A very large quadrant: R34(theta) is capped where the profile would rise outside Rmax
                 (see Rmax below). A very small or zero quadrant: R34(theta) is floored where the profile would stop
                 being physical (angular momentum at the anchor must exceed Mmax by 5%, and the anchor
                 must be beyond 1.2 x Rmax). Where the interpolated radius falls below that floor
                 the total wind is blended toward a cap just under 34 kt (fully capped where the
                 interpolation reaches 0, i.e. a quadrant with no 34-kt wind).

The analytic profile (`vrot`) is the closed form of tcwindprofile.windprofile.generate_wind_profile
(Tao et al. 2026) with its 34-kt anchor generalised to any (radius, speed); with the 34-kt anchor
it reproduces the package (checked in validate_windmodel.py). Rmax comes from the package itself
(tcwindprofile.tc_rmax_estimatefromR34kt.predict_Rmax_from_R34kt), so it follows whatever the
installed package does. tcviewer always uses the latest release (Dan, 2026-12-30); since v2.2.0 that
includes the CK22 Eq. 8 large-Rmax bias adjustment, blended in between 40 and 80 km, with the estimate
capped at 0.9 x R34 (the package's TCWindProfileWarnings are silenced here).

Rmax: CK22 from the package, raised where needed so the profile decreases monotonically outside Rmax
(large, weak storms; ~3% of U.S. best-track points with v2.1.3, fewer with v2.2.0's larger Rmax). The package
itself only warns there; raising Rmax is this module's own choice. Weak, fast storms keep Vmax_mean >= 35 kt by shrinking
the translation part (see Point).

Winds are 1-min sustained, open exposure (no reduction over land); best-track Vmax already decays
inland.
"""
import math
import warnings
import numpy as np

KT = 0.5144444          # m/s per kt
KM_NM = 1.852
OMEGA = 7.2921e-5
CHI = 1.5               # Tao et al. (2025) outer-profile slope parameter, as in tcwindprofile
V34 = 34 * KT
ALPHA_T, BETA_T = 0.55, 20.0      # translation fraction and inflow rotation (deg), Lin & Chavas (2012)
QUAD_DEG = np.array([45.0, 135.0, 225.0, 315.0])
MODES = ("motion", "quadfit")

try:   # pip install --upgrade tcwindprofile  (>= 2.2.0: numpy only at import; matplotlib only for its plots)
    from tcwindprofile.tc_rmax_estimatefromR34kt import predict_Rmax_from_R34kt as _ck22
    IMPORT_ERROR = None
except ImportError as e:     # build_impacts.py checks HAVE_TCWINDPROFILE and skips the stage
    _ck22, IMPORT_ERROR = None, str(e)
MIN_VERSION = (2, 2, 0)       # tcviewer uses the latest release; older ones differ (no CK22 Eq. 8 adjustment in 2.1.x)
try:
    from importlib.metadata import version as _pkg_version
    TCWP_VERSION = _pkg_version("tcwindprofile") if _ck22 is not None else None
except Exception:
    TCWP_VERSION = None
if _ck22 is not None:
    _v = tuple(int(x) for x in (TCWP_VERSION or "0").replace("-", ".").split(".")[:3] if x.isdigit())
    if _v < MIN_VERSION:      # too old: skip the stage (build_impacts.py keeps the last build's values)
        _ck22, IMPORT_ERROR = None, f"tcwindprofile {TCWP_VERSION} is older than 2.2.0"
HAVE_TCWINDPROFILE = _ck22 is not None


def vrot(r_m, Vm, Rm, Va, Ra, f):
    """Rotating (azimuthal-mean-type) wind [m/s] at radius r_m [m] for a profile with maximum Vm [m/s]
    at Rm [m], passing through speed Va [m/s] at radius Ra [m]; Coriolis f [1/s]. All arguments
    broadcast. Same four segments and equations as tcwindprofile.windprofile.generate_wind_profile:
    eye (linear), inner core (linear angular momentum), modified Rankine, Ekman-suction outer."""
    r = np.maximum(r_m, 1.0)
    Mmax = Vm * Rm + 0.5 * f * Rm ** 2
    Ma = Va * Ra + 0.5 * f * Ra ** 2
    SL = (Ma / Mmax - 1.0) / (Ra / Rm - 1.0)
    Aa = 0.5 / f * (SL * Mmax / Rm) ** 2 + Mmax * (1.0 - SL)
    Raa = SL * Mmax / f / Rm
    sq = np.sqrt(2.0 * Aa / f)
    t = 0.5 * np.sqrt(CHI * Aa * sq + Aa / (2.0 * f))
    Rba = t - 0.25 * sq
    R0 = t + 0.75 * sq
    v_eye = Vm * r / Rm
    v_sl = ((SL * (r / Rm - 1.0) + 1.0) * Mmax - 0.5 * f * r ** 2) / r
    v_mr = Aa / r
    v_e04 = (Aa - 0.5 * f * Rba ** 2) / r + f * Rba - 0.5 * f * r
    v = np.where(r < Rm, v_eye,
        np.where(r <= Raa, v_sl,
        np.where(r <= Rba, v_mr,
        np.where(r <= R0, v_e04, 0.0))))
    return np.where(np.isfinite(v), np.maximum(v, 0.0), np.nan), R0


def outer_radius_m(Vm, Rm, Va, Ra, f):
    return vrot(np.array([1.0]), Vm, Rm, Va, Ra, f)[1]


def fourier4(q):
    """Coefficients (a0, a1, b1, b2) of R(th) = a0 + a1 cos th + b1 sin th + b2 sin 2th through the four
    quadrant values q = [NE, SE, SW, NW] at the quadrant centres (th = compass bearing)."""
    th = np.radians(QUAD_DEG)
    A = np.stack([np.ones(4), np.cos(th), np.sin(th), np.sin(2 * th)], axis=1)
    return np.linalg.solve(A, np.asarray(q, float))


def fourier_eval(c, th_rad):
    return c[0] + c[1] * np.cos(th_rad) + c[2] * np.sin(th_rad) + c[3] * np.sin(2 * th_rad)


class Point:
    """Model state at one (possibly interpolated) track time."""
    __slots__ = ("ok", "lat", "lon", "f", "sgn", "Vm", "Rm", "Rm_ck22", "R34m", "Te", "Tn", "coef", "rcut", "vmax_kt")

    def __init__(self, lat, lon, vmax_kt, r34q_nm, spd_kt, dir_deg):
        self.ok = False
        q = [0.0 if (x is None or not np.isfinite(x)) else float(x) for x in r34q_nm]
        if vmax_kt is None or not np.isfinite(vmax_kt) or max(q) <= 0 or abs(lat) < 2:
            return
        spd = 0.0 if spd_kt is None or not np.isfinite(spd_kt) else float(spd_kt)
        dirr = 0.0 if dir_deg is None or not np.isfinite(dir_deg) else float(dir_deg)
        if vmax_kt < 35:
            return
        Vnhc = vmax_kt * KT
        # tcwindprofile needs Vmax_mean > 34 kt. A weak, fast storm (e.g. 40 kt moving 15 kt) would fall
        # below that and lose its 34-kt winds entirely, though the best track says they exist: there,
        # keep Vmax_mean at 35 kt and shrink the translation part so the peak total is still Vmax.
        self.Vm = max(Vnhc - ALPHA_T * spd * KT, 35 * KT)
        a_tr = max(Vnhc - self.Vm, 0.0)       # = 0.55 x translation speed, except in that case
        self.R34m = 0.85 * float(np.mean(q)) * KM_NM * 1000.0
        self.f = 2 * OMEGA * math.sin(math.radians(abs(lat)))
        try:
            with warnings.catch_warnings():       # the package warns when it caps Rmax at 0.9 R34; expected here
                warnings.simplefilter("ignore")
                self.Rm = float(_ck22(VmaxNHC_ms=Vnhc, R34ktmean_km=self.R34m / 1000.0, lat=lat)) * 1000.0
        except Exception:
            return
        # (<= with a hair of slack: since v2.2.0 the package itself caps Rmax at exactly 0.9 R34)
        if not (np.isfinite(self.Rm) and 1000.0 < self.Rm <= 0.9 * self.R34m * (1 + 1e-9)):
            return
        # A large, weak storm (broad tropical storms, extratropical transition: ~3% of U.S. best-track points)
        # can carry so much angular momentum at R34 that the profile's wind keeps rising outside Rmax --
        # beyond Vmax. The inner-core segment decreases outward only if f (R34 - Rmax)^2 / 2 <= R34 (Vm - V34),
        # so there Rmax is raised to the smallest value that keeps it monotonic (still capped at 0.9 R34).
        self.Rm_ck22 = self.Rm
        Rmono = self.R34m - math.sqrt(2.0 * self.R34m * (self.Vm - V34) / self.f)
        self.Rm = min(max(self.Rm, Rmono), 0.9 * self.R34m)
        self.lat, self.lon, self.vmax_kt = lat, lon, vmax_kt
        self.sgn = 1.0 if lat >= 0 else -1.0
        hd = math.radians(dirr); a = a_tr; b = self.sgn * math.radians(BETA_T)
        te, tn = a * math.sin(hd), a * math.cos(hd)
        self.Te, self.Tn = te * math.cos(b) - tn * math.sin(b), te * math.sin(b) + tn * math.cos(b)
        self.coef = fourier4(q)
        R0 = outer_radius_m(self.Vm, self.Rm, V34, self.R34m, self.f)
        qmax = max(q) * KM_NM * 1000.0
        # winds >= 34 kt lie well inside this (outside Rmax the profile only decreases)
        self.rcut = float(min(max(1.6 * max(qmax, self.R34m), 3 * self.Rm), R0 if np.isfinite(R0) else 3e6))
        self.ok = True

    def speed(self, dx_m, dy_m, mode):
        """Total 10-m wind speed [m/s] at offsets (east, north) [m] from the centre."""
        r = np.hypot(dx_m, dy_m)
        rs = np.maximum(r, 1.0)
        ex, ny = dx_m / rs, dy_m / rs                   # position unit vector
        tx, ty = -self.sgn * ny, self.sgn * ex          # cyclonic tangential unit vector
        if mode == "motion":
            v, _ = vrot(r, self.Vm, self.Rm, V34, self.R34m, self.f)
            w = None
        else:
            th = np.arctan2(dx_m, dy_m)                 # compass bearing of the point from the centre
            Rq = 0.85 * fourier_eval(self.coef, th) * KM_NM * 1000.0
            tdot = tx * self.Te + ty * self.Tn          # translation component along the rotating wind
            T2 = self.Te ** 2 + self.Tn ** 2
            Va = -tdot + np.sqrt(np.maximum(tdot ** 2 - T2 + V34 ** 2, 0.0))
            Va = np.clip(Va, 0.2 * V34, 0.95 * self.Vm)
            # floor on the anchor radius: angular momentum must still increase outward from Rmax
            # (M_anchor >= 1.05 Mmax), else the analytic profile breaks down; and at least 1.2 Rmax
            Mmax = self.Vm * self.Rm + 0.5 * self.f * self.Rm ** 2
            RM = (-Va + np.sqrt(Va ** 2 + 2 * self.f * 1.05 * Mmax)) / self.f
            floor = np.maximum(1.2 * self.Rm, RM)
            w = np.clip(Rq / floor, 0.0, 1.0)           # < 1 where a quadrant has (almost) no 34-kt wind
            # ceiling: the monotonic condition above, f (Ra - Rm)^2 / 2 <= Ra (Vm - Va), solved for Ra
            D = self.Vm - Va; fR = self.f * self.Rm
            Rceil = ((fR + D) + np.sqrt((fR + D) ** 2 - fR ** 2)) / self.f
            Ra = np.minimum(np.maximum(Rq, floor), np.maximum(Rceil, floor))
            v, _ = vrot(r, self.Vm, self.Rm, Va, Ra, self.f)
            vm, _ = vrot(r, self.Vm, self.Rm, V34, self.R34m, self.f)
            v = np.where(np.isfinite(v), v, vm)         # guard: fall back to the mean profile
        v = np.minimum(v, self.Vm)                      # guard: the rotating wind never exceeds Vmax_mean
        ue, un = tx * v + self.Te, ty * v + self.Tn
        s = np.hypot(ue, un)
        if w is not None:
            s = w * s + (1.0 - w) * np.minimum(s, V34 - 0.05)
        return s


def radius_on_bearing(P, bearing_deg, vth_ms, mode, rmax_m=None):
    """Outermost radius [m] along a compass bearing where the total wind is >= vth (None if never)."""
    rmax_m = rmax_m or P.rcut * 1.2
    b = math.radians(bearing_deg)
    rr = np.linspace(1000.0, rmax_m, 600)
    s = P.speed(rr * math.sin(b), rr * math.cos(b), mode)
    idx = np.nonzero(s >= vth_ms)[0]
    return float(rr[idx[-1]]) if len(idx) else None


def quadrant_radii_nm(P, vth_kt, mode, step=5):
    """Model quadrant radii [nm], defined like the best track: the MAXIMUM extent of vth winds within each
    quadrant (NE 0-90, SE 90-180, SW 180-270, NW 270-360), 0 if none."""
    out = []
    for q0 in (0, 90, 180, 270):
        best = 0.0
        for b in range(q0 + step // 2, q0 + 90, step):
            r = radius_on_bearing(P, b, vth_kt * KT, mode)
            if r:
                best = max(best, r)
        out.append(best / 1000.0 / KM_NM)
    return out
