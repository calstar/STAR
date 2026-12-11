#!/usr/bin/env python3
"""Rebuild physics/data/far_imagery/: satellite imagery around the FAR pad,
resampled onto the dispersion's local east/north metre grid.

    python3 tools/far-imagery/build.py [--cache DIR] [--quality 60]

Downloads USGS The National Map "USGSImageryOnly" web-mercator tiles (USDA
NAIP orthoimagery; public domain), mosaics them, and resamples each layer
pixel by pixel: grid centre (x, y) m -> stats.to_latlon -> web-mercator pixel
-> bilinear sample. The output is a plain north-up JPEG whose edges are the
manifest's metre bounds, so a reader places it with no projection maths (see
physics/dispersion/imagery.py for the pixel convention).

Tiles are cached in --cache (default: a temp dir) so a re-run with other
quality settings does not refetch. Run from anywhere; it finds the app root
from its own path.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
from scipy.ndimage import map_coordinates  # noqa: E402

from physics.dispersion import imagery as IM  # noqa: E402
from physics.site import FAR_LAT, FAR_LON, FAR_NAME  # noqa: E402

SERVICE = "https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer"
TILE_URL = SERVICE + "/tile/{z}/{y}/{x}"

#: (name, half-extent m, metres per pixel). Finest first. Sized so the pair is
#: about 2 MB at quality 60: the outer layer frames any plausible dispersion
#: (a ballistic or single-drogue case reaches ~20 km), the inner one the usual
#: nominal cloud at a scale where roads and washes read.
LAYERS = [("inner", 8000.0, 10.0), ("outer", 30000.0, 40.0)]


def zoom_for(px_m, lat):
    """The coarsest zoom whose pixels are no larger than px_m on the ground."""
    z = 0
    while IM.merc_m_per_px(lat, z) > px_m:
        z += 1
    return z


def fetch(z, x, y, cache):
    path = os.path.join(cache, "%d_%d_%d.jpg" % (z, y, x))
    if not os.path.exists(path):
        req = urllib.request.Request(TILE_URL.format(z=z, y=y, x=x),
                                     headers={"User-Agent": "far-imagery-builder/1"})
        for attempt in range(4):
            try:
                data = urllib.request.urlopen(req, timeout=60).read()
                break
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(2 * (attempt + 1))
        with open(path, "wb") as f:
            f.write(data)
    with open(path, "rb") as f:
        return Image.open(io.BytesIO(f.read())).convert("RGB")


def build_layer(name, half, px_m, cache, quality, out_dir):
    n = int(round(2 * half / px_m))
    grid = {"x0": -half, "y1": half, "px_m": px_m, "width": n, "height": n}
    lat, lon = IM.grid_latlon(grid, FAR_LAT, FAR_LON)     # row 0 = north edge
    z = zoom_for(px_m, FAR_LAT)
    gx, gy = IM.merc_px(lat, lon, z)
    tx0, tx1 = int(gx.min() // IM.TILE), int(gx.max() // IM.TILE)
    ty0, ty1 = int(gy.min() // IM.TILE), int(gy.max() // IM.TILE)
    print("%s: %d px at %g m, zoom %d, tiles x %d-%d y %d-%d (%d)"
          % (name, n, px_m, z, tx0, tx1, ty0, ty1, (tx1 - tx0 + 1) * (ty1 - ty0 + 1)))
    mosaic = Image.new("RGB", ((tx1 - tx0 + 1) * IM.TILE, (ty1 - ty0 + 1) * IM.TILE))
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            mosaic.paste(fetch(z, tx, ty, cache), ((tx - tx0) * IM.TILE, (ty - ty0) * IM.TILE))
    M = np.asarray(mosaic, float)
    # A mosaic pixel u has its centre at global u + 0.5: sample at g - origin - 0.5.
    rows = gy - ty0 * IM.TILE - 0.5
    cols = gx - tx0 * IM.TILE - 0.5
    out = np.stack([map_coordinates(M[:, :, c], [rows, cols], order=1, mode="nearest")
                    for c in range(3)], axis=-1)
    img = Image.fromarray(np.clip(out + 0.5, 0, 255).astype(np.uint8))
    fname = "%s.jpg" % name
    img.save(os.path.join(out_dir, fname), quality=quality, optimize=True, progressive=True)
    return {"name": name, "file": fname, "x0": -half, "x1": half, "y0": -half, "y1": half,
            "px_m": px_m, "width": n, "height": n, "source_zoom": z,
            "source_m_per_px": round(IM.merc_m_per_px(FAR_LAT, z), 3),
            "bytes": os.path.getsize(os.path.join(out_dir, fname))}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cache", default=os.path.join(tempfile.gettempdir(), "far-imagery-tiles"))
    ap.add_argument("--out", default=IM.IMAGERY_DIR)
    ap.add_argument("--quality", type=int, default=60)
    a = ap.parse_args()
    os.makedirs(a.cache, exist_ok=True)
    os.makedirs(a.out, exist_ok=True)
    try:
        with urllib.request.urlopen(SERVICE + "?f=json", timeout=60) as f:
            credit = json.load(f).get("copyrightText", "")
    except OSError:
        credit = ""
    layers = [build_layer(nm, h, p, a.cache, a.quality, a.out) for nm, h, p in LAYERS]
    man = {
        "site": {"name": FAR_NAME, "lat": FAR_LAT, "lon": FAR_LON},
        "frame": "local east/north tangent plane at the pad (physics/dispersion/stats.py "
                 "to_latlon), metres; north up; bounds are pixel edges",
        "attribution": IM.ATTRIBUTION,
        "source": "USGS The National Map, USGSImageryOnly (USDA NAIP orthoimagery). "
                  "Public domain (US Government work).",
        "service": SERVICE,
        "service_credit": credit,
        "fetched": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "builder": "tools/far-imagery/build.py",
        "jpeg_quality": a.quality,
        "layers": layers,
    }
    with open(os.path.join(a.out, "manifest.json"), "w") as f:
        json.dump(man, f, indent=1)
        f.write("\n")
    for L in layers:
        print("%s.jpg %.0f kB" % (L["name"], L["bytes"] / 1024))


if __name__ == "__main__":
    main()
