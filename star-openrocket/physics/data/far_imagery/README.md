# FAR satellite imagery (dispersion map underlay)

Two north-up JPEGs of the ground around the FAR pad (`physics/site.py`), already
resampled onto the dispersion's local east/north metre grid, so a map places them
by their metre bounds with no projection maths:

| layer | extent | pixel | used when |
|---|---|---|---|
| `inner.jpg` | +-8 km | 10 m | the map's view fits inside it |
| `outer.jpg` | +-30 km | 40 m | otherwise |

`manifest.json` gives each layer's bounds (pixel *edges*, metres east/north of the
pad), pixel size, source zoom, fetch date and the attribution string. The pixel
convention is in `physics/dispersion/imagery.py`; the pad sits at the exact centre
of each image.

**Source and licence.** USGS The National Map, `USGSImageryOnly` tile service
(USDA NAIP orthoimagery), a US Government work in the public domain. Credit it as
**"Imagery: USGS The National Map"** on anything that shows it -- the dispersion
map and `map.png` both do.

**Rebuild** (network needed; ~170 tiles, under a minute):

```bash
python3 tools/far-imagery/build.py --cache /tmp/far-tiles --quality 75
```

The builder converts each output pixel centre to lat/lon with
`physics.dispersion.stats.to_latlon` (the same tangent plane the dispersion uses),
then to web-mercator tile pixels, and samples the tile mosaic bilinearly.

Who reads it: the backend (`physics/dispersion/mapfig.py`, `GET
/api/dispersion/{id}/map.png`; `Dockerfile.api` copies `physics/`), and the frontend
(`DispersionMap.tsx` imports it through the `@far-imagery` Vite alias;
`frontend/Dockerfile` copies this directory). There is one copy.
