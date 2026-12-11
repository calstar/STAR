// The Map tab: the rocket's track on an offline map, flat or in 3D.
//
// Tiles come from a map pack on this machine (src/maps.rs, made by
// scripts/make_map_pack.py): PMTiles archives the window reads by byte range
// through the backend, so nothing is fetched from the network. Without a pack
// the track is drawn on a plain grid.
//
// The track is the rocket's GNSS fixes. In 2D it is a line on the ground. In 3D
// the camera tilts, the ground takes the pack's terrain, and a custom WebGL
// layer draws the path at its real altitude (metres above sea level, the same
// datum the terrain uses), with a curtain down to the pad's height every few
// fixes so its shape reads.

import * as maplibregl from "maplibre-gl";
import type { CustomLayerInterface, CustomRenderMethodInput, StyleSpecification } from "maplibre-gl";
import type * as GeoJSON from "geojson";
import "maplibre-gl/dist/maplibre-gl.css";
// The tile worker, as a file of our own build: MapLibre finds it beside itself
// only on an http(s) page, and the app's window is tauri:// on macOS and Linux.
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
import { PMTiles, Protocol, type RangeResponse, type Source } from "pmtiles";
import { layers, namedFlavor } from "@protomaps/basemaps";
import type { MapPack, TrackPoint } from "./types";
import { bounds } from "./track";

export type ReadRange = (pack: string, file: string, offset: number, length: number) => Promise<Uint8Array>;

/** A PMTiles archive in a map pack, read through the backend. */
class PackSource implements Source {
  constructor(
    private pack: string,
    private file: string,
    private read: ReadRange,
  ) {}
  getKey(): string {
    return `${this.pack}/${this.file}`;
  }
  async getBytes(offset: number, length: number): Promise<RangeResponse> {
    const b = await this.read(this.pack, this.file, offset, length);
    return { data: b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer };
  }
}

maplibregl.setWorkerUrl(workerUrl);
const protocol = new Protocol();
maplibregl.addProtocol("pmtiles", protocol.tile);

/** Launch sites pinned on every map. An HTML marker, not a symbol layer: map
 * text needs glyph fonts from the web, and the app runs offline. FAR's pad is
 * the point the simulated stations fly from (src/fake_station.rs PAD). */
const SITES: { name: string; lon: number; lat: number }[] = [
  { name: "FAR launch site", lon: -117.8085, lat: 35.3466 },
];

const TRACK = "#d93a2b";
const PAD = "#1f6feb";
const BLANK = "#eef0f2";

function style(pack: MapPack | null, read: ReadRange): StyleSpecification {
  const s: StyleSpecification = {
    version: 8,
    sources: {},
    layers: [{ id: "background", type: "background", paint: { "background-color": BLANK } }],
  };
  if (!pack) return s;
  if (pack.basemap) {
    const src = new PackSource(pack.id, "basemap.pmtiles", read);
    protocol.add(new PMTiles(src));
    s.sources.protomaps = { type: "vector", url: `pmtiles://${src.getKey()}`, attribution: pack.attribution.join(" · ") };
    // Labels need glyph fonts from the web; offline, the map has none.
    s.layers = layers("protomaps", namedFlavor("light")).filter((l) => l.type !== "symbol");
  }
  if (pack.terrain) {
    const src = new PackSource(pack.id, "terrain.pmtiles", read);
    protocol.add(new PMTiles(src));
    const dem = { type: "raster-dem" as const, url: `pmtiles://${src.getKey()}`, encoding: "terrarium" as const, tileSize: 256 };
    s.sources.terrain = dem;
    s.sources.hillshade = { ...dem }; // a second source: MapLibre advises one for shading, one for the 3D mesh
    s.layers.push({ id: "hillshade", type: "hillshade", source: "hillshade", paint: { "hillshade-exaggeration": 0.35 } });
  }
  return s;
}

/** Lines every `step` degrees around a box: the only reference without a map. */
function grid(w: number, s: number, e: number, n: number): GeoJSON.FeatureCollection {
  const span = Math.max(e - w, n - s, 0.01);
  const step = [0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1].find((x) => span / x <= 12) ?? 1;
  const pad = span * 2;
  const lines: GeoJSON.Feature[] = [];
  const round = (v: number) => Math.round(v / step) * step;
  for (let x = round(w - pad); x <= e + pad; x += step)
    lines.push({ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [[x, s - pad], [x, n + pad]] } });
  for (let y = round(s - pad); y <= n + pad; y += step)
    lines.push({ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [[w - pad, y], [e + pad, y]] } });
  return { type: "FeatureCollection", features: lines };
}

const VS = `#version 300 es
uniform mat4 u_matrix;
in vec3 a_pos;
in float a_alpha;
out float v_alpha;
void main() {
  gl_Position = u_matrix * vec4(a_pos, 1.0);
  v_alpha = a_alpha;
}`;
const FS = `#version 300 es
precision mediump float;
uniform vec3 u_color;
in float v_alpha;
out vec4 color;
void main() {
  color = vec4(u_color, v_alpha);
}`;

/** The path at its altitude, and a curtain to the pad's height (3D only). */
class Track3D implements CustomLayerInterface {
  id = "track-3d";
  type = "custom" as const;
  renderingMode = "3d" as const;
  private gl: WebGL2RenderingContext | null = null;
  private prog: WebGLProgram | null = null;
  private buf: WebGLBuffer | null = null;
  private path = 0; // vertices in the path (a line strip), then curtain pairs
  private curtain = 0;
  private origin: [number, number, number] = [0, 0, 0];
  private map: maplibregl.Map | null = null;
  /** The newest fix at its height, in mercator units (absolute). */
  private tipMc: [number, number, number] | null = null;
  /** Where the tip was drawn in the last frame, CSS px in the map; null when not drawn. */
  tipPx: [number, number] | null = null;

  onAdd(map: maplibregl.Map, gl: WebGL2RenderingContext): void {
    this.map = map;
    this.gl = gl;
    const sh = (kind: number, src: string) => {
      const s = gl.createShader(kind)!;
      gl.shaderSource(s, src);
      gl.compileShader(s);
      return s;
    };
    const p = gl.createProgram()!;
    gl.attachShader(p, sh(gl.VERTEX_SHADER, VS));
    gl.attachShader(p, sh(gl.FRAGMENT_SHADER, FS));
    gl.linkProgram(p);
    this.prog = p;
    this.buf = gl.createBuffer();
  }

  onRemove(_map: maplibregl.Map, gl: WebGL2RenderingContext): void {
    gl.deleteBuffer(this.buf);
    gl.deleteProgram(this.prog);
    this.buf = this.prog = null;
    this.path = this.curtain = 0;
  }

  /** Vertices relative to the first fix, so float32 keeps centimetres.
   * Heights are above `base` metres MSL: 0 on terrain (both are MSL), the
   * first fix's on flat ground, so the path starts on the ground there too. */
  set(points: TrackPoint[], base: number): void {
    const gl = this.gl;
    if (!gl || !this.buf) return;
    if (!points.length) {
      this.path = this.curtain = 0;
      this.tipMc = this.tipPx = null;
      return;
    }
    const mc = (p: TrackPoint, alt: number) => maplibregl.MercatorCoordinate.fromLngLat([p.lon, p.lat], alt - base);
    const o = mc(points[0], points[0].alt);
    this.origin = [o.x, o.y, o.z];
    const ground = points[0].alt;
    const v: number[] = [];
    for (const p of points) {
      const c = mc(p, p.alt);
      v.push(c.x - o.x, c.y - o.y, c.z - o.z, 1);
    }
    const every = Math.max(1, Math.round(points.length / 120));
    let curtain = 0;
    for (let i = 0; i < points.length; i += every) {
      const p = points[i];
      if (p.alt - ground < 5) continue;
      const top = mc(p, p.alt);
      const foot = mc(p, ground);
      v.push(top.x - o.x, top.y - o.y, top.z - o.z, 0.45, foot.x - o.x, foot.y - o.y, foot.z - o.z, 0.1);
      curtain += 2;
    }
    const last = points[points.length - 1];
    const tip = mc(last, last.alt);
    this.tipMc = [tip.x, tip.y, tip.z];
    this.path = points.length;
    this.curtain = curtain;
    gl.bindBuffer(gl.ARRAY_BUFFER, this.buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(v), gl.STATIC_DRAW);
    this.map?.triggerRepaint();
  }

  render(gl: WebGL2RenderingContext | WebGLRenderingContext, args: CustomRenderMethodInput): void {
    const g = gl as WebGL2RenderingContext;
    this.tipPx = null;
    if (!this.prog || !this.path) return;
    // mainMatrix · translate(origin), in double precision, then to float32.
    const m = args.defaultProjectionData.mainMatrix as ArrayLike<number>;
    if (this.tipMc && this.map) {
      // The tip through the same matrix as the path: where it is on screen, at its height.
      const [x, y, z] = this.tipMc;
      const c = [0, 1, 2, 3].map((i) => m[i] * x + m[4 + i] * y + m[8 + i] * z + m[12 + i]);
      if (c[3] > 0) {
        const cv = this.map.getCanvas();
        this.tipPx = [((c[0] / c[3] + 1) / 2) * cv.clientWidth, ((1 - c[1] / c[3]) / 2) * cv.clientHeight];
      }
    }
    const [ox, oy, oz] = this.origin;
    const out = new Float32Array(16);
    for (let i = 0; i < 12; i++) out[i] = m[i];
    for (let i = 0; i < 4; i++) out[12 + i] = m[i] * ox + m[4 + i] * oy + m[8 + i] * oz + m[12 + i];
    g.useProgram(this.prog);
    g.uniformMatrix4fv(g.getUniformLocation(this.prog, "u_matrix"), false, out);
    g.uniform3f(g.getUniformLocation(this.prog, "u_color"), 0.85, 0.23, 0.17);
    g.bindBuffer(g.ARRAY_BUFFER, this.buf);
    const pos = g.getAttribLocation(this.prog, "a_pos");
    const alpha = g.getAttribLocation(this.prog, "a_alpha");
    g.enableVertexAttribArray(pos);
    g.vertexAttribPointer(pos, 3, g.FLOAT, false, 16, 0);
    g.enableVertexAttribArray(alpha);
    g.vertexAttribPointer(alpha, 1, g.FLOAT, false, 16, 12);
    g.enable(g.BLEND);
    g.blendFunc(g.SRC_ALPHA, g.ONE_MINUS_SRC_ALPHA);
    g.drawArrays(g.LINE_STRIP, 0, this.path);
    if (this.curtain) g.drawArrays(g.LINES, this.path, this.curtain);
  }
}

export interface MapState {
  pack: MapPack | null;
  points: TrackPoint[];
  threeD: boolean;
  follow: boolean;
  /** The ground station's position, if set: [lat, lon, alt m or null]. */
  station: [number, number, number | null] | null;
}

/** One MapLibre map, kept for the life of the window; `sync` brings it up to date. */
export class TrackMap {
  private map: maplibregl.Map | null = null;
  private track3d = new Track3D(); // a new one for each style: MapLibre removes the old one's GL state
  private packId: string | null | undefined = undefined;
  private shown: TrackPoint[] = [];
  private threeD = false;
  private fitted = false;
  private followed: TrackPoint | null = null; // the fix Follow last centred on
  private ready = false;
  private pending: MapState | null = null;
  /** The newest fix's coordinates, beside the red dot (an HTML marker: no map fonts offline). */
  private nowLabel: maplibregl.Marker | null = null;
  private nowPoint: TrackPoint | null = null;
  private stationPin: maplibregl.Marker | null = null;

  constructor(private read: ReadRange) {}

  /** Call on every draw while the tab is shown; cheap when nothing changed. */
  sync(el: HTMLElement, s: MapState): void {
    if (!this.map) this.create(el, s);
    const map = this.map!;
    if (map.getContainer().clientWidth !== el.clientWidth || map.getContainer().clientHeight !== el.clientHeight) map.resize();
    this.pending = s;
    if (!this.ready) return;
    this.apply();
  }

  /** The newest fix the map shows (its label's), for the browser tests. */
  get latest(): TrackPoint | null {
    return this.nowPoint;
  }

  /** The MapLibre map, for the browser tests. */
  get maplibre(): maplibregl.Map | null {
    return this.map;
  }

  /** Re-centre on the track (or the pack). */
  fit(): void {
    this.fitted = false;
    if (this.ready) this.apply();
  }

  private create(el: HTMLElement, s: MapState): void {
    this.packId = s.pack?.id ?? null;
    const c = s.pack?.center ?? (s.points.length ? [s.points[0].lon, s.points[0].lat] : [-117.8085, 35.3466]);
    this.map = new maplibregl.Map({
      container: el,
      style: style(s.pack, this.read),
      center: c as [number, number],
      zoom: s.pack ? 12 : 13,
      maxPitch: 80,
      attributionControl: { compact: true },
      fadeDuration: 0,
      centerClampedToGround: false, // Follow sets the centre's height to the rocket's
      // A sideways drag turns the map the same way wherever it starts. MapLibre's
      // default ("circular") turns it like a wheel round the centre, so the same
      // drag goes one way above the centre and the other way below it.
      dragRotate: { around: "center", movement: "linear" },
    });
    this.map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), "top-right");
    this.map.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-left");
    for (const site of SITES) {
      const el = document.createElement("div");
      el.className = "site-pin";
      el.title = `${site.name} (${site.lat.toFixed(4)}, ${site.lon.toFixed(4)})`;
      el.innerHTML = `<svg viewBox="0 0 24 32" width="22" height="30" aria-hidden="true"><path d="M12 0C5.4 0 0 5.3 0 11.9 0 20.8 12 32 12 32s12-11.2 12-20.1C24 5.3 18.6 0 12 0z"/><circle cx="12" cy="12" r="4.5"/></svg><span></span>`;
      el.querySelector("span")!.textContent = site.name;
      new maplibregl.Marker({ element: el, anchor: "bottom" }).setLngLat([site.lon, site.lat]).addTo(this.map);
    }
    const label = document.createElement("div");
    label.className = "now-label";
    label.dataset.testid = "now-label";
    this.nowLabel = new maplibregl.Marker({ element: label, anchor: "left", offset: [12, 0] });
    const pin = document.createElement("div");
    pin.className = "site-pin station-pin";
    pin.innerHTML = `<svg viewBox="0 0 24 32" width="20" height="27" aria-hidden="true"><path d="M12 0C5.4 0 0 5.3 0 11.9 0 20.8 12 32 12 32s12-11.2 12-20.1C24 5.3 18.6 0 12 0z"/><circle cx="12" cy="12" r="4.5"/></svg><span>Ground station</span>`;
    this.stationPin = new maplibregl.Marker({ element: pin, anchor: "bottom" });
    // In 3D the label rides at the rocket's height: the path layer projects the
    // newest fix each frame, and the marker (on the ground point) is offset up to it.
    this.map.on("render", () => this.placeNowLabel());
    this.map.on("style.load", () => {
      this.addOverlays();
      this.ready = true;
      this.apply(true);
    });
  }

  /** The newest fix's position and height, as text beside its dot. */
  private setNowLabel(pts: TrackPoint[]): void {
    const m = this.nowLabel;
    if (!m || !this.map) return;
    const last = pts[pts.length - 1];
    this.nowPoint = last ?? null;
    if (!last) {
      m.remove();
      return;
    }
    const above = last.alt - pts[0].alt;
    m.getElement().innerHTML = `<b>${last.lat.toFixed(6)}, ${last.lon.toFixed(6)}</b><br>${last.alt.toFixed(1)} m MSL · ${above >= 0 ? "+" : ""}${above.toFixed(1)} m above the first fix`;
    m.setLngLat([last.lon, last.lat]).addTo(this.map);
    this.placeNowLabel();
  }

  private placeNowLabel(): void {
    const m = this.nowLabel;
    const p = this.nowPoint;
    if (!m || !p || !this.map) return;
    const tip = this.threeD ? this.track3d.tipPx : null;
    let off: [number, number] = [12, 0];
    if (tip) {
      const ground = this.map.project([p.lon, p.lat]);
      off = [tip[0] - ground.x + 12, tip[1] - ground.y];
    }
    const cur = m.getOffset();
    if (Math.abs(cur.x - off[0]) > 0.5 || Math.abs(cur.y - off[1]) > 0.5) m.setOffset(off);
  }

  private addOverlays(): void {
    const map = this.map!;
    const empty: GeoJSON.FeatureCollection = { type: "FeatureCollection", features: [] };
    map.addSource("grid", { type: "geojson", data: empty });
    map.addLayer({ id: "grid", type: "line", source: "grid", paint: { "line-color": "#c9ced4", "line-width": 1 } });
    map.addSource("track", { type: "geojson", data: empty });
    map.addLayer({ id: "track-ground", type: "line", source: "track", paint: { "line-color": TRACK, "line-width": 3, "line-opacity": 0.9 } });
    map.addSource("marks", { type: "geojson", data: empty });
    map.addLayer({
      id: "marks",
      type: "circle",
      source: "marks",
      paint: {
        "circle-radius": ["case", ["==", ["get", "kind"], "now"], 7, 6],
        "circle-color": ["case", ["==", ["get", "kind"], "pad"], PAD, TRACK],
        "circle-stroke-color": "#ffffff",
        "circle-stroke-width": 2,
      },
    });
    this.track3d = new Track3D();
    map.addLayer(this.track3d);
    this.shown = [];
  }

  private apply(force = false): void {
    const s = this.pending;
    const map = this.map;
    if (!s || !map) return;
    const packId = s.pack?.id ?? null;
    if (packId !== this.packId) {
      this.packId = packId;
      this.ready = false;
      this.fitted = false;
      map.setStyle(style(s.pack, this.read), { diff: false }); // a fresh style; style.load adds the overlays back
      return;
    }
    const pts = s.points;
    const moved = force || pts !== this.shown;
    if (moved) {
      this.shown = pts;
      const coords = pts.map((p) => [p.lon, p.lat]);
      const src = (id: string) => map.getSource(id) as maplibregl.GeoJSONSource;
      src("track").setData({ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: coords } });
      const marks: GeoJSON.Feature[] = [];
      if (pts.length) {
        marks.push({ type: "Feature", properties: { kind: "pad" }, geometry: { type: "Point", coordinates: coords[0] } });
        marks.push({ type: "Feature", properties: { kind: "now" }, geometry: { type: "Point", coordinates: coords[coords.length - 1] } });
      }
      src("marks").setData({ type: "FeatureCollection", features: marks });
      this.track3d.set(pts, base(s));
      this.setNowLabel(pts);
    }
    const st = s.station;
    if (st) this.stationPin?.setLngLat([st[1], st[0]]).addTo(map);
    else this.stationPin?.remove();
    if (moved) {
      (map.getSource("grid") as maplibregl.GeoJSONSource).setData(s.pack ? { type: "FeatureCollection", features: [] } : grid(...(bounds(pts) ?? [-117.82, 35.34, -117.8, 35.36])));
    }
    const turned = force || s.threeD !== this.threeD;
    if (turned) {
      this.threeD = s.threeD;
      this.fitted = false; // the 3D view frames the height as well
      map.setLayoutProperty("track-3d", "visibility", s.threeD ? "visible" : "none");
      map.setTerrain(s.threeD && s.pack?.terrain ? { source: "terrain", exaggeration: 1 } : null);
    }
    const area = pts.length > 1 ? frame(pts, s.threeD) : s.pack?.bbox;
    if (!this.fitted) this.followed = pts[pts.length - 1] ?? null; // a fit frames where it is now
    if (!this.fitted && area && s.threeD && pts.length > 1) {
      // Aim at the middle of the climb, tilted, at the zoom that fits the box.
      this.fitted = true;
      const top = pts.reduce((m, p) => Math.max(m, p.alt), -Infinity);
      const cam = map.cameraForBounds(
        [
          [area[0], area[1]],
          [area[2], area[3]],
        ],
        { padding: 40, maxZoom: 16 },
      );
      // jumpTo: easeTo leaves the centre's elevation where it was.
      map.jumpTo({
        center: cam?.center ?? [pts[0].lon, pts[0].lat],
        zoom: (cam?.zoom ?? 13) - 0.4,
        elevation: (pts[0].alt + top) / 2 - base(s),
        pitch: 60,
        bearing: map.getBearing(),
      });
    } else if (!this.fitted && area) {
      this.fitted = true;
      map.jumpTo({ elevation: 0 }); // back on the ground (Follow in 3D raises it)
      map.fitBounds(
        [
          [area[0], area[1]],
          [area[2], area[3]],
        ],
        { padding: 60, maxZoom: 16, duration: 0, pitch: 0, bearing: 0 },
      );
    } else if (turned) {
      map.jumpTo({ pitch: s.threeD ? 60 : 0, bearing: s.threeD ? map.getBearing() : 0, elevation: 0 });
    } else if (moved && s.follow && pts.length && far(pts[pts.length - 1], this.followed)) {
      const last = pts[pts.length - 1];
      this.followed = last;
      // In 3D, look at the rocket itself, not the ground under it.
      if (s.threeD) map.jumpTo({ center: [last.lon, last.lat], elevation: last.alt - base(s) });
      else map.easeTo({ center: [last.lon, last.lat], duration: 300 });
    }
  }
}

/** Follow moves the view only when the rocket has moved: a rocket at rest
 * (on the pad, or landed) leaves a view the operator chose alone. */
function far(p: TrackPoint, from: TrackPoint | null): boolean {
  if (!from) return true;
  const dy = (p.lat - from.lat) * 111_320;
  const dx = (p.lon - from.lon) * 111_320 * Math.cos((p.lat * Math.PI) / 180);
  return Math.hypot(dx, dy, p.alt - from.alt) > 25;
}

/** Where the 3D path's heights start: see Track3D.set. */
function base(s: MapState): number {
  return s.pack?.terrain || !s.points.length ? 0 : s.points[0].alt;
}

/** The box to fit: the fixes, and in 3D at least as wide as the climb is high
 * (a tilted camera needs the room, or a straight-up flight fills a few pixels). */
function frame(pts: TrackPoint[], threeD: boolean): [number, number, number, number] {
  const [w, s, e, n] = bounds(pts)!;
  if (!threeD) return [w, s, e, n];
  const ground = pts[0].alt;
  const high = pts.reduce((m, p) => Math.max(m, p.alt - ground), 0);
  const lat = (s + n) / 2;
  const half = high * 0.6;
  const dLat = half / 111_320;
  const dLon = half / (111_320 * Math.cos((lat * Math.PI) / 180));
  const [cx, cy] = [(w + e) / 2, (s + n) / 2];
  return [Math.min(w, cx - dLon), Math.min(s, cy - dLat), Math.max(e, cx + dLon), Math.max(n, cy + dLat)];
}