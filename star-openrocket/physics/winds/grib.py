"""Pressure-level GRIB to a wind profile at one point. Shared by HRRR and
ERA5. eccodes is imported lazily (requirements-wind.txt).

**HRRR winds are grid-relative.** On its Lambert conformal grid the u/v
components are along the grid's x/y, not east/north (`uvRelativeToGrid` = 1),
and at FAR the grid's "north" is 12.6 degrees off true north. `grid_to_earth`
rotates them; skipping it turns every bearing in the dispersion by that much.
ERA5's regular lat/lon grid is already earth-relative.
"""

from __future__ import annotations

import math

G0 = 9.80665


def grid_to_earth(u, v, lon, lov_deg, latin1_deg):
    """Rotate grid-relative (u, v) on a tangent Lambert conformal grid to
    (east, north). angle = sin(latin1) * (lon - LoV); NCEP's convention."""
    dlon = ((lon - lov_deg + 180.0) % 360.0) - 180.0
    a = math.sin(math.radians(latin1_deg)) * math.radians(dlon)
    return (math.cos(a) * u + math.sin(a) * v,
            -math.sin(a) * u + math.cos(a) * v)


def decode_messages(blobs, lat, lon):
    """{pressure_hPa: {"u","v","gh"}} at the grid point nearest (lat, lon).

    `blobs` is an iterable of GRIB messages (bytes) or one bytes object
    holding several. u/v come back earth-relative. Geopotential (ERA5 "z",
    m^2/s^2) is converted to geopotential height.
    """
    import eccodes

    if isinstance(blobs, (bytes, bytearray)):
        blobs = _split(bytes(blobs))
    out = {}
    for b in blobs:
        h = eccodes.codes_new_from_message(b)
        try:
            name = eccodes.codes_get(h, "shortName")
            level = float(eccodes.codes_get(h, "level"))
            near = eccodes.codes_grib_find_nearest(h, lat, lon)[0]
            val = float(near["value"])
            rec = out.setdefault(level, {})
            if name == "z":
                rec["gh"] = val / G0
            elif name in ("gh", "u", "v"):
                rec[name] = val
            if name in ("u", "v") and eccodes.codes_get(h, "uvRelativeToGrid") == 1:
                rec["_rel"] = (eccodes.codes_get(h, "LoVInDegrees"),
                               eccodes.codes_get(h, "Latin1InDegrees"))
        finally:
            eccodes.codes_release(h)
    for level, rec in out.items():
        if "_rel" in rec and "u" in rec and "v" in rec:
            lov, latin1 = rec.pop("_rel")
            rec["u"], rec["v"] = grid_to_earth(rec["u"], rec["v"], lon, lov, latin1)
        rec.pop("_rel", None)
    return out


def _split(data):
    """Split concatenated GRIB messages by their own length fields.

    Not eccodes' file reader: that needs a real file descriptor and refuses a
    BytesIO. GRIB2 carries the total length in octets 9-16 of section 0,
    GRIB1 in octets 5-7.
    """
    msgs, i = [], 0
    while True:
        i = data.find(b"GRIB", i)
        if i < 0 or i + 16 > len(data):
            break
        edition = data[i + 7]
        if edition == 2:
            n = int.from_bytes(data[i + 8:i + 16], "big")
        elif edition == 1:
            n = int.from_bytes(data[i + 4:i + 7], "big")
        else:
            raise ValueError("GRIB edition %d at byte %d" % (edition, i))
        if n < 16 or i + n > len(data) or data[i + n - 4:i + n] != b"7777":
            raise ValueError("truncated or corrupt GRIB message at byte %d" % i)
        msgs.append(data[i:i + n])
        i += n
    return msgs


def profile_from_levels(levels, site_elev, min_above=-25.0):
    """Sorted (heights_msl, u, v), dropping levels under the terrain -- a
    1000 hPa surface at FAR (930 hPa ground) is extrapolated, not air."""
    rows = sorted((r["gh"], r["u"], r["v"]) for r in levels.values()
                  if {"gh", "u", "v"} <= r.keys() and r["gh"] >= site_elev + min_above)
    return [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows]


def isa_pressure_hpa(h_msl):
    return 1013.25 * (1.0 - 2.25577e-5 * h_msl) ** 5.25588
