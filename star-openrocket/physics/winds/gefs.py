"""NOAA GEFS ensemble forecast at the pad: one wind profile per member.

    s3://noaa-gefs-pds/gefs.YYYYMMDD/HH/atmos/pgrb2ap5/gep07.tHHz.pgrb2a.0p50.f072
                                         .../pgrb2bp5/gep07.tHHz.pgrb2b.0p50.f072

For a launch inside the forecast range (16 days; 35 days off a 00Z cycle).
GEFS v12 runs four cycles a day (00/06/12/18Z) of 31 members: the control
`gec00` and the perturbed `gep01`..`gep30`. Each member becomes one
`WindSource`, so a Monte Carlo that draws a member per sample carries the
ensemble's spread -- the forecast's own uncertainty -- into the landing area.

What is read (checked against the bucket's listing and .idx files, 2026-12-11):

* forecast hours 0..240 every 3 h, then every 6 h to 384 (to 840 on 00Z);
* pgrb2a (0.5 deg): HGT/UGRD/VGRD at 1000 925 850 700 500 300 250 200 ... hPa
  (400 hPa has UGRD/VGRD but no HGT), and UGRD/VGRD at 10 m above ground;
* pgrb2b (0.5 deg): the levels between -- 975 950 900 800 750 650 600 550
  450 400(HGT) 350 hPa. Read by default; without it the profile from the
  FAR pad (~935 hPa) to 300 hPa has 4-5 levels instead of 13.

Only the messages needed are fetched, by byte range from each file's `.idx`
(adjacent records merged into one request). One message is ~250 kB (a whole
global 0.5-degree field), so a member at one forecast hour is ~4 MB from the
a-file and ~8 MB from the b-file; the dataset is ~0.4-0.8 GB for 31 members
at two hours. Fetches cache for good (published forecasts never change).

Heights are HGT, *geopotential* metres, used as metres MSL. Below 15 km the
two differ by under 0.3 % (h = R z / (R - z) with the latitude's g), i.e.
<30 m at 10 km -- well under the 0.5-degree model's own vertical error.

The grid is regular lat/lon, so u/v are already earth-relative (east, north);
the decoder refuses a message flagged grid-relative rather than guessing.
The point is the nearest 0.5-degree grid node, up to ~35 km from the pad;
its distance is in every source string. The 10 m wind is 10 m above the
*model* terrain at that node, which is placed at the site's elevation + 10 m.
"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from physics.dispersion.spec import WindSource
from physics.site import FAR_ELEV_M, FAR_LAT, FAR_LON
from physics.winds._http import get
from physics.winds.grib import _split, isa_pressure_hpa

BASE = "https://noaa-gefs-pds.s3.amazonaws.com"
# First GEFS v12 cycle in this layout (gefs.YYYYMMDD/HH/atmos/pgrb2ap5/) on the
# bucket; earlier days use the v11 layout (gefs.YYYYMMDD/HH/pgrb2a/) which
# this module does not read. Checked against the listing 2026-12-11.
ARCHIVE_START = datetime(2020, 9, 23, 0, tzinfo=timezone.utc)
MEMBERS = ("gec00",) + tuple("gep%02d" % i for i in range(1, 31))
FIELDS = ("HGT", "UGRD", "VGRD")
SURFACE = "10 m above ground"
CYCLE_H = 6
EARTH_R_KM = 6371.0088          # IUGG mean radius


# ---------------------------------------------------------------- times ----

def fhours(cycle_hour):
    """The forecast hours GEFS v12 writes to pgrb2ap5 for a cycle hour:
    3-hourly to 240, 6-hourly to 384 (00Z continues 6-hourly to 840)."""
    last = 840 if cycle_hour == 0 else 384
    return list(range(0, 241, 3)) + list(range(246, last + 1, 6))


def bracket(lead_h, cycle_hour, mode="linear"):
    """[(fhour, weight)] for a lead time in hours. On a written hour, or
    mode "nearest", one hour with weight 1; otherwise the two either side
    with linear weights. Raises past the cycle's last hour."""
    hs = fhours(cycle_hour)
    if lead_h < 0 or lead_h > hs[-1] + 1e-9:
        raise ValueError("lead %.2f h is outside GEFS f000..f%03d" % (lead_h, hs[-1]))
    for i, h in enumerate(hs):
        if abs(lead_h - h) < 1e-6:
            return [(h, 1.0)]
        if h > lead_h:
            h0, h1 = hs[i - 1], h
            w1 = (lead_h - h0) / (h1 - h0)
            if mode == "nearest":
                return [(h1, 1.0)] if w1 >= 0.5 else [(h0, 1.0)]
            return [(h0, 1.0 - w1), (h1, w1)]
    raise AssertionError("unreachable")


def _floor_cycle(t):
    t = t.astimezone(timezone.utc)
    return t.replace(hour=t.hour - t.hour % CYCLE_H, minute=0, second=0, microsecond=0)


def choose_cycle(valid_utc, now=None, available=None, mode="linear", search=12):
    """(cycle, [(fhour, weight)]) for the latest cycle that is out, is not
    after `valid_utc`, and reaches it.

    `available(cycle, [fhour, ...]) -> bool` says whether a cycle's files
    are on the bucket yet (a cycle is published over ~5 h, hour by hour);
    the default probes the .idx of the first and last member. Up to `search`
    cycles back are tried. `now` is injectable for tests.
    """
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    valid_utc = valid_utc.astimezone(timezone.utc)
    if valid_utc < ARCHIVE_START:
        raise ValueError("GEFS v12 archive on %s starts %s; %s is before it"
                         % (BASE, ARCHIVE_START.strftime("%Y-%m-%d %HZ"), valid_utc))
    latest = _floor_cycle(now)
    recent = [latest - timedelta(hours=CYCLE_H * k) for k in range(4)]
    reach = max(c + timedelta(hours=fhours(c.hour)[-1]) for c in recent)
    if valid_utc > reach:
        raise ValueError("%s is beyond GEFS's forecast range: the latest cycles reach %s "
                         "(f384, f840 off 00Z)" % (valid_utc.strftime("%Y-%m-%d %H:%MZ"),
                                                   reach.strftime("%Y-%m-%d %HZ")))
    available = available or _probe
    c = min(latest, _floor_cycle(valid_utc))
    tried = []
    for _ in range(search):
        lead = (valid_utc - c).total_seconds() / 3600.0
        if lead <= fhours(c.hour)[-1]:
            br = bracket(lead, c.hour, mode)
            if available(c, [h for h, _ in br]):
                return c, br
            tried.append("%s not (fully) published" % c.strftime("%Y-%m-%d %HZ"))
        else:
            tried.append("%s ends at f%03d" % (c.strftime("%Y-%m-%d %HZ"), fhours(c.hour)[-1]))
        c -= timedelta(hours=CYCLE_H)
    raise ValueError("no GEFS cycle on %s reaches %s: %s"
                     % (BASE, valid_utc.strftime("%Y-%m-%d %H:%MZ"), "; ".join(tried)))


# ------------------------------------------------------------------ urls ---

def url(cycle, member, fhour, part="a"):
    return "%s/gefs.%s/%02d/atmos/pgrb2%sp5/%s.t%02dz.pgrb2%s.0p50.f%03d" % (
        BASE, cycle.strftime("%Y%m%d"), cycle.hour, part, member, cycle.hour, part, fhour)


def _probe(cycle, hours):
    try:
        for m in (MEMBERS[0], MEMBERS[-1]):
            for h in hours:
                get(url(cycle, m, h) + ".idx", timeout=30, retries=1)
        return True
    except Exception:  # noqa: BLE001 -- 404 (not out yet) or unreachable: try the cycle before
        return False


# ------------------------------------------------------------------- idx ---

def parse_idx(text):
    """[(field, level, start, end)] for every record. `level` is the idx's
    level text ("850 mb", "10 m above ground"); `end` is inclusive, None for
    the last record (read to the end of the file)."""
    rows = [l.split(":") for l in text.splitlines() if l.strip()]
    out = []
    for i, r in enumerate(rows):
        if len(r) < 5:
            continue
        end = int(rows[i + 1][1]) - 1 if i + 1 < len(rows) else None
        out.append((r[3], r[4], int(r[1]), end))
    return out


def _hpa(level):
    if not level.endswith(" mb"):
        return None
    try:
        return float(level[:-3])
    except ValueError:      # layers such as "180-0 mb above ground"
        return None


def select(records, p_top):
    """The HGT/UGRD/VGRD records on isobaric levels at or below `p_top` hPa
    (pressure >= p_top), the 10 m UGRD/VGRD, and the model's surface
    pressure (PRES, a-file) and terrain height (HGT, b-file) -- whichever
    of those the file holds."""
    out = []
    for r in records:
        f, lv = r[0], r[1]
        p = _hpa(lv)
        if f in FIELDS and p is not None and p >= p_top:
            out.append(r)
        elif (f in ("UGRD", "VGRD") and lv == SURFACE) or (f, lv) in (("PRES", "surface"),
                                                                      ("HGT", "surface")):
            out.append(r)
    return out


def merge_ranges(records, max_gap=0):
    """[(start, end)] byte ranges covering `records`, adjacent ones merged
    (gap <= max_gap bytes). `end` None means to the end of the file."""
    spans = sorted((r[2], r[3]) for r in records)
    out = []
    for a, b in spans:
        if out and out[-1][1] is not None and a <= out[-1][1] + 1 + max_gap:
            out[-1] = (out[-1][0], None if b is None else max(b, out[-1][1]))
        else:
            out.append((a, b))
    return out


# ---------------------------------------------------------------- decode ---

def decode_point(blobs, lat, lon):
    """Decode GRIB messages at the grid node nearest (lat, lon).

    Returns (levels, surface, node): levels {hPa: {"gh","u","v"}} (any
    subset), surface {"u","v"} from the 10 m wind plus "sp" (model surface
    pressure, Pa) and "orog" (model terrain, m) when present, node (lat,
    lon, km). Any other message is skipped.
    """
    import eccodes

    if isinstance(blobs, (bytes, bytearray)):
        blobs = [bytes(blobs)]
    levels, surface, node = {}, {}, None
    for blob in blobs:
        for msg in _split(bytes(blob)):
            h = eccodes.codes_new_from_message(msg)
            try:
                name = eccodes.codes_get(h, "shortName")
                tol = eccodes.codes_get(h, "typeOfLevel")
                level = float(eccodes.codes_get(h, "level"))
                if tol == "isobaricInhPa" and name in ("gh", "u", "v"):
                    rec = levels.setdefault(level, {})
                elif (tol == "heightAboveGround" and level == 10
                      and name in ("10u", "10v", "u", "v")):
                    rec, name = surface, name[-1]
                elif tol == "surface" and name in ("sp", "orog"):
                    rec = surface
                else:
                    continue
                if name in ("u", "v") and eccodes.codes_get(h, "uvRelativeToGrid") == 1:
                    raise ValueError("GEFS message flagged grid-relative winds; "
                                     "this reader assumes a regular lat/lon grid")
                near = eccodes.codes_grib_find_nearest(h, lat, lon)[0]
                rec[name] = float(near["value"])
                node = (float(near["lat"]), float(near["lon"]), float(near["distance"]))
            finally:
                eccodes.codes_release(h)
    return levels, surface, node


# ---------------------------------------------------------------- profile --

def blend(frames):
    """Time-interpolate [(weight, levels, surface)] at fixed pressure levels.
    Only levels with gh, u and v at every hour survive."""
    common = None
    for _, lv, _ in frames:
        ok = {p for p, r in lv.items() if {"gh", "u", "v"} <= r.keys()}
        common = ok if common is None else common & ok
    levels = {p: {k: sum(w * lv[p][k] for w, lv, _ in frames) for k in ("gh", "u", "v")}
              for p in common or ()}
    surface = {}
    for keys in (("u", "v"), ("sp",), ("orog",)):
        if all(set(keys) <= s.keys() for _, _, s in frames):
            surface.update({k: sum(w * s[k] for w, _, s in frames) for k in keys})
    return levels, surface


def profile(levels, surface, site_elev):
    """(heights_msl, u, v, hPa) sorted by height.

    Two kinds of level are under the ground and dropped: those at a pressure
    above the model's surface pressure at the node ("sp"; the model fills
    them by extrapolation -- at FAR's node the 950-1000 hPa winds are copies
    of the lowest model level), and those at or below the site's
    elevation + 10 m. The 10 m wind, when given, is the first point, at
    site_elev + 10."""
    floor = site_elev + 10.0
    sp = surface.get("sp")
    rows = sorted((r["gh"], r["u"], r["v"], p) for p, r in levels.items()
                  if r["gh"] > floor and (sp is None or p * 100.0 <= sp))
    h, u, v, p = ([x[i] for x in rows] for i in range(4))
    if {"u", "v"} <= surface.keys():
        h, u, v, p = [floor] + h, [surface["u"]] + u, [surface["v"]] + v, [None] + p
    return h, u, v, p


def member_source(member, cycle, br, levels, surface, node, site_elev, valid_utc):
    """One member's WindSource from its (already time-blended) levels."""
    h, u, v, p = profile(levels, surface, site_elev)
    if len(h) < 3:
        raise ValueError("GEFS %s: fewer than 3 points above ground" % member)
    hrs = "-".join("f%03d" % fh for fh, _ in br)
    how = ("f%03d" % br[0][0] if len(br) == 1 else
           "linear in time between %s (weights %s)"
           % (" and ".join("f%03d" % fh for fh, _ in br), "/".join("%.3f" % w for _, w in br)))
    nlat, nlon, dkm = node
    ground = "".join([
        "; model surface %.1f hPa" % (surface["sp"] / 100.0) if "sp" in surface else "",
        ", model terrain %.0f m (site %.0f m)" % (surface["orog"], site_elev)
        if "orog" in surface else ""])
    src = ("NOAA GEFS v12 %s, cycle %s, %s; %s/gefs.%s/%02d/atmos/pgrb2{a,b}p5; nearest "
           "0.5-degree node %.2fN %.2fE, %.1f km from the pad; %d isobaric levels "
           "(%s hPa) above the model ground%s, HGT geopotential m taken as MSL m%s"
           % (member, cycle.strftime("%Y-%m-%d %HZ"), how, BASE, cycle.strftime("%Y%m%d"),
              cycle.hour, nlat, nlon, dkm, len([x for x in p if x is not None]),
              ",".join("%g" % x for x in p if x is not None), ground,
              "; 10 m wind (above model terrain) placed at site elevation + 10 m"
              if {"u", "v"} <= surface.keys() else "; no 10 m wind"))
    return WindSource(label="GEFS %s %s %s" % (member, cycle.strftime("%Y-%m-%d %HZ"), hrs),
                      source=src, time_utc=valid_utc, heights_msl=h, u=u, v=v, weight=1.0)


# ----------------------------------------------------------------- fetch ---

def _fetch_file(cycle, member, fh, part, p_top, timeout, max_gap=0):
    """(blobs, n_requests) for one member/hour/file: one .idx GET, then the
    merged byte ranges. Not cached: the bytes are ~250 kB of a global field per
    message, a new cycle every 6 h, and only one grid point of them is ever
    read -- `_point` caches that instead."""
    base = url(cycle, member, fh, part)
    recs = select(parse_idx(get(base + ".idx", timeout=timeout, cache=False).decode()), p_top)
    blobs = [get(base, headers={"Range": "bytes=%d-%s" % (a, "" if b is None else b)},
                 timeout=timeout, cache=False)
             for a, b in merge_ranges(recs, max_gap)]
    return blobs, 1 + len(blobs)


#: Where decoded points are kept. None: physics.winds.CACHE/gefs-points. Tests
#: point it at a temporary folder, so a fake bucket never lands in the real cache
#: under a real file's name.
POINT_CACHE = None


def point_cache_dir():
    import os

    from physics.winds import CACHE
    return POINT_CACHE or os.path.join(CACHE, "gefs-points")


def _point(cycle, member, fh, part, p_top, lat, lon, timeout, max_gap=0):
    """decode_point of one member/hour/file, cached as a few hundred bytes of
    JSON per (file, point, p_top): a published forecast file never changes, so
    a repeat fetch costs no network, and the cache stays small on a server."""
    import hashlib
    import json
    import os

    key = hashlib.sha256(("%s|%.4f|%.4f|%g" % (url(cycle, member, fh, part), lat, lon, p_top))
                         .encode()).hexdigest()
    path = os.path.join(point_cache_dir(), key[:2], key + ".json")
    if os.path.exists(path):
        with open(path) as f:
            c = json.load(f)
        return ({float(p): r for p, r in c["levels"].items()}, c["surface"],
                tuple(c["node"]) if c["node"] else None, 0)
    blobs, n = _fetch_file(cycle, member, fh, part, p_top, timeout, max_gap)
    lv, sfc, nd = decode_point(blobs, lat, lon)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".part", "w") as f:
        json.dump({"levels": {repr(float(p)): r for p, r in lv.items()}, "surface": sfc,
                   "node": list(nd) if nd else None}, f)
    os.replace(path + ".part", path)
    return lv, sfc, nd, n


def _fetch_member(member, cycle, br, p_top, parts, lat, lon, timeout, max_gap=0):
    frames, node, nreq = [], None, 0
    for fh, w in br:
        lv, sfc = {}, {}
        for part in parts:
            l2, s2, nd, n = _point(cycle, member, fh, part, p_top, lat, lon, timeout, max_gap)
            nreq += n
            for p, r in l2.items():
                lv.setdefault(p, {}).update(r)
            sfc.update(s2)
            node = nd or node
        frames.append((w, lv, sfc))
    return frames, node, nreq


def haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R_KM * math.asin(math.sqrt(a))


def fetch_gefs(valid_utc: datetime, lat=FAR_LAT, lon=FAR_LON, site_elev=FAR_ELEV_M,
               top_msl=12000.0, cycle=None, members=MEMBERS, mode="linear",
               parts=("a", "b"), now=None, workers=8, timeout=60, max_gap=0):
    """The GEFS ensemble's wind profiles at (lat, lon) for `valid_utc`.

    Returns (sources, meta): one WindSource per member that decoded (weight
    1.0 each) and a dict saying what was read. `cycle` (a datetime on 00/06/
    12/18Z) pins the cycle; otherwise the latest published one that reaches
    `valid_utc` is used. `mode` "linear" blends the two bracketing forecast
    hours at fixed pressure levels; "nearest" takes the closer one. `parts`
    ("a",) skips the b-file's intermediate levels (a third of the bytes).
    `max_gap` (bytes) lets one request span unwanted records between wanted
    ones: fewer requests (~35 per member-hour at 0) for more bytes.
    Raises if no member decodes, or the time is outside the archive/range.
    """
    valid_utc = valid_utc.astimezone(timezone.utc)
    if cycle is None:
        cyc, br = choose_cycle(valid_utc, now=now, mode=mode)
    else:
        cyc = cycle.astimezone(timezone.utc)
        if cyc.hour % CYCLE_H or cyc.minute or cyc.second:
            raise ValueError("GEFS cycles are 00/06/12/18Z; got %s" % cyc)
        if cyc < ARCHIVE_START:
            raise ValueError("GEFS v12 archive starts %s" % ARCHIVE_START.date())
        br = bracket((valid_utc - cyc).total_seconds() / 3600.0, cyc.hour, mode)
    p_top = isa_pressure_hpa(top_msl) - 50.0

    def one(m):
        return _fetch_member(m, cyc, br, p_top, parts, lat, lon, timeout, max_gap)

    ok, failed, nreq, node, used = {}, {}, 0, None, set()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {m: pool.submit(one, m) for m in members}
        for m, f in futs.items():
            try:
                frames, nd, n = f.result()
                nreq += n
                node = node or nd
                lv, sfc = blend(frames)
                used.update(x for x in profile(lv, sfc, site_elev)[3] if x is not None)
                ok[m] = member_source(m, cyc, br, lv, sfc, nd, site_elev, valid_utc)
            except Exception as exc:  # noqa: BLE001 -- every member's reason goes in meta
                failed[m] = "%s: %s" % (type(exc).__name__, exc)
    if not ok:
        raise RuntimeError("GEFS %s: no member decoded (%s)"
                           % (cyc.strftime("%Y-%m-%d %HZ"),
                              "; ".join("%s %s" % kv for kv in list(failed.items())[:3])))
    sources = [ok[m] for m in members if m in ok]
    meta = {
        "cycle": cyc.isoformat(),
        "valid_utc": valid_utc.isoformat(),
        "fhours": [fh for fh, _ in br],
        "weights": [w for _, w in br],
        "mode": mode,
        "files": ["pgrb2%sp5" % p for p in parts],
        "p_top_hpa": round(p_top, 1),
        "members_ok": list(m for m in members if m in ok),
        "members_failed": failed,
        "grid_point": {"lat": node[0], "lon": node[1], "distance_km": node[2]} if node else None,
        "levels_hpa": sorted(used, reverse=True),
        "requests": nreq,
    }
    return sources, meta

