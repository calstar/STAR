"""The dispersion's map products: the bundled FAR imagery is georeferenced to the
dispersion's own east/north grid, the Google My Maps exports fit My Maps, and
map.png is a PNG.

The georeferencing checks restate the geometry independently (WGS84 written out
here, the textbook web-mercator formula) rather than calling the code under
test, so a flipped row order, an off-by-half pixel or a wrong bound fails them.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import time
import zipfile
from xml.etree import ElementTree as ET

import numpy as np
import pytest

from physics.dispersion import export as X
from physics.dispersion import imagery as IM
from physics.dispersion import stats as S
from physics.site import FAR_LAT, FAR_LON

A, F = 6378137.0, 1 / 298.257223563
E2 = F * (2 - F)


def enu_of(lat, lon):
    """Metres east/north of the pad: the meridian arc integrated, and the
    parallel at the pad's latitude. Independent of stats.to_enu."""
    phi = np.radians(np.linspace(FAR_LAT, lat, 2001))
    M = A * (1 - E2) / (1 - E2 * np.sin(phi) ** 2) ** 1.5
    north = float(np.trapezoid(M, phi)) if hasattr(np, "trapezoid") else float(np.trapz(M, phi))
    s0 = math.sin(math.radians(FAR_LAT))
    N = A / math.sqrt(1 - E2 * s0 * s0)
    east = math.radians(lon - FAR_LON) * N * math.cos(math.radians(FAR_LAT))
    return east, north


def merc_global(lat, lon, z):
    n = 256 * 2 ** z
    return ((lon + 180) / 360 * n,
            (1 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2 * n)


# -- the imagery asset ----------------------------------------------------------------

def test_manifest_layers_are_centred_on_the_pad_and_match_their_images():
    m = IM.manifest()
    assert m is not None, "physics/data/far_imagery/manifest.json is missing"
    assert m["attribution"] == "Imagery: USGS The National Map"
    assert abs(m["site"]["lat"] - FAR_LAT) < 1e-9 and abs(m["site"]["lon"] - FAR_LON) < 1e-9
    names = [L["name"] for L in m["layers"]]
    assert names == ["inner", "outer"]
    for L in m["layers"]:
        img = IM.load(L)
        assert img.shape == (L["height"], L["width"], 3)
        assert L["width"] * L["px_m"] == pytest.approx(L["x1"] - L["x0"])
        assert L["height"] * L["px_m"] == pytest.approx(L["y1"] - L["y0"])
        col, row = IM.pixel_of(L, 0.0, 0.0)          # the pad is the image centre
        assert (col, row) == (pytest.approx(L["width"] / 2), pytest.approx(L["height"] / 2))
        assert img.std() > 10, "%s looks blank" % L["file"]
    inner, outer = m["layers"]
    assert inner["x1"] >= 7000 and outer["x1"] >= 25000 and inner["px_m"] < outer["px_m"]


@pytest.mark.parametrize("dlat, dlon", [(0.04, 0.05), (-0.03, -0.07), (0.06, -0.02)])
def test_a_known_latlon_lands_on_the_right_pixel(dlat, dlon):
    lat, lon = FAR_LAT + dlat, FAR_LON + dlon
    e, n = enu_of(lat, lon)
    for L in IM.layers():
        if not (L["x0"] < e < L["x1"] and L["y0"] < n < L["y1"]):
            continue
        # The pixel the manifest says holds the point...
        col, row = IM.pixel_of(L, e, n)
        i, j = int(col), int(row)
        # ...is the one row/column counted by hand from the north-west corner...
        assert i == int((e - L["x0"]) // L["px_m"]) and j == int((L["y1"] - n) // L["px_m"])
        # ...and the builder sampled the tiles for that pixel within a pixel of the point.
        glat, glon = IM.grid_latlon(L, FAR_LAT, FAR_LON)
        z = L["source_zoom"]
        want = merc_global(lat, lon, z)
        got = merc_global(float(glat[j, i]), float(glon[j, i]), z)
        src_per_out = L["px_m"] / IM.merc_m_per_px(FAR_LAT, z)
        assert abs(got[0] - want[0]) <= src_per_out and abs(got[1] - want[1]) <= src_per_out


def test_inner_and_outer_layers_agree_on_the_ground():
    """Each layer was resampled from a different zoom; at zero offset the inner
    one, averaged down to the outer's pixels, matches the outer's middle better
    than at any shift. A layer misplaced by a pixel or more fails this."""
    inner, outer = IM.layers()
    k = int(round(outer["px_m"] / inner["px_m"]))
    a = IM.load(inner).astype(float).mean(axis=2)
    a = a.reshape(a.shape[0] // k, k, a.shape[1] // k, k).mean(axis=(1, 3))
    b = IM.load(outer).astype(float).mean(axis=2)
    c0, r0 = (int(round(v)) for v in IM.pixel_of(outer, inner["x0"], inner["y1"]))
    h, w = a.shape

    def corr(dr, dc):
        sub = b[r0 + dr:r0 + dr + h, c0 + dc:c0 + dc + w]
        u, v = a - a.mean(), sub - sub.mean()
        return float((u * v).sum() / math.sqrt((u * u).sum() * (v * v).sum()))

    best = max(((corr(dr, dc), dr, dc) for dr in range(-3, 4) for dc in range(-3, 4)))
    assert best[1:] == (0, 0) and best[0] > 0.9, best


def test_layer_choice():
    assert IM.layer_for(-5000, 5000, -5000, 5000)["name"] == "inner"
    assert IM.layer_for(-9000, 5000, -5000, 5000)["name"] == "outer"
    assert IM.layer_for(-1e5, 1e5, -1e5, 1e5)["name"] == "outer"


# -- Google My Maps -------------------------------------------------------------------------

def synthetic(n=3000, seed=1):
    """A result dict (the to_json schema, what the builders read) with a
    nominal cluster and a far, smaller failure cluster -- two-part contours."""
    rng = np.random.default_rng(seed)
    n2 = n // 8
    x = np.concatenate([rng.normal(-1200, 600, n - n2), rng.normal(5000, 300, n2)])
    y = np.concatenate([rng.normal(3000, 900, n - n2), rng.normal(-4000, 300, n2)])
    sc = np.array([0] * (n - n2) + [1] * n2)
    lat, lon = S.to_latlon(x, y, FAR_LAT, FAR_LON)
    hdr = S.hdr(x, y, [0.5, 0.8, 0.95])
    # Open the rings: closing them is the exporter's job, not something to
    # inherit from whichever contourer made them.
    for lv in hdr["levels"]:
        lv["contours"] = [c[:-1] if c[0] == c[-1] else c for c in lv["contours"]]
    return {
        "name": "synthetic", "n_ok": n,
        "site": {"name": "FAR", "lat": FAR_LAT, "lon": FAR_LON},
        "samples": {"x": x.tolist(), "y": y.tolist(), "lat": lat.tolist(), "lon": lon.tolist(),
                    "scenario": sc.tolist()},
        "stats": {"hdr": hdr,
                  "scenarios": [{"name": "ballistic", "kind": "ballistic", "weight": 0.1, "n": n2},
                                {"name": "both open", "kind": "nominal", "weight": 0.9,
                                 "n": n - n2}][::-1],
                  "median": [float(np.median(x)), float(np.median(y))]},
    }


@pytest.fixture(scope="module")
def res():
    return synthetic()


def test_most_likely_is_the_median_of_the_nominal_scenario(res):
    lat, lon, mx, my = X.most_likely(res)
    sc = np.asarray(res["samples"]["scenario"])
    assert mx == pytest.approx(np.median(np.asarray(res["samples"]["x"])[sc == 0]))
    assert my == pytest.approx(np.median(np.asarray(res["samples"]["y"])[sc == 0]))
    # not the whole cloud's median, which the far cluster drags
    assert abs(mx - res["stats"]["median"][0]) > 50
    # The nominal scenario is found by kind, not by position.
    flipped = json.loads(json.dumps(res))
    flipped["stats"]["scenarios"] = flipped["stats"]["scenarios"][::-1]
    flipped["samples"]["scenario"] = [1 - s for s in flipped["samples"]["scenario"]]
    # ...and by kind, not by weight: a nominal that is not the heaviest still wins.
    for s in flipped["stats"]["scenarios"]:
        s["weight"] = 0.2 if s["kind"] == "nominal" else 0.8
    assert X.most_likely(flipped)[2] == pytest.approx(mx)


KML_NS = {"k": "http://www.opengis.net/kml/2.2"}


def _kml_features(text):
    root = ET.fromstring(text.encode())
    return root.findall(".//k:Placemark", KML_NS), root


def test_mymaps_kml_fits_my_maps_and_its_polygons_close(res):
    text = X.mymaps_kml(res)
    marks, root = _kml_features(text)
    assert 0 < len(marks) <= X.MYMAPS_MAX_FEATURES
    n_contours = sum(len(l["contours"]) for l in res["stats"]["hdr"]["levels"])
    polys = root.findall(".//k:Polygon", KML_NS)
    assert len(polys) == n_contours and n_contours > 3       # the far cluster adds parts
    for poly in polys:
        coords = poly.find(".//k:coordinates", KML_NS).text.split()
        assert len(coords) >= 4 and coords[0] == coords[-1]
        lon, lat, _ = map(float, coords[0].split(","))
        assert -118.2 < lon < -117.4 and 35.0 < lat < 35.7     # lon,lat order, near FAR
    names = [m.find("k:name", KML_NS).text for m in marks]
    assert "Most likely spot" in names and "Pad" in names
    ml = marks[names.index("Most likely spot")].find(".//k:coordinates", KML_NS).text
    lon, lat, _ = map(float, ml.split(","))
    want = X.most_likely(res)
    assert (lat, lon) == (pytest.approx(want[0], abs=1e-6), pytest.approx(want[1], abs=1e-6))
    # the full KML is the one too big for My Maps; this one is a handful
    assert len(marks) < 50


def test_mymaps_feature_cap_drops_the_smallest_parts(res, monkeypatch):
    monkeypatch.setattr(X, "MYMAPS_MAX_FEATURES", 5)
    marks, root = _kml_features(X.mymaps_kml(res))
    assert len(marks) == 5 and len(root.findall(".//k:Polygon", KML_NS)) == 3


def test_mymaps_kmz_is_a_zip_holding_doc_kml(res):
    with zipfile.ZipFile(io.BytesIO(X.mymaps_kmz(res))) as z:
        assert z.namelist() == ["doc.kml"]
        assert z.read("doc.kml").decode() == X.mymaps_kml(res)


def test_mymaps_areas_csv_parses_as_wkt(res):
    rows = list(csv.DictReader(io.StringIO(X.mymaps_areas_csv(res))))
    assert rows and list(rows[0]) == ["WKT", "Name", "Description"]
    polys = [r for r in rows if r["WKT"].startswith("POLYGON")]
    points = [r for r in rows if r["WKT"].startswith("POINT")]
    assert len(polys) == sum(len(l["contours"]) for l in res["stats"]["hdr"]["levels"])
    assert {p["Name"] for p in points} == {"Most likely spot", "Pad"}
    for r in polys:
        m = re.fullmatch(r"POLYGON \(\((.*)\)\)", r["WKT"])
        assert m, r["WKT"][:60]
        ring = [tuple(map(float, q.split())) for q in m.group(1).split(", ")]
        assert len(ring) >= 4 and ring[0] == ring[-1]
        assert all(-118.2 < lo < -117.4 and 35.0 < la < 35.7 for lo, la in ring)
    pad = next(p for p in points if p["Name"] == "Pad")
    lo, la = map(float, re.fullmatch(r"POINT \((\S+) (\S+)\)", pad["WKT"]).groups())
    assert (la, lo) == (pytest.approx(FAR_LAT, abs=1e-6), pytest.approx(FAR_LON, abs=1e-6))
    assert len(rows) <= X.MYMAPS_MAX_FEATURES


# -- map.png ----------------------------------------------------------------------------------

def test_map_png_renders(res):
    pytest.importorskip("matplotlib")
    from physics.dispersion.mapfig import render
    png = render(res, dpi=60)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


# -- the routes -------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def done_job():
    pytest.importorskip("httpx", reason="fastapi TestClient needs httpx")
    from fastapi.testclient import TestClient
    from backend.main import app
    import pathlib
    client = TestClient(app)
    body = json.loads((pathlib.Path(__file__).parent / "fixtures"
                       / "dispersion_spec_from_ui.json").read_text())
    body["n"] = 40
    jid = client.post("/api/dispersion", json=body).json()["jobId"]
    t0 = time.time()
    while time.time() - t0 < 120:
        j = client.get("/api/jobs/%s?points=10" % jid).json()
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.2)
    assert j["status"] == "done", j.get("error")
    return client, jid


def test_mymaps_routes(done_job):
    client, jid = done_job
    r = client.get("/api/dispersion/%s/google-my-maps.kml" % jid)
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    marks, _ = _kml_features(r.text)
    assert 2 <= len(marks) <= X.MYMAPS_MAX_FEATURES
    r = client.get("/api/dispersion/%s/google-my-maps.kmz" % jid)
    assert r.status_code == 200
    assert zipfile.ZipFile(io.BytesIO(r.content)).namelist() == ["doc.kml"]
    r = client.get("/api/dispersion/%s/google-my-maps-areas.csv" % jid)
    assert r.status_code == 200 and r.text.startswith("WKT,Name,Description")
    assert client.get("/api/dispersion/nope/google-my-maps.kml").status_code == 404


def test_map_png_route(done_job):
    client, jid = done_job
    r = client.get("/api/dispersion/%s/map.png" % jid)
    try:
        import matplotlib  # noqa: F401
    except ImportError:
        assert r.status_code == 501
        return
    assert r.status_code == 200, r.text[:200]
    assert r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
