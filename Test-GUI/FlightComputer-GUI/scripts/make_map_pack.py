#!/usr/bin/env python3
"""Build an offline map pack for the app's Map tab: a basemap and terrain for one area.

    python3 scripts/make_map_pack.py --name FAR --bbox -117.90,35.28,-117.70,35.42
    python3 scripts/make_map_pack.py --name FAR --center 35.3466,-117.8085 --radius-km 15

Writes `<out>/<name>/`, by default under `Documents/STAR Flights/Maps/`, where the app
looks:

    basemap.pmtiles   vector tiles (roads, water, land use, buildings) cut from the
                      Protomaps daily planet build, OpenStreetMap data (ODbL)
    terrain.pmtiles   elevation, Terrarium-encoded PNG, from the AWS Terrain Tiles
                      (SRTM, USGS 3DEP/NED, GMTED and others; see their attribution)
    pack.json         name, bounds, centre, zoom ranges, sources, attribution

Run it with internet, before the trip; the app then needs none. Only the tiles inside
the box are fetched, by HTTP range requests, so a 30 km box is a few MB and takes a
minute. Needs `pip install pmtiles` (pure Python).

The basemap's tiles go no deeper than --maxzoom (default 15, street level). The app
shows them overzoomed past that. Terrain stops at --terrain-maxzoom (default 12, ~30 m
per pixel at these latitudes, about what SRTM resolves).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

try:
    from pmtiles.reader import Reader
    from pmtiles.tile import Compression, TileType, zxy_to_tileid
    from pmtiles.writer import Writer
except ImportError:
    sys.exit("needs the pmtiles package: pip install pmtiles")

PROTOMAPS = "https://build.protomaps.com/{date}.pmtiles"
TERRARIUM = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
USER_AGENT = "star-map-pack/1"
OSM = "© OpenStreetMap contributors (ODbL), Protomaps"
TERRAIN_CREDIT = "Terrain: AWS Terrain Tiles (SRTM, USGS 3DEP, GMTED2010, ETOPO1 and others)"


def fetch(url: str, rng: tuple[int, int] | None = None, tries: int = 4) -> bytes:
    """GET `url` (bytes `rng` = (offset, length) if given), retried with backoff."""
    for i in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        if rng:
            req.add_header("Range", f"bytes={rng[0]}-{rng[0] + rng[1] - 1}")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
            if rng and len(data) != rng[1]:
                raise OSError(f"asked {rng[1]} bytes at {rng[0]}, got {len(data)}")
            return data
        except urllib.error.HTTPError as e:
            if e.code == 404 or i == tries - 1:
                raise
        except OSError:
            if i == tries - 1:
                raise
        time.sleep(1.5 * 2**i)
    raise AssertionError("unreachable")


def remote_reader(url: str) -> Reader:
    """A PMTiles reader over HTTP. The header and directories are cached: the
    library's Reader reads them again for every tile."""

    @lru_cache(maxsize=4096)
    def get_bytes(offset: int, length: int) -> bytes:
        return fetch(url, (offset, length))

    return Reader(get_bytes)


def latest_build(days: int = 10) -> str:
    """The newest Protomaps daily build that exists (they lag a day or two)."""
    today = dt.date.today()
    for back in range(days):
        date = (today - dt.timedelta(days=back)).strftime("%Y%m%d")
        try:
            fetch(PROTOMAPS.format(date=date), (0, 127), tries=1)
            return date
        except urllib.error.HTTPError:
            continue
    sys.exit(f"no Protomaps build found in the last {days} days; pass --build YYYYMMDD")


# Tiles added on every side of the box at every zoom. A pack cut to the box alone
# ends on a different tile edge at each zoom, so a window centred in the box
# shows grey beside the map at some zooms and not others; 3 tiles (768 px) of
# margin fill a full-screen window centred anywhere inside it.
MARGIN_TILES = 3


def tile_range(bbox: tuple[float, float, float, float], z: int, margin: int = MARGIN_TILES) -> tuple[range, range]:
    """Tile x and y ranges covering bbox = (west, south, east, north) at zoom z,
    with `margin` more tiles on every side (clamped to the world)."""
    w, s, e, n = bbox
    n_tiles = 2**z

    def x_of(lon: float) -> int:
        return min(n_tiles - 1, max(0, int((lon + 180.0) / 360.0 * n_tiles)))

    def y_of(lat: float) -> int:
        lat = max(-85.0511, min(85.0511, lat))
        r = math.radians(lat)
        return min(n_tiles - 1, max(0, int((1.0 - math.asinh(math.tan(r)) / math.pi) / 2.0 * n_tiles)))

    lo, hi = lambda v: max(0, v - margin), lambda v: min(n_tiles - 1, v + margin)
    return range(lo(x_of(w)), hi(x_of(e)) + 1), range(lo(y_of(n)), hi(y_of(s)) + 1)


def tiles_in(bbox, minzoom: int, maxzoom: int) -> list[tuple[int, int, int]]:
    out = []
    for z in range(minzoom, maxzoom + 1):
        xs, ys = tile_range(bbox, z)
        out += [(z, x, y) for x in xs for y in ys]
    return out


def write_pmtiles(path: Path, tiles: dict[tuple[int, int, int], bytes], header: dict, metadata: dict) -> None:
    """Tiles in tile-id order, so the archive is clustered."""
    ordered = sorted(tiles.items(), key=lambda kv: zxy_to_tileid(*kv[0]))
    with open(path, "wb") as f:
        w = Writer(f)
        for (z, x, y), data in ordered:
            w.write_tile(zxy_to_tileid(z, x, y), data)
        w.finalize(header, metadata)


def bounds_header(bbox, tile_type, compression, center_zoom: int) -> dict:
    w, s, e, n = bbox
    return {
        "tile_type": tile_type,
        "tile_compression": compression,
        "min_lon_e7": int(w * 1e7),
        "min_lat_e7": int(s * 1e7),
        "max_lon_e7": int(e * 1e7),
        "max_lat_e7": int(n * 1e7),
        "center_zoom": center_zoom,
        "center_lon_e7": int((w + e) / 2 * 1e7),
        "center_lat_e7": int((s + n) / 2 * 1e7),
    }


def get_many(fn, jobs, label: str, workers: int = 16) -> dict:
    """Run fn(job) for each job in parallel; jobs whose result is None are left out."""
    out, done = {}, 0
    with ThreadPoolExecutor(workers) as pool:
        for job, data in zip(jobs, pool.map(fn, jobs)):
            done += 1
            if data:
                out[job] = data
            if done % 50 == 0 or done == len(jobs):
                print(f"\r  {label}: {done}/{len(jobs)} tiles", end="", file=sys.stderr, flush=True)
    print(file=sys.stderr)
    return out


def basemap(dest: Path, bbox, maxzoom: int, build: str) -> dict:
    url = PROTOMAPS.format(date=build)
    src = remote_reader(url)
    h = src.header()
    maxzoom = min(maxzoom, h["max_zoom"])
    jobs = tiles_in(bbox, 0, maxzoom)
    print(f"basemap: Protomaps build {build}, zoom 0-{maxzoom}, {len(jobs)} tiles", file=sys.stderr)
    tiles = get_many(lambda t: src.get(*t), jobs, "basemap")
    meta = src.metadata()
    meta["attribution"] = OSM
    meta["description"] = f"Cut from the Protomaps build {build} for this area"
    header = bounds_header(bbox, h["tile_type"], h["tile_compression"], min(12, maxzoom))
    write_pmtiles(dest, tiles, header, meta)
    return {"file": dest.name, "maxzoom": maxzoom, "source": f"Protomaps build {build}", "tiles": len(tiles)}


def terrain(dest: Path, bbox, maxzoom: int) -> dict:
    jobs = tiles_in(bbox, 0, maxzoom)
    print(f"terrain: AWS Terrain Tiles (Terrarium), zoom 0-{maxzoom}, {len(jobs)} tiles", file=sys.stderr)

    def one(t):
        try:
            return fetch(TERRARIUM.format(z=t[0], x=t[1], y=t[2]))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None  # open ocean: no tile
            raise

    tiles = get_many(one, jobs, "terrain")
    meta = {"name": "terrain", "encoding": "terrarium", "attribution": TERRAIN_CREDIT}
    header = bounds_header(bbox, TileType.PNG, Compression.NONE, min(12, maxzoom))
    write_pmtiles(dest, tiles, header, meta)
    return {"file": dest.name, "maxzoom": maxzoom, "encoding": "terrarium", "source": "AWS Terrain Tiles", "tiles": len(tiles)}


def parse_bbox(args) -> tuple[float, float, float, float]:
    if args.bbox:
        w, s, e, n = (float(v) for v in args.bbox.split(","))
    else:
        lat, lon = (float(v) for v in args.center.split(","))
        dlat = args.radius_km / 111.32
        dlon = args.radius_km / (111.32 * math.cos(math.radians(lat)))
        w, s, e, n = lon - dlon, lat - dlat, lon + dlon, lat + dlat
    if not (-180 <= w < e <= 180 and -85 <= s < n <= 85):
        sys.exit(f"bad box west,south,east,north = {w},{s},{e},{n}")
    return w, s, e, n


def default_out() -> Path:
    docs = Path.home() / "Documents"
    return (docs if docs.is_dir() else Path.home()) / "STAR Flights" / "Maps"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--name", required=True, help="pack name, also its folder name (e.g. FAR)")
    where = ap.add_mutually_exclusive_group(required=True)
    where.add_argument("--bbox", help="west,south,east,north in degrees")
    where.add_argument("--center", help="lat,lon in degrees (with --radius-km)")
    ap.add_argument("--radius-km", type=float, default=15.0)
    ap.add_argument("--maxzoom", type=int, default=15, help="basemap detail (default 15)")
    ap.add_argument("--terrain-maxzoom", type=int, default=12)
    ap.add_argument("--no-terrain", action="store_true")
    ap.add_argument("--build", help="Protomaps build date YYYYMMDD (default: newest)")
    ap.add_argument("--out", type=Path, default=default_out(), help="parent folder (default: %(default)s)")
    args = ap.parse_args()

    if "/" in args.name or "\\" in args.name or args.name.startswith("."):
        sys.exit("--name is a folder name: no slashes, no leading dot")
    bbox = parse_bbox(args)
    folder = args.out / args.name
    folder.mkdir(parents=True, exist_ok=True)
    pack = {
        "name": args.name,
        "bbox": list(bbox),
        "center": [(bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2],
        "made": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "attribution": [OSM],
    }
    pack["basemap"] = basemap(folder / "basemap.pmtiles", bbox, args.maxzoom, args.build or latest_build())
    if not args.no_terrain:
        pack["terrain"] = terrain(folder / "terrain.pmtiles", bbox, args.terrain_maxzoom)
        pack["attribution"].append(TERRAIN_CREDIT)
    (folder / "pack.json").write_text(json.dumps(pack, indent=2) + "\n")
    size = sum(f.stat().st_size for f in folder.iterdir()) / 1e6
    print(f"wrote {folder} ({size:.1f} MB)", file=sys.stderr)


if __name__ == "__main__":
    main()
