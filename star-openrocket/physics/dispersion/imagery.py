"""Satellite imagery under the dispersion map, bundled for the one site we fly.

The launch site is fixed (physics/site.py), so the imagery is too: two north-up
JPEGs already resampled onto the local east/north metre grid the dispersion
works in (`stats.to_latlon`, tangent plane at the pad), plus a manifest giving
each layer's bounds in metres. Nothing here touches the network; the builder,
tools/far-imagery/build.py, is what fetched the tiles once.

Source: USGS The National Map, USGSImageryOnly (USDA NAIP orthoimagery), public
domain. Attribution on every rendering: ``ATTRIBUTION``.

Pixel convention (both the builder and every reader): a layer spans
[x0, x1] x [y0, y1] metres edge to edge; column i, row j has its centre at
x = x0 + (i + 0.5) px_m, y = y1 - (j + 0.5) px_m. Row 0 is the north edge.
"""

from __future__ import annotations

import json
import math
import os
from functools import lru_cache

IMAGERY_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "data", "far_imagery")
MANIFEST = os.path.join(IMAGERY_DIR, "manifest.json")
ATTRIBUTION = "Imagery: USGS The National Map"

#: Web-mercator (EPSG:3857) sphere radius, m; the tile scheme's.
MERC_R = 6378137.0
TILE = 256


@lru_cache(maxsize=1)
def manifest():
    """The manifest, or None when the asset is not present."""
    if not os.path.exists(MANIFEST):
        return None
    with open(MANIFEST) as f:
        return json.load(f)


def layers():
    m = manifest()
    return list(m["layers"]) if m else []


def layer_for(xmin, xmax, ymin, ymax):
    """The finest layer that covers the whole view, else the coarsest (widest)
    one. Layers are listed finest first in the manifest -- but sort anyway."""
    ls = sorted(layers(), key=lambda L: L["px_m"])
    if not ls:
        return None
    for L in ls:
        if L["x0"] <= xmin and xmax <= L["x1"] and L["y0"] <= ymin and ymax <= L["y1"]:
            return L
    return ls[-1]


def pixel_of(layer, x, y):
    """Continuous (column, row) of local point (x east, y north), metres.
    Integer parts index the pixel; the pad is (width/2, height/2) when the
    layer is centred on it."""
    return (x - layer["x0"]) / layer["px_m"], (layer["y1"] - y) / layer["px_m"]


def grid_latlon(layer, lat0, lon0):
    """(lat, lon) arrays, height x width, of every pixel centre of `layer`: what
    the builder samples the tiles at. The one place the convention above meets
    the tangent plane (stats.to_latlon)."""
    import numpy as np
    from physics.dispersion.stats import to_latlon
    cx = layer["x0"] + (np.arange(layer["width"]) + 0.5) * layer["px_m"]
    cy = layer["y1"] - (np.arange(layer["height"]) + 0.5) * layer["px_m"]
    X, Y = np.meshgrid(cx, cy)
    return to_latlon(X, Y, lat0, lon0)


def load(layer):
    """The layer as an HxWx3 uint8 array (needs Pillow)."""
    import numpy as np
    from PIL import Image
    with Image.open(os.path.join(IMAGERY_DIR, layer["file"])) as im:
        return np.asarray(im.convert("RGB"))


# -- web mercator (for the builder, and for tests that check it) ---------------------

def merc_px(lat, lon, z):
    """Global pixel coordinates (continuous, 256-px tiles) at zoom z. The
    integer part over 256 is the tile's {x}/{y} in the z/y/x scheme; a
    tile pixel u has its centre at u + 0.5."""
    import numpy as np
    n = TILE * 2.0 ** z
    lat = np.asarray(lat, float)
    lon = np.asarray(lon, float)
    px = (lon + 180.0) / 360.0 * n
    py = (1.0 - np.arcsinh(np.tan(np.radians(lat))) / math.pi) / 2.0 * n
    return px, py


def merc_m_per_px(lat, z):
    """Ground metres per web-mercator pixel at latitude lat, zoom z."""
    return 2 * math.pi * MERC_R * math.cos(math.radians(lat)) / (TILE * 2.0 ** z)
