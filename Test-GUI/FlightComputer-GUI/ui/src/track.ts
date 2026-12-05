// Small sums over a track, kept apart from map.ts so the window need not load
// MapLibre until the Map tab is opened.

import type { TrackPoint } from "./types";

/** West, south, east, north of the fixes; null when there are none. */
export function bounds(pts: TrackPoint[]): [number, number, number, number] | null {
  if (!pts.length) return null;
  let [w, s, e, n] = [Infinity, Infinity, -Infinity, -Infinity];
  for (const p of pts) {
    w = Math.min(w, p.lon);
    e = Math.max(e, p.lon);
    s = Math.min(s, p.lat);
    n = Math.max(n, p.lat);
  }
  return [w, s, e, n];
}

/** "312 fixes · highest 1,712 m MSL, 1,102 m above the pad · 1.4 km from the pad". */
export function summary(pts: TrackPoint[]): string {
  if (!pts.length) return "No GPS fixes yet.";
  const pad = pts[0];
  const top = pts.reduce((a, b) => (b.alt > a.alt ? b : a));
  const last = pts[pts.length - 1];
  const r = 6_371_000;
  const dLat = ((last.lat - pad.lat) * Math.PI) / 180;
  const dLon = (((last.lon - pad.lon) * Math.PI) / 180) * Math.cos((pad.lat * Math.PI) / 180);
  const dist = r * Math.hypot(dLat, dLon);
  const m = (v: number) => `${Math.round(v).toLocaleString("en-US")} m`;
  const far = dist >= 1000 ? `${(dist / 1000).toFixed(2)} km` : m(dist);
  return `${pts.length} fixes · highest ${m(top.alt)} MSL, ${m(top.alt - pad.alt)} above the first fix · now ${far} from it`;
}
