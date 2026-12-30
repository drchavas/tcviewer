# tcviewer.org — Tropical Cyclone Track & Wind-Field Explorer

Interactive viewer for global tropical-cyclone best tracks and wind fields from NOAA
**IBTrACS v04r01**, using the US agency for each basin (NHC in the Atlantic / E–C Pacific,
JTWC elsewhere). Track colored by Saffir–Simpson category, with 34/50/64-kt wind-radii swaths
and Rmax; click any track point for its date, position, intensity, size, and size-percentile
vs. that basin's climatology.

Live at **https://tcviewer.org/** (GitHub Pages).

## View modes

A top-of-panel **Mode** dropdown chooses the view; each mode hides the others' controls.

- **Single Storm** (default) — Basin → Year → Storm dropdowns; plots one storm's full track,
  swaths and the lifecycle time-series strip (below). Opens on **Helene (2024)** with its
  03:10 UTC landfall point selected on desktop.
- **Day in History** — a `YYYY / MM / DD` date; plots every storm active that day, full tracks,
  ringing the timesteps that fall on that day.
- **Month in History** — a `YYYY / MM` month; same idea over the whole month.
- **Any date range** — `From` and `To` dates; every storm active anywhere in the window.

Day/Month/Range default the date boxes to Helene's landfall day / month. The `Day`/`Month`/`Range`
number boxes have wrapping steppers (month `1` ↓ → December of the previous year; day `1` ↓ → last
day of the previous month) and are leap-aware (stepping past Feb 28 lands on Feb 29 only in a leap
year), because each step normalizes through a `Date.UTC` built with the **actual** year.

A **"White circles = timesteps within the selected …"** hint pill appears at the top of the map in
the three history modes to explain the ringed positions.

## Layout
- `index.html` — the whole app (one file; Leaflet + polygon-clipping from CDN).
- `data/index.json` — storm list for the dropdowns + per-basin climatology (loaded first).
- `data/basin_<B>.json` — `{ sid: [points…] }` for one basin, fetched on demand and cached
  in memory (revisiting a basin is instant). The host CDN compresses these on the fly.
- `process_storms.py`, `update_data.sh` — rebuild the data from IBTrACS.
- `landfall.js` — county wind-exposure add-on (preview; see below).
- `geo/states.topo.json.gz`, `geo/counties.topo.json.gz` — U.S. border TopoJSON (Census cartographic
  boundaries), copied from extremewx.org's `scs/trends/geo/`; gzipped on disk, decompressed in the browser.
- `impacts/`, `build_impacts.py` — the Hurricane Hazards & Impacts page and its data builder (see below).
- `CNAME` — custom domain for GitHub Pages.

## Operational (near-real-time) data
NOAA updates IBTrACS only every few days to a week (e.g. files dated Thu 8 Oct 2026 09 UTC ended Isaias
at 8 Oct 00Z, before its landfall). `merge_operational.py` (stdlib only) tops up data/ with NHC's
operational best track ("b-deck", https://ftp.nhc.noaa.gov/atcf/btk/, updated every 6 h) for this year's
Atlantic / E & C Pacific storms whose b-deck changed in the last 21 days: it appends b-deck times after
each storm's last IBTrACS point (IBTrACS stays the reference where it exists), adds storms IBTrACS doesn't
have yet (provisional SID built IBTrACS-style from the first point), and records `op` / `n_ibtracs` per
storm and `meta.op_through`, shown in the header stamp. Re-running is safe (it truncates back to the
IBTrACS points first). Not merged: landfall flags (`lf`) and distance-to-land (`d2l`), which b-decks
don't carry; JTWC basins (W Pacific, Indian Ocean, S Hemisphere) stay at IBTrACS's pace.
The GitHub Action `.github/workflows/refresh-data.yml` now runs **every 6 h** (03/09/15/21:17 UTC):
IBTrACS download + rebuild, then `merge_operational.py`, committing only if storm data changed.

## Update the data
```
python3 process_storms.py --update    # download latest IBTrACS + rebuild data/*.json
git add -A && git commit -m "data refresh" && git push   # GitHub Pages redeploys
```
`--update` downloads the global IBTrACS CSV into this folder (git-ignored; ~330 MB) and
rebuilds `data/`. Plain `process_storms.py` reuses a local CSV if present.

## Data notes
- All basins, entire record, at synoptic (6-hourly) resolution plus landfall and wind-radii
  points (interpolated 3-hourly points dropped to keep files small).
- Wind radii (R34/R50/R64), Rmax, POCI and ROCI: NHC post-season best track from 2004 (via IBTrACS);
  JTWC basins from ~2001. The most recent season is provisional/operational.
- **Extended Best Track (added 2026-11-14).** For NHC storms before 2004, `process_storms.py` fills
  size data from CIRA's Extended Best Track (EBTRK v3.0.2, Demuth et al. 2006), kept gzipped in
  `sources/ebtrk/` (provenance and md5s in `sources/ebtrk/SOURCE.md`). Coverage: Atlantic radii from
  1988 (1988–89 only where aircraft data existed), E/C Pacific from 1990 — 545 storms, ~14,200
  points. These are NHC's **real-time operational** estimates, not post-season analyses, so each
  point that gets any of them carries `ebt` = 1 (new last field in `meta.fields`) and the data box
  says so; the legend note and the About section mention it too. Rules: 1988–2003 only (the file's
  pre-1988 radii are all-zero placeholders); matched by ATCF id + synoptic time and skipped if the
  positions differ by > 1° (EBTRK's EP121989 is a different storm). **Before 2004 the 34/50/64-kt radii
  come from EBTRK only** (decided 2026-11-15): IBTrACS's 2001–03 radii are R34-only real-time values
  (no R50/R64) that differ from EBTRK at ~27% of shared times, so mixing them made storms inconsistent
  and hid the hurricane-force radii (Isabel 2003 had no 64-kt footprint). Rmax/POCI/ROCI keep IBTrACS
  where present (identical to EBTRK wherever both exist) and are filled from EBTRK where missing. The size climatology still
  uses 2004 onward only, so the percentiles are unchanged. Static: EBTRK ends in 2021 and only its
  pre-2004 part is used, so it never needs refreshing.

## Rendering decisions worth not undoing

These were each reached deliberately; changing one is easy to do without realizing.

### Antimeridian (180°) handling
Raw IBTrACS longitudes near the dateline jump 179 → −179 (and `USA_LON` can even read >180, e.g.
180.70), which made tracks and — worse — the wind-footprint polygons smear across the entire map.
Two coordinated pieces fix it:
- **`dest()` returns longitude continuous with its input** (no `((lon+540)%360)−180` wrap), so a
  footprint centered near ±180 stays a small local polygon instead of one spanning ~357°.
- **`unwrapLons(pts)`** makes each storm's longitudes continuous (…178,179,180,181…) *and*
  re-centers the whole track so its **median** longitude lands in [−180,180] — i.e. places the
  storm on whichever side of the dateline holds most of it. Track, dots, labels, footprint centers
  and the clicked-point highlight all use these unwrapped longitudes (`curULon`). Single-storm view
  is then coherent (panned onto the wrapped map copy); the global history modes stay essentially
  within −180…180, a straddler overhanging a few degrees. Fully containing a 50/50 straddler would
  need antimeridian polygon splitting — not done.
- **Dashed red date lines** are drawn at ±180 (and ±540 for the wrapped copies) as a reference.

### Lifecycle time-series strip (single-storm only)
Below the map: three small-multiple SVG charts — **Vmax (kt)**, **Pmin (mb)**, **Size (nm)** with
R34 / R64 / Rmax lines (R50 deliberately omitted here; still in the click popup). A yellow vertical
marker tracks the selected timestep and each panel prints that timestep's values; clicking a chart
selects the nearest point on the map. Charts use `preserveAspectRatio="none"` with
`vector-effect="non-scaling-stroke"` so they stretch to fill without distorting line weight, and all
tick labels are HTML overlays (SVG text would stretch). Hidden in the history modes and on
small/short screens.

### View lock / global framing
The map auto-frames a selected storm until the user takes over. The **first** time a date is entered
it snaps to a global view and then the domain stays fixed (subsequent date/storm changes don't move
it); any manual zoom/pan also locks it. A **"Zoom to global"** button resets it. Returning to Single
Storm unlocks and re-frames the storm. Programmatic moves are guarded so they don't count as a user
zoom.

### Page layout: app on one screen, "About this page" below
The app (`#screen`: header + map + time-series strip) is exactly one screen tall (`100vh`/`100dvh`),
and the page scrolls to an `#about` section below it holding the description, sources, the
tcatlas.org pointer, the copyright and the feedback line. The header
is slim: title, the Hurricane Hazards & Impacts pill, and one line "Data last updated … · About this page ↓ ·
Send feedback". (Until 2026-11-13 the body was `overflow:hidden` and all of that text sat in the header,
shrinking the map.) Keep the explanatory text on the page rather than in a pop-up: tcviewer is the
indexable site, and search engines weight visible text.

### Zoom buttons and Play (2026-12-08)
Leaflet's +/- zoom control stays top-left but is shifted right of the View panel (`#map .leaflet-top.leaflet-left`:
258 px, 192 px on phones; `#rangeHint` moved to 312 px); it had been hidden under the panel. **▶ Play storm** (View
panel, single-storm mode) steps through the track one point per second via `selectPoint()`, from the first point;
Pause then Play resumes; clicking a point while playing jumps there; stops at the end, on a new storm or mode change.

### Left-hand panel heights
The View panel and the legend used to get a fixed 50% of the map height each, so on shorter
windows the storm's "Hazards & impacts of this storm →" link slid below the View panel's scroll and
looked missing. A small script at the end of `index.html` now gives the View panel the height it
needs (up to the map height minus 70 px for the legend) and the legend the rest; it re-fits on
resize, on opening/closing either panel, on each storm render and when the link appears. Phones
and short screens (the `@media (max-width:640px), (max-height:540px)` block) keep the CSS rules.

### Wind-footprint performance
Building the swath unions (polygon-clipping) is by far the slowest step, so **only checked layers
are built** — hidden layers cost nothing (previously Rmax was computed on every load despite being
off by default). **Range mode defaults all footprint boxes off** for a fast initial load; Single
Storm / Day / Month default 34 & 64 kt on; 50 kt (added 2026-10) and Rmax default off. Turning a layer on rebuilds the current view
and shows a **"Loading 34 kt wind footprints…"** message (painted before the blocking rebuild, same
trick the date-change message uses). The checkbox is the single source of truth — there is no
hidden "too many storms" override.

### U.S. state & county borders
Two legend checkboxes (both default on). Drawn with `topojson.mesh` (each shared border once, no
fills, non-interactive) on a canvas in pane `pborder` (z 260: above the graticule, below footprints
and tracks), with copies at ±360° so Alaska/Hawaii keep outlines on wrapped map copies. Counties
show only at zoom ≥ 4 (`COUNTY_MINZOOM`); below that the legend says "(zoom in)". The `.gz` files
are fetched raw and un-gzipped with `DecompressionStream`, falling back to plain JSON if a host
ever serves them with `Content-Encoding: gzip`.

### County wind exposure ("Landfall", preview — `?landfall=1`)
`landfall.js` loads only when the URL has `?landfall=1`, so the public page is unchanged. For the
storm on screen (Single Storm mode) it rasterises the 34/50/64 kt wind-radii swath unions — the same
polygons the map draws, shared via `TCV.swathUnion()` and cached per storm — and every U.S. county
onto one ~0.02° lat/lon grid, then counts cells to get the **share of each county's area** inside each
swath. Counties are colored by the strongest level reached (one magenta hue, brighter = stronger);
a Threshold select (34/50/64 kt) and a "counts if" rule (any part / ≥25% / ≥50% of area) drive the
outlines, the summary (counties, states, population, area-weighted population) and the sortable list
(click a row to zoom). Hover a colored county for its shares and population. ~0.6–0.9 s per storm.
- Hooks in `index.html`: `window.TCV` (`map`, `ix`, `current`, `swathUnion`, `countyTopo`, `geoReady`)
  and a `tcv:storm` event after each single-storm render (`detail:null` in the history modes).
- `geo/county_pop.json` — Census Vintage 2024 county estimates (PR municipios from prm-est2024; CT's 8
  former counties, which the county file uses, from Vintage 2020 scaled to CT's 2024 total).
- Superseded on the impacts page by the modeled wind layers (tcwindprofile; see *Modeled wind* below).

## Hurricane Hazards & Impacts page (`impacts/`, public beta since 2026-10-14)

Linked from the track explorer: a pill under the main title, and a "Hazards & impacts of this storm →" link in the
View panel shown only for storms the impacts page covers (looked up by IBTrACS SID in `impacts/data/index.json`, which
carries `sid` for this). Also listed on extremewx.org (Tropical Cyclones → Historical Event Viewer).

A separate, public-facing page (tcviewer.org/impacts/) for people who care about **impacts** rather than
meteorology: pick a storm, see what it did to each U.S. county. Plain units (mph, inches, feet, local
time). Shareable URLs: `impacts/?storm=helene-2024&layer=rain&county=37021`.
- **Files**: `impacts/index.html` (markup + CSS), `impacts/app.js` (all logic), `impacts/data/index.json`
  (storm list + headline numbers), `impacts/data/storms/<slug>.json` (one per storm, 30–300 KB),
  `impacts/sources/` (Klotzbach et al. 2026 supplementary landfall table, CC BY 4.0). Shares
  `geo/counties.topo.json.gz`, `geo/states.topo.json.gz`, `geo/county_pop.json` with the main page.
- **Storms**: every Atlantic / East-Pacific storm since **1988** whose 34-kt wind radii touched a U.S. county
  (201 as of Nov 2026: 65 from 1988–2003, 136 from 2004 on). Extended back from 2004 on 2026-11-16 using the
  Extended Best Track radii merged into `data/basin_*.json` (see Data notes). What older storms get:
  - wind (real-time radii, not post-season best track), PRISM rain (from 1981), Muller et al. deaths (Atlantic,
    1963+), Mooney et al. normalized damage (1900–2023), Klotzbach et al. peak surge (hurricane landfalls 1964+);
  - **no Storm Events before 1996** (`SE_YEAR0`): NCEI's files before 1996 hold only tornado / thunderstorm-wind
    / hail rows with no narratives, which can't be tied to a storm — the page shows "Storm Events start in 1996"
    instead of zeros; USGS high-water marks almost never (Isabel 2003 only); EAGLE-I outages never (2015+).
  - Page: an "Older storm" note under the landfall sentence for storms before 2004; Andrew 1992 shows two
    Miami-Dade landfalls because HURDAT2 has two (Elliott Key, then the mainland).
- **Estimated landfalls** also apply to pre-2004 storms with no HURDAT2 landfall record (Beryl 1988 LA,
  Marco 1990 FL, Iniki 1992 Kauai), and `track_landfalls()` now catches a centre crossing a small island
  between two 6-hourly fixes (Iniki), not only one that ends a step over land. Flagged "Landfall estimated…" on
  the page. Iniki's estimate reads Cat 3 (interpolated 110 kt) where NHC's report has Cat 4 at landfall.
- **Layout**: header with landfall sentence(s) in local time → Hazards / Impacts / Exposure headline tiles →
  map with **layer chips that toggle independently and stack** (Hazards: wind, rain, storm surge, inland flooding, tornadoes ·
  Impacts: deaths, injuries, damage, power outages · Exposure: population) — each newly turned-on layer draws on top (numbered
  badges), one opacity slider, stacked collapsible legend, tooltip lists every active layer — plus a one-of
  **Backdrop** set (same sources as extremewx.org's scsdash) that toggle independently and blend, over an
  always-on Esri dark gray canvas: Topography (Esri World_Physical_Map, native z8), Night lights (NASA GIBS
  VIIRS Black Marble 2016, native z8 — recolored client-side by `GlowTiles` into an amber glow whose alpha
  follows brightness, so the black sky is transparent; GIBS sends CORS headers), Highways (Esri
  World_Street_Map, `mix-blend-mode: multiply`). **Default: Topography + Night lights.** A second slider sets
  backdrop strength. Light backdrops switch the track/outline/mesh colors to dark. Storms are picked with
  Basin → Year → Storm dropdowns like the track explorer (plus a search box and Notable chips), so other basins
  can be added later without changing the picker. Map is full-width, directly
  under the layer bar; clicking a county opens a small popup card over the map's top-right corner (× or Esc
  closes it; bottom sheet on phones) → headline-number tiles → storm overview (deaths by cause, outage curve,
  damage/surge by landfall, Storm Events, top-county lists in flowing columns) → sortable county table
  (sorted by the newest layer) → sources.
  URL: `?storm=&layers=wind,rain&bg=topo,lights&op=75&bgop=100&county=` (`bg=none` for the plain map).
- **Main page link**: `../?sid=<IBTrACS SID>` opens that storm in the track explorer (added to index.html).

### Modeled wind (`windmodel.py`, added 2026-11-28)
Three layers — **Peak wind (model)**, **Hours 39+ mph (model)**, **Hours 74+ mph (model)** — with a legend toggle between two
asymmetry options (`?wm=motion` for the second; default is the fit). Per county, per option, `counties[g].m = {q:[…], a:[…]}`:
`[peak kt, share of county ≥34, ≥50, ≥64 kt, longest hours ≥34, ≥50, ≥64 kt]`; stored where either option's peak ≥ 30 kt.
`rec.windmodel` holds the metadata (package version, field list). County card shows both options side by side; table has
"Model wind (mph)" and "39+ mph hours" columns for the selected option.
- **Profile** (both options): tcwindprofile's analytic profile (Tao et al. 2025) — Vmax_mean = Vmax − 0.55·Vtrans,
  mean R34 = 0.85 × mean of the 4 quadrant radii, Rmax from R34 by CK22 via the package (≥ 2.2.0: CK22 Eq. 8 bias adjustment
  blended in between an unadjusted Rmax of 40 and 80 km, capped at 0.9 R34 — follows the package; tcviewer always uses
  the latest release, and `windmodel.py` refuses anything older than 2.2.0). `windmodel.vrot` is the closed form, generalised to any anchor (R, V);
  with the 34-kt anchor it matches `generate_wind_profile` to 1e-14 m/s.
- **`a` = motion**: mean profile + 0.55 × translation rotated 20° toward the low (Lin & Chavas 2012), same as the windfield JS port.
- **`q` = quadfit** (GAHM-style, the storm-surge-forcing standard): R34(θ) = exact wavenumber-0/1/2 Fourier fit through the
  quadrant radii at 45/135/225/315°, ×0.85; motion removed first (rotating speed at R34(θ) such that rotating + translation
  = 34 kt); same Vm and Rm, anchored at (R34(θ), that speed). Small/zero quadrants: anchor floored at max(1.2 Rm, R where
  M = 1.05 Mmax) with the wind blended to a cap just under 34 kt; very large quadrants: anchor capped where the profile would
  rise outside Rmax.
- **Guards**: (1) weak fast storms (Vmax − 0.55 Vt < 35 kt) keep Vmax_mean = 35 kt with the translation part shrunk so the peak
  is still Vmax (else tcwindprofile has no 34-kt winds at all); (2) large weak storms where f(R34−Rmax)²/2 > R34(Vm−V34)
  (the inner-core wind would rise outside Rmax, past Vmax; ~3% of U.S. best-track points, mostly broad TS / ET): Rmax raised to
  the smallest monotonic value, ≤ 0.9 R34; (3) rotating wind ≤ Vmax_mean.
- **Sweep**: track sub-stepped every ≤ 4 km of motion and ≤ 30 min (lat/lon/Vmax/radii linear, motion as a vector; radii missing
  at a point — e.g. landfall records between synoptic times, never in the EBT — interpolated in time from points ≤ 12 h either
  side; gaps > 12 h skipped). Evaluated on 0.05° land cells of three domains (CONUS, PR, HI; county index cached in
  `.impacts_cache/wm_*_county_index.npy`; counties too small for a cell centre use their representative point) within
  `rcut` = min(max(1.6·max(R34q, R34mean), 3 Rmax), R0). ~1–7 s per storm, ~5 min for all 201. Alaska not covered (Oho 2015 → none).
- **Winds**: 1-min sustained, 10 m, open exposure, no land reduction, no gusts. Over land the model follows the best track's Vmax decay.
- **Validation** (`python3 validate_windmodel.py [N]`; 3000 random synoptic over-water NHC points 2004–2025, held-out 50/64-kt
  radii defined like the best track, max extent per quadrant), MAE nm (corr. of quadrant anomalies):
  R34 sym 23.5 · motion 22.0 (0.46) · quadfit 11.2 (0.87, fit target); R50 13.6 · 12.7 (0.42) · 12.1 (0.46);
  R64 9.6 · 9.3 (0.31) · 8.9 (0.32). Quadfit slightly better on held-out radii.
- **Known**: very large, weak hurricanes give broad flat profiles, so hurricane-force reaches far: Sandy 2012 has 117 counties
  ≥ 64 kt (quadfit) vs 15 from the R64 swath. All storms: counties ≥ 64 kt quadfit 1227 / motion 1258 vs 1157 from R64 radii;
  ≥ 34 kt 12914 / 14895 vs 16304 from R34 radii (radii swaths use any part of the county).

### Rebuilding the data: `python3 build_impacts.py`
Needs `shapely` (≥2), `numpy`, `pandas`, `openpyxl`, `tifffile`, `imagecodecs` (`pip install shapely tifffile imagecodecs openpyxl`),
plus `tcwindprofile` ≥ 2.2.0 for the modeled wind (`pip install --upgrade tcwindprofile`). Without it, or with an older
release, the stage is skipped and every storm keeps its last modeled values (`keep_model()` in full builds, `carry_over()`
with `--recent`).
Downloads are cached in `.impacts_cache/` (git-ignored; ~1.3 GB, mostly PRISM). First run ~10 min, then ~3 min.
`--only helene-2024 …` rebuilds selected storms; `--skip-rain` skips PRISM. Rebuilt automatically on the 3rd of each month by `.github/workflows/refresh-impacts.yml` (download cache kept between runs; commits only if storm data changed); run it by hand from the Actions tab after a big storm.

**Quick updates for recent storms (`--recent [DAYS]`, default 30).** The 6-hourly `refresh-data.yml` job, right after
it refreshes IBTrACS and merges NHC's operational track, runs `build_impacts.py --recent 30` whenever an Atlantic or
East-Pacific storm has track points in the last 30 days (otherwise the step is skipped). It rebuilds only those storms,
and only the fast parts: wind footprint and counties, landfall, PRISM rain (provisional days re-downloaded at most once
a day, since PRISM revises them) and USGS high-water marks (re-fetched). Storm Events, deaths, damage and power outages
are kept from the last full build. Files are rewritten only if their content changed. Its small download cache
(`impacts-quick-*`, PRISM days from the last 60 days) is separate from the monthly one. The step is `continue-on-error`,
so it can never block the track refresh.

**Landfall for recent storms.** Official landfall comes from HURDAT `L` records, which NHC adds only with its
post-season best track. For a storm with no `L` records and track within the last 365 days, landfall is estimated where
the center moves from water (IBTrACS distance-to-land > 0, or an operational point) onto a U.S. county, by bisecting the
track segment; intensity is interpolated. Stored with `"est": 1`. Storms whose track ends within the last 180 days are
flagged `"prelim": 1`, and the page shows a "Preliminary" note under the landfall sentence.
| Layer | Source | How it's tied to the storm |
|---|---|---|
| Wind | IBTrACS radii in `data/basin_{NA,EP}.json` | port of the viewer's `footprint()`/`swathPolys()` in shapely; county = any part inside (fractions stored) |
| Rain | PRISM daily 4-km ppt (services.nacse.org) | each PRISM day (24 h ending 12 UTC) counts only cells within 500 km of the center from 6 h before to 30 h after that day (captures rain ahead of the storm, excludes unrelated systems). Lower 48 only |
| Storm surge / inland flooding | USGS STN high-water marks (`FilteredHWMs.json?Event=`) | STN hurricane events matched by "YYYY Name". Split by USGS `hwm_environment`: **surge** = coastal marks, per-county max water level (ft above NAVD88, surge + tide) from still-water marks (wave-affected `stillwater=0` marks only if a county has nothing else); coastal marks are treated as inland if water > `SURGE_MAX_FT` = 32 ft (e.g. Harvey's Houston reservoir marks) or if a still-water mark stood on ground > `SURGE_GROUND_MAX_FT` = 20 ft (elev − height above ground; e.g. Harvey's Austwell marks). **Inland flooding** = riverine marks, per-county max height above ground (>40 ft dropped). Peak observed surge per landfall (★) from Klotzbach et al. 2026. Known: Harvey still has coastal-labeled rain-flood marks with no height above ground, so its county surge levels (15–20 ft) exceed its 9.5 ft observed peak. |
| Deaths, injuries, damage, tornadoes | NCEI Storm Events details files | (a) tropical-storm/hurricane/TD/storm-surge reports within 24 h of the U.S. period and 400 km of the track, or (b) any report whose narrative names the storm in a tropical context, within −48 h/+120 h and 1200 km. One storm per report (name match wins, then distance). Zone reports → counties via NWS zone–county correlation (`bp16ap26.dbx`, name fallback), split evenly. Puerto Rico's pre-2023 zones don't map, so PR reports count in totals but not on the map |
| Direct deaths by cause/state | Muller et al. (2026) GitHub dataset | by ATCF id; lower 48, Atlantic only |
| Normalized damage | Mooney et al. (2026), *Earth and Space Science*, doi:10.1029/2025EA004869; data Zenodo 19175457 (CC BY 4.0), copied to `impacts/sources/mooney2026/` (see SOURCE.md) | 201 CONUS hurricanes + tropical storms 1900–2023, 2023 USD, housing-unit method (MMH23; MMP23 population method also stored). Matched by ATCF id, checked against the name (their file lists Idalia 2023 under Harold's AL092023), else name + year; per-state parts LF/DIL/ID shown as landfall / inland / no landfall. Storms after 2023 fall back to the Klotzbach et al. (2026) table (same MMH method, 2024 USD). `impacts/sources/mooney2026/apply_to_built_data.py` adds it to built data without a rebuild |
| Peak surge per landfall | Klotzbach et al. (2026) supp. table | by ATCF id; CONUS hurricane landfalls |
| Power outages | DOE/ORNL EAGLE-I (Figshare 24237376, CC BY 4.0): county customers out every 15 min, Nov 2014–2025 (~13 GB raw; the 2023 file names the column `sum`) | each year is streamed once and cut to its storms' windows ([U.S. arrival − 4 d, departure + 12 d]); the raw file is then deleted (set `KEEP_EAGLEI_RAW=1` to keep it) and only the small extract cached. Per county: gaps ≤ 2 h forward-filled (a missing report isn't a restoration), 75-min running median (single-report spikes), routine pre-storm outages (median of days −4…−1) subtracted, capped at EAGLE-I's modeled customer count. Counted if the peak falls between 12 h before U.S. arrival and 2 d after departure, is ≥ 100 customers and ≥ 1 %, in a county the storm touched (wind, ≥ 1 in rain, Storm Events or high-water marks). Stored: peak, % of customers, customer-hours, hours until back under 10 % of peak; plus an hourly storm-wide total. Checks: Irma 7.1 M peak, Milton 3.2 M, Ian 2.5 M, Ida 1.1 M, Beryl 2.7 M. Coverage gaps: Puerto Rico in early years, parts of coastal Texas in 2017 (Harvey undercounted); nothing before 2015 or for the current year until EAGLE-I publishes it |
| Modeled wind | `windmodel.py` on top of `tcwindprofile` (PyPI), driven by the same best track | see *Modeled wind* below |
| Population | `geo/county_pop.json` (Census V2024) | counties in the 34-kt area |

## Hart phase space (RAB) (`cps.js`, `data/cps_<basin>.json`, `build_cps.py`)

Hart (2003) cyclone phase space for ~7,500 storms, 1940–2025 (88–97% of tropical-storm-strength storms
per basin; lower before 1979). Labelled "Hart phase space (RAB)": people know Hart's diagrams, and
"RAB" makes clear these are RABTracks/ERA5 values, not Bob Hart's own analyses. Opened from the
"diagram" link in a track point's pop-up (the earlier link under the storm title was removed). The pop-up lists, at the bottom under ATCF ID, the phase type
plus that time's B, −VTL and −VTU (one row each). The window has Hart's two diagrams
(B vs −VTL; −VTU vs −VTL), a phase timeline and extratropical-transition times; clicking a point selects
that time on the map (and vice versa, via the `tcv:select` event). On wide screens (≥ 1100 px) the
window is docked top-left without a backdrop so the map and point pop-up stay visible.

- **Source:** [RABTracks](https://github.com/Huracan-project/RABTracks) (Bourdin et al., ESSD preprint
  essd-2026-403; GPL-3.0; corresponding author Stella Bourdin), source `TRACK-ERA5` — ERA5 tracks
  matched to IBTrACS SIDs with B, VTL, VTU computed along them. RABTracks' VTL/VTU are already
  warm-core-positive (Hart's −VTL/−VTU); B is hemisphere-adjusted.
- **Processing (`build_cps.py`):** centred 24-h running means (`*_roll`; raw values at the two track
  ends, flagged and drawn hollow); clipped to the IBTrACS lifetime; points where the ERA5 centre is
  > 400 km from the (time-interpolated) IBTrACS position are dropped (~5% of points; the ERA5 track
  sometimes follows another system); values kept to 0.1 m so near-zero thermal winds keep their sign;
  storms whose provisional IBTrACS SID changed (2025 WP/NI, some 1970s) are re-keyed by name + start date.
- **Phase types** (`cps.js`, Hart's thresholds): asymmetric if B ≥ 10 m; warm core if −VTL > 0; deep if
  −VTU > 0 too → symmetric deep / shallow warm core, asymmetric warm core (hybrid), asymmetric cold core
  (extratropical), symmetric cold core. When ERA5 says cold core but IBTrACS has a hurricane (TS
  nature, ≥ 64 kt) the label is greyed with "ERA5 likely misses this hurricane's warm core" (3–11% of
  hurricane points, by basin).
- **Extratropical transition** = RABTracks' own `ET` flag (onset: last symmetric, intensifying warm
  core with |B| < 15 m; complete: first asymmetric cold core), kept when that time is within the shown
  period. (An earlier "first B ≥ 10 m" rule gave false early ETs — e.g. Igor 2010 — so don't go back.)
- **Static dataset:** the refresh jobs don't touch it; storms after 2025 have no link. Rebuild when
  RABTracks is updated: `python3 build_cps.py --cache ~/work/rabc` (needs numpy + netCDF4; fetches each
  basin's 15–50 MB zip entry with 16 parallel HTTP range requests — the server is slow per connection —
  and caches downloads and per-basin conversions so the run can be split: e.g. run with `NA`, then `EP NI SA`,
  `SI SP`, `WP`, then once with no basins to write all files).
- Bob Hart's own archive is linked generically from the window's note. (Storm-specific links were tried
  and dropped: his archive is a curated set ending in 2021, so most storms had no link.)
- Hooks it uses in `index.html`: `TCV.select(i)`, `TCV.popupRows(d)` (table rows), events `tcv:storm` / `tcv:select`.

## Basemap
Esri **`World_Dark_Gray_Base`** canvas tiles (key-free), attribution to Esri. CARTO's key-free dark
tiles now stamp "API key required" across every tile, which is why this was swapped. **Esri tile
URLs are `{z}/{y}/{x}` (row before column)** — using `{z}/{x}/{y}` silently serves scrambled tiles.

## Feedback pop-up (`feedback.js`)
"Send feedback" links (`data-feedback` or `href="#feedback"`) on the track explorer and impacts page open a small
dialog (type: error / suggestion / question / other, message, optional name and email, plus the page URL, window size
and browser sent automatically). It posts to a Google Form owned by Dan ("Site feedback: extremewx.org & tcviewer.org",
in drchavas@gmail.com's Drive); responses land in the form's Responses tab, not an inbox. Honeypot field for bots. The
form's `entry.*` ids are hard-coded in `feedback.js`; if a question in the form is ever deleted and re-created, update
them. The same file is copied to extremewx.org (`assets/feedback.js`) and used on its pages.

## Deploy & hosting
Publish with **`../deploy_tcviewer.sh`** (in `Personal Website/`, sibling of the Purdue
`deploy.sh`/`publish.sh`): it git-adds, commits (auto message from the diff via the Claude CLI) and
pushes this repo; `--data` first runs `process_storms.py --update`. GitHub Pages redeploys on push.
DNS is **Cloudflare DNS-only (gray cloud), not proxied** — A `@` → the four GitHub Pages IPs
(185.199.108–111.153) and `www` CNAME → `drchavas.github.io`; custom domain + Enforce HTTPS in the
repo's Pages settings. Cloudflare never caches, so the only wait after a push is the Pages build.

## SEO / discoverability
Public and indexable (no `noindex`). `index.html` carries a keyword-rich title/description,
`robots` (index,follow), `canonical`, Open Graph / Twitter tags and **JSON-LD** (a `WebApplication`
plus the IBTrACS `Dataset`, attributed to Dan Chavas). `robots.txt` and `sitemap.xml` sit at the
repo root.

The header meta line shows a **"Data last updated"** stamp (from `meta.built` in `index.json`) and a
credit to Michael Fischer's **tcatlas.org** for radar/satellite storm visualization.
