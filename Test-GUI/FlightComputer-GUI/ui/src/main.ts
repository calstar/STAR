// The window. It draws the backend's view and sends commands; every rule
// (what may be sent, what a reply means, every sentence shown) is in the
// backend (src/backend). The only state kept here is about the screen itself:
// which tab is open, which flight row is highlighted, whether Live is paused,
// and the text typed into the wipe dialog.

import { html, nothing, render, type TemplateResult } from "lit-html";
import { connect, type Api } from "./api";
import { FlightPlots, LivePlots } from "./plots";
import type { TrackMap } from "./map";
import { summary } from "./track";
import type { Command, MapPack, TrackPoint, Reading, ConfigView, FieldView, FlightsView, GroundView, GpsView, HeartbeatRow, Pick, Row, StatusView, Tab, Tone, Toned, View } from "./types";
import "./style.css";
import logoBlue from "./assets/star-logo-blue.png";
import logoWhite from "./assets/star-logo-white.png";

const TAB_NAMES: Record<Tab, string> = {
  status: "Status",
  live: "Live",
  config: "Config",
  flights: "Flights",
  rocket: "Rocket",
  map: "Map",
};

const ui = {
  tab: "status" as Tab,
  selected: null as number | null,
  wipeOpen: false,
  wipeText: "",
  readings: [] as Reading[],
  confirm: "" as "" | "arm" | "abort", // the Rocket tab's Arm / Abort waiting for its second click
  stationText: "", // the Ground tab's typed ground-station position
  secondPort: "", // the second ground station's port, as picked
  copied: "", // which coordinate was just copied
  selfTestBusy: false,
  mapPack: "", // the chosen pack's id; "" is the first one, "none" is the grid
  map3d: false,
  mapFollow: true,
};

// The Map tab's data, fetched when it changes (not part of the view).
const maps = {
  packs: null as MapPack[] | null,
  ground: { rev: -1, points: [] as TrackPoint[], station: null as [number, number, number | null] | null },
  flight: { id: 0, points: [] as TrackPoint[] },
  busy: false,
};

let api: Api;
let view: View | null = null;
const live = new LivePlots(30);
// The browser tests (the ?ws= harness, never the app) read the chart data.
if (new URLSearchParams(location.search).has("ws")) (window as unknown as { live: LivePlots }).live = live;
const flight = new FlightPlots();
let trackMap: TrackMap | null = null;
const root = document.getElementById("app")!;

const send = (c: Command) => void api.send(c);
const pick = (what: Pick) => void api.pick(what).catch(() => {});

/** The tab on screen: the one picked, if this mode has it; else the mode's first. */
function current(v: View | null): Tab {
  const tabs = v?.mode.tabs ?? [];
  return tabs.includes(ui.tab) ? ui.tab : (tabs[0] ?? "status");
}

function set(patch: Partial<typeof ui>) {
  Object.assign(ui, patch);
  draw();
}

const CONFIRM_MS = 5000;
let confirmTimer = 0;

/** The first click of Arm or Abort. The second must come within 5 s. */
function askConfirm(confirm: typeof ui.confirm) {
  clearTimeout(confirmTimer);
  confirmTimer = window.setTimeout(() => set({ confirm: "" }), CONFIRM_MS);
  set({ confirm });
}

/** What a waiting confirm was decided on: any change of it drops the confirm. */
const confirmBasis = (v: View | null) => JSON.stringify([v?.mode.mode, v?.state?.[0], v?.ground.can_arm]);

// ---------------------------------------------------------------- pieces

const chip = (text: string, tone: Tone | null) => html`<span class="chip tone-${tone ?? "neutral"}">${text}</span>`;
/** A backend [text, tone] pair as a chip; nothing when absent. */
const toned = (x: Toned | null) => (x ? chip(x[0], x[1]) : nothing);

function rows(list: Row[]) {
  return html`<dl class="rows">
    ${list.map(
      (r) => html`<dt>${r.name}</dt>
        <dd>${r.chip ? chip(r.value, r.chip) : r.value}${r.hint ? html`<span class="help" data-tip=${r.hint}>?</span>` : nothing}</dd>`,
    )}
  </dl>`;
}

function card(title: string, body: unknown) {
  return html`<section class="card">
    <h2>${title}</h2>
    ${body}
  </section>`;
}

// ---------------------------------------------------------------- top bar

function selfTestButton(v: View) {
  const s = v.status.self_test_summary;
  const label = ui.selfTestBusy ? "Checking…" : s.label;
  return html`<button
    class="selftest ${s.ok ? "tone-good" : "tone-warn"}"
    aria-label="Run self-test. ${s.label}"
    title=${s.detail}
    ?disabled=${!v.link.open || ui.selfTestBusy}
    @click=${() => {
      set({ selfTestBusy: true });
      send({ cmd: "self_test" });
      window.setTimeout(() => set({ selfTestBusy: false }), 700);
    }}
  >${label}</button>`;
}

// Starts on arm and writes its CSV as it goes (no button to forget); Stop
// closes the file, and Save a copy writes it somewhere else too.
// In the top bar, so it shows from every tab; nothing while it waits for an arm.
function recordingBar(v: View) {
  const r = v.recording;
  if (r.phase === "waiting") return nothing;
  const tip = r.error ?? (r.path ? `Written to ${r.path} as it records` : r.text);
  return html`<div class="recording rec-${r.phase} ${r.error ? "rec-error" : ""}" data-testid="recording">
    ${r.phase === "recording" ? html`<span class="rec-dot" aria-hidden="true"></span>` : nothing}
    <span data-tip=${tip} data-testid="recording-text">${r.text}</span>
    ${r.can_stop ? html`<button class="danger small" @click=${() => send({ cmd: "recording_stop" })}>Stop</button>` : nothing}
    ${r.can_save ? html`<button class="small ${r.path ? "" : "primary"}" @click=${() => pick("flight_csv")}>Save a copy</button>` : nothing}
  </div>`;
}

function topbar(v: View) {
  const open = v.link.open;
  return html`<header class="topbar">
    <div class="brand"><img class="logo light" src=${logoBlue} alt="STAR" /><img class="logo dark" src=${logoWhite} alt="" /><span>STAR <b>Flight Computer</b></span></div>
    <label class="field-inline">
      <span>Port</span>
      <select
        aria-label="Port"
        ?disabled=${open}
        @change=${(e: Event) => send({ cmd: "select_port", port: (e.target as HTMLSelectElement).value })}
      >
        ${v.ports.map((p) => html`<option value=${p.dev} ?selected=${p.dev === v.port}>${p.label}</option>`)}
      </select>
    </label>
    <button class="ghost" ?disabled=${open} @click=${() => send({ cmd: "rescan" })}>Rescan</button>
    <button class=${open ? "" : "primary"} @click=${() => send({ cmd: open ? "disconnect" : "connect" })}>
      ${open ? "Disconnect" : "Connect"}
    </button>
    <span class="mode mode-${v.mode.mode}" data-testid="mode" data-tip=${v.mode.detail}>${v.mode.label}</span>
    ${toned(v.state)}
    ${v.mode.self_test ? selfTestButton(v) : nothing}
    ${recordingBar(v)}
    <span class="link-text ${v.link.heartbeat_lost ? "tone-text-bad" : ""}" role="status" data-tip=${v.link.text}>${v.link.short}</span>
  </header>`;
}

function tabs(v: View) {
  const on = current(v);
  return html`<nav class="tabs" role="tablist">
    ${v.mode.tabs.map(
      (t) => html`<button role="tab" aria-selected=${on === t ? "true" : "false"} @click=${() => {
        if (t === "map" && on !== "map") void loadPacks(); // a pack added since shows up
        set({ tab: t });
      }}>${TAB_NAMES[t]}</button>`,
    )}
  </nav>`;
}

// ---------------------------------------------------------------- status

function statusTab(s: StatusView) {
  return html`${s.note ? html`<p class="muted" data-testid="status-note">${s.note}</p>` : nothing}
    <div class="status-grid">
    <div class="col">
      ${card(
        "Health",
        html`<dl class="rows health" data-testid="health">
          ${s.health.map((h) => html`<dt>${h.name}</dt><dd class="tone-text-${h.tone ?? "neutral"}">${h.value}</dd>`)}
        </dl>
        ${s.health.length ? nothing : html`<p class="muted">Connect a board to see how it is.</p>`}`,
      )}
      <details class="card disclosure" data-testid="raw-values">
        <summary>Raw values (${s.raw.length})</summary>
        ${rows(s.raw)}
      </details>
      <details class="card disclosure" data-testid="board-info">
        <summary>Board</summary>
        ${rows(s.board)}
      </details>
    </div>
    <div class="col">
      ${s.self_test.length
        ? card(
            "Self-test",
            html`<ul class="selftest">
              ${s.self_test.map((r) => html`<li class=${s.self_test_summary.failed.includes(r.name) ? "failed" : ""}><span>${r.name}</span>${r.chip ? chip(r.value, r.chip) : html`<span class="muted">${r.value}</span>`}</li>`)}
            </ul>`,
          )
        : nothing}
      ${s.messages.length ? card("Board messages", html`<pre class="log">${s.messages.join("\n")}</pre>`) : nothing}
    </div>
  </div>`;
}

// ---------------------------------------------------------------- live

function heartbeatTable(rows: HeartbeatRow[]) {
  return html`<section class="chart-card heartbeats" data-testid="heartbeats">
    <header><h3>Idle heartbeats <span class="unit">newest first</span></h3></header>
    ${rows.length
      ? html`<div class="heartbeat-scroll"><table>
          <thead><tr><th>#</th><th>Uptime</th><th>Battery</th><th></th><th>Self-test</th><th>Radio, last send</th></tr></thead>
          <tbody>${rows.map(
            (r) => html`<tr><td>${r.n}</td><td>${r.uptime}</td><td>${r.battery}</td><td>${toned(r.battery_state)}</td><td>${r.chips}</td><td>${toned(r.radio)}</td></tr>`,
          )}</tbody>
        </table></div>`
      : html`<p class="muted">Waiting for the first heartbeat (about every 10 s in Idle).</p>`}
  </section>`;
}

/** The live charts. Drawn in one place only (the Live tab on the bench, the
 * Rocket tab on the ground): the plots move to wherever they are. */
function liveCharts(v: View) {
  const l = v.live;
  return html`<div class="live-charts" ?hidden=${!l.show_graphs}>
      ${l.plots.map(
        (p, i) => html`<section class="chart-card">
          <header>
            <h3>${p.title} <span class="unit">${p.unit}</span></h3>
            ${p.series.length > 1
              ? html`<span class="legend">${p.series.map((s, j) => html`<span><i style="background:var(--s${j})"></i>${s}</span>`)}</span>`
              : nothing}
          </header>
          <div class="chart" data-live=${i}></div>
        </section>`,
      )}`;
}

/** The bench board's stream: how often, and which sensors. */
function streamControls(v: View) {
  const l = v.live;
  return html`<label class="field-inline">
      <span>Stream rate</span>
      <select
        aria-label="Stream rate"
        data-tip="How often the board sends live readings."
        @change=${(e: Event) => send({ cmd: "set_stream", rate: Number((e.target as HTMLSelectElement).value), mask: l.mask })}
      >
        ${l.rates.map((r) => html`<option value=${r.value} ?selected=${r.value === l.rate}>${r.label}</option>`)}
      </select>
    </label>
    <div class="toggles">
      ${l.sensors.map(
        ([bit, name]) => html`<label class="toggle">
          <input type="checkbox" .checked=${(l.mask & bit) !== 0} @change=${() => send({ cmd: "set_stream", rate: l.rate, mask: l.mask ^ bit })} />
          <span>${name}</span>
        </label>`,
      )}
    </div>`;
}

function liveTab(v: View) {
  const l = v.live;
  return html`<div class="live-layout">
    <aside class="readings" data-testid="readings">
      <h4 class="side-title">${l.radio ? "Rocket's flight stages, as heard" : "Flight stages"}</h4>
      <ol class="stages" data-testid="stages">
        ${v.stages.map(
          (s) => html`<li class="stage ${s.status}" title=${s.how ? `${s.does}\nNext on: ${s.how}` : s.does}>${s.name}</li>`,
        )}
      </ol>
      <h4 class="side-title">Current readings</h4>
      ${ui.readings.map(
        (r) => html`<div class="reading ${r.stale ? "stale" : ""}">
          <div class="reading-label">${r.label}</div>
          <div class="reading-values">
            ${r.values.map(([n, val]) => html`<span>${n ? html`<i>${n}</i>` : nothing}<b>${val}</b></span>`)}
            ${r.unit ? html`<span class="unit">${r.unit}</span>` : nothing}
          </div>
        </div>`,
      )}
    </aside>
    <div class="live-main">
    <div class="toolbar">
      ${l.radio ? html`<span class="muted">The rocket's telemetry, as heard over the radio</span>` : streamControls(v)}
      <span class="spacer"></span>
      <button aria-pressed=${live.paused ? "true" : "false"} @click=${() => ((live.paused = !live.paused), draw())}>
        ${live.paused ? "Resume" : "Pause"}
      </button>
      <button class="ghost" @click=${() => live.clear()}>Clear</button>
    </div>
    ${l.error && !l.radio ? html`<p class="banner tone-bad">${l.error}</p>` : nothing}
    ${l.note ? html`<p class="notice-inline" data-testid="live-note">${l.note}</p>` : nothing}
    ${l.heartbeats ? heartbeatTable(l.heartbeats) : nothing}
    ${liveCharts(v)}
    </div>
    </div>
    </div>`;
}

// ---------------------------------------------------------------- config

function editor(f: FieldView) {
  const id = `cfg-${f.key}`;
  if (f.kind === "mask")
    return html`<div class="mask" role="group" aria-labelledby=${`${id}-label`}>
      ${f.options.map(
        (o) => html`<label class="toggle">
          <input type="checkbox" .checked=${(f.value & o.value) !== 0} @change=${() => send({ cmd: "config_toggle", key: f.key, bit: o.value })} />
          <span>${o.label}</span>
        </label>`,
      )}
    </div>`;
  if (f.kind === "select")
    return html`<select
      id=${id}
      @change=${(e: Event) => send({ cmd: "config_edit", key: f.key, text: (e.target as HTMLSelectElement).value })}
    >
      ${f.options.map((o) => html`<option value=${o.value} ?selected=${o.value === f.value}>${o.label}</option>`)}
    </select>`;
  // Number boxes are filled after rendering (syncInputs) so a box being typed
  // in is never overwritten by a view that is a keystroke behind.
  return html`<span class="num ${f.error ? "invalid" : ""}">
    <input
      id=${id}
      inputmode="decimal"
      autocomplete="off"
      spellcheck="false"
      data-text=${f.text}
      @input=${(e: Event) => send({ cmd: "config_edit", key: f.key, text: (e.target as HTMLInputElement).value })}
    />${f.unit ? html`<span class="suffix">${f.unit}</span>` : nothing}
  </span>`;
}

function configTab(c: ConfigView) {
  return html`<div class="toolbar">
      <button ?disabled=${!c.can_read} @click=${() => send({ cmd: "config_read" })}>Read from board</button>
      <button class="primary" ?disabled=${!c.can_write} data-tip="Use these settings now. Lost on reboot." @click=${() => send({ cmd: "config_apply" })}>Apply to board</button>
      <button class="primary" ?disabled=${!c.can_write} data-tip="Apply, and keep them across reboots." @click=${() => send({ cmd: "config_save" })}>Save to flash</button>
      <button ?disabled=${!c.can_revert} data-tip="Go back to the board's saved settings." @click=${() => send({ cmd: "config_revert" })}>Revert board to saved</button>
      <span class="spacer"></span>
      <button class="ghost" data-tip="Fill in the firmware defaults. Nothing is sent." @click=${() => send({ cmd: "config_defaults" })}>Load defaults</button>
      <button class="ghost" @click=${() => pick("config_import")}>Import…</button>
      <button class="ghost" @click=${() => pick("config_export")}>Export…</button>
    </div>
    <p class="banner tone-${c.banner_tone ?? "neutral"}" data-testid="config-banner">${c.banner}</p>
    <div class="config-layout">
      <div class="config-groups">
        ${c.groups.map(
          (g) => html`<section class="card">
            <h2>${g.title}</h2>
            <table class="settings">
              <thead><tr><th>Setting</th><th>New value</th><th>On the board</th></tr></thead>
              <tbody>
                ${g.fields.map(
                  (f) => html`<tr class=${f.differs ? "differs" : ""}>
                    <td>
                      <label for=${`cfg-${f.key}`} id=${`cfg-${f.key}-label`} data-tip=${f.help || nothing}>${f.label}</label>
                      ${f.help ? html`<span class="help" data-tip=${f.help}>?</span>` : nothing}
                    </td>
                    <td>${editor(f)}${f.error ? html`<div class="field-error">${f.error}</div>` : nothing}</td>
                    <td class="board">${f.board === null
                      ? "—"
                      : f.differs
                        ? html`<span class="differs-value">${f.board}</span>`
                        : html`<span class="same" title=${`The board runs ${f.board}`}>✓</span>`}</td>
                  </tr>`,
                )}
              </tbody>
            </table>
          </section>`,
        )}
      </div>
      <aside class="config-side">
        ${card(
          c.link_title,
          html`<p class="muted small">From the new values.</p>
            <ul class="verdicts" data-testid="link-verdicts">
              ${c.verdicts.map(([k, val, tone]) => html`<li class="tone-text-${tone}"><b>${k}</b> ${val}</li>`)}
            </ul>
            <details class="disclosure">
              <summary>Details</summary>
              <dl class="rows link-details">
                ${c.link.map(([k, val]) => html`<dt>${k}</dt><dd>${val}</dd>`)}
              </dl>
            </details>`,
        )}
        ${card(
          "Checks",
          html`<ul class="checks" data-testid="checks">
            ${c.issues.map((i) => html`<li class="tone-text-bad">✕ ${i}</li>`)}
            ${c.notes.map((n) => html`<li class="tone-text-warn">! ${n}</li>`)}
            ${!c.issues.length && !c.notes.length ? html`<li class="tone-text-good">✓ Every value is allowed.</li>` : nothing}
          </ul>`,
        )}
      </aside>
    </div>`;
}

// ---------------------------------------------------------------- ground

/** Compass rose: course over ground (solid arrow) and the bearing from the ground station to the rocket (dashed). */
function compass(g: GpsView) {
  const c = 70;
  const at = (deg: number, r: number) => [c + r * Math.sin((deg * Math.PI) / 180), c - r * Math.cos((deg * Math.PI) / 180)];
  const ticks = Array.from({ length: 36 }, (_, i) => {
    const deg = i * 10;
    const [x1, y1] = at(deg, i % 9 === 0 ? 50 : 55);
    const [x2, y2] = at(deg, 60);
    return html`<line class=${i % 9 === 0 ? "major" : ""} x1=${x1} y1=${y1} x2=${x2} y2=${y2}></line>`;
  });
  const labels = (["N", "E", "S", "W"] as const).map((n, i) => {
    const [x, y] = at(i * 90, 41);
    return html`<text x=${x} y=${y} class=${n === "N" ? "north" : ""}>${n}</text>`;
  });
  const arrow = (deg: number, cls: string) => {
    const [x, y] = at(deg, 52);
    const [lx, ly] = at(deg - 160, 10);
    const [rx, ry] = at(deg + 160, 10);
    return html`<g class=${cls}>
      <line x1=${c} y1=${c} x2=${x} y2=${y}></line>
      <polygon points="${x},${y} ${x + lx - c},${y + ly - c} ${x + rx - c},${y + ry - c}"></polygon>
    </g>`;
  };
  return html`<svg class="gps-compass" viewBox="0 0 140 140" role="img" aria-label="Course over ground ${g.course}">
    <circle cx=${c} cy=${c} r="60"></circle>
    ${ticks}${labels}
    ${g.bearing_deg !== null ? arrow(g.bearing_deg, "bearing") : nothing}
    ${g.course_deg !== null ? arrow(g.course_deg, "course") : nothing}
    <circle class="hub" cx=${c} cy=${c} r="3"></circle>
  </svg>`;
}

/** Tilt off vertical. The lean is drawn to the right: which compass way it leans is unknown (no magnetometer). */
function tiltGauge(g: GpsView) {
  const deg = g.tilt_deg ?? 0;
  return html`<svg class="gps-tilt" viewBox="0 0 140 140" role="img" aria-label="Tilt ${g.tilt}">
    <path class="arc" d="M 70 20 A 50 50 0 0 1 120 70"></path>
    ${[15, 30, 45, 60, 75].map((a) => {
      const r = (a * Math.PI) / 180;
      return html`<line class="tick" x1=${70 + 46 * Math.sin(r)} y1=${70 - 46 * Math.cos(r)} x2=${70 + 52 * Math.sin(r)} y2=${70 - 52 * Math.cos(r)}></line>`;
    })}
    <line class="vertical" x1="70" y1="12" x2="70" y2="128"></line>
    <line class="ground-line" x1="20" y1="128" x2="120" y2="128"></line>
    ${g.tilt_deg !== null
      ? html`<g class="rocket-body" transform="rotate(${deg.toFixed(1)} 70 110)">
          <path d="M70 34 L77 50 L77 104 L83 114 L57 114 L63 104 L63 50 Z"></path>
        </g>`
      : nothing}
  </svg>`;
}

/** Recent path, east/north metres from the first fix after arming, with range rings and the ground station. */
function trackPlot(track: [number, number][], g: GpsView) {
  if (track.length === 0) return html`<div class="gps-track empty muted">Track shows after the first fix once armed</div>`;
  const pts = [...track, ...(g.station_en ? [g.station_en] : [])];
  const raw = Math.max(20, ...pts.flat().map((v) => Math.abs(v))) * 1.15;
  const steps = [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000];
  const span = steps.find((s) => s >= raw) ?? raw;
  const c = 110;
  const k = 95 / span;
  const x = (e: number) => c + e * k;
  const y = (n: number) => c - n * k;
  const d = track.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)} ${y(p[1]).toFixed(1)}`).join(" ");
  const last = track[track.length - 1];
  const unit = (m: number) => (m >= 1000 ? `${m / 1000} km` : `${m} m`);
  const heading =
    g.course_deg !== null
      ? html`<line class="heading" x1=${x(last[0])} y1=${y(last[1])}
          x2=${x(last[0]) + 16 * Math.sin((g.course_deg * Math.PI) / 180)} y2=${y(last[1]) - 16 * Math.cos((g.course_deg * Math.PI) / 180)}></line>`
      : nothing;
  return html`<svg class="gps-track" viewBox="0 0 220 220" role="img" aria-label="Path since arming">
    <circle class="ring" cx=${c} cy=${c} r="95"></circle>
    <circle class="ring" cx=${c} cy=${c} r="47.5"></circle>
    <line class="axis" x1=${c} y1="10" x2=${c} y2="210"></line>
    <line class="axis" x1="10" y1=${c} x2="210" y2=${c}></line>
    <text class="north" x=${c} y="9">N</text>
    <text class="scale" x="214" y="214">${unit(span)} ring</text>
    <path d=${d}></path>
    <circle class="pad" cx=${c} cy=${c} r="3"></circle>
    ${g.station_en ? html`<rect class="station" x=${x(g.station_en[0]) - 4} y=${y(g.station_en[1]) - 4} width="8" height="8"><title>Ground station</title></rect>` : nothing}
    ${heading}
    <circle class="rocket" cx=${x(last[0]).toFixed(1)} cy=${y(last[1]).toFixed(1)} r="4.5"></circle>
  </svg>`;
}

function copyText(label: string, text: string) {
  void navigator.clipboard?.writeText(text).then(() => {
    set({ copied: label });
    setTimeout(() => ui.copied === label && set({ copied: "" }), 1200);
  });
}

function gpsCard(g: GroundView) {
  const s = g.gps;
  const coord = (label: string, v: string) =>
    html`<button class="coord" title="Copy" ?disabled=${!v} @click=${() => copyText(label, v)}>
      <span class="muted">${label}</span> ${v || "—"} <span class="copy">${ui.copied === label ? "copied" : "copy"}</span>
    </button>`;
  return card(
    "GPS & direction",
    html`<div class="gps-head">
        ${toned(s.fix)}
        <span>${s.sats} sats</span>
        <span class=${s.age_stale ? "stale" : "muted"}>${s.age}</span>
      </div>
      <div class="gps-coords">
        ${coord("lat", s.lat)} ${coord("lon", s.lon)}
        ${s.lat ? html`<button class="coord" @click=${() => copyText("both", `${s.lat}, ${s.lon}`)}>${ui.copied === "both" ? "copied" : "copy both"}</button>` : nothing}
      </div>
      <div class="gps-dials">
        <figure>
          ${compass(s)}
          <figcaption>
            <b>${s.course}</b> course over ground
            <span class="muted">direction of travel from GPS, not where the nose points</span>
          </figcaption>
        </figure>
        <figure>
          ${tiltGauge(s)}
          <figcaption>
            <b>${s.tilt}</b>
            <span class="muted">${s.tilt_note}. Lean direction unknown (no magnetometer).</span>
          </figcaption>
        </figure>
      </div>
      <dl class="rows rocket-facts">
        <dt>Altitude</dt><dd>${s.alt || "—"}</dd>
        <dt>Ground speed</dt><dd>${s.speed}</dd>
        <dt>Vertical speed</dt><dd>${s.vspeed}</dd>
        ${s.station_set
          ? html`<dt>From station</dt>
              <dd>${s.bearing_deg !== null ? `${s.bearing_deg.toFixed(0).padStart(3, "0")}°, ` : ""}${s.range || "—"}</dd>
              <dt>Elevation</dt><dd>${s.elevation || "—"}</dd>`
          : nothing}
      </dl>
      ${trackPlot(g.track, s)}
      <div class="gps-station">
        <div class="muted">Ground station ${s.station_set ? html`<span class="place">${s.station}</span>` : "not set"}</div>
        <div class="gps-station-row">
          <button ?disabled=${!s.has_fix} @click=${() => send({ cmd: "ground_station_from_fix" })}>Use rocket's fix</button>
          <input placeholder="lat, lon[, alt m]" .value=${ui.stationText}
            @input=${(e: Event) => (ui.stationText = (e.target as HTMLInputElement).value)}
            @keydown=${(e: KeyboardEvent) => e.key === "Enter" && send({ cmd: "ground_station_set", text: ui.stationText })} />
          <button @click=${() => send({ cmd: "ground_station_set", text: ui.stationText })}>Set</button>
          ${s.station_set ? html`<button class="ghost" @click=${() => send({ cmd: "ground_station_clear" })}>Clear</button>` : nothing}
        </div>
        ${s.station_error ? html`<p class="stale">${s.station_error}</p>` : nothing}
      </div>`,
  );
}

/** The ground stations: each one's reception, the second station's port, which one arms, the radio log. */
function stationsCard(g: GroundView, v: View) {
  const free = v.ports.filter((p) => p.dev !== v.port);
  const pickPort = ui.secondPort && free.some((p) => p.dev === ui.secondPort) ? ui.secondPort : (free[0]?.dev ?? "");
  const replaying = g.replay !== null;
  return card(
    "Ground stations",
    html`<div data-testid="stations">
      ${g.stations.length
        ? html`<table class="ground-table stations-table">
            <thead><tr><th>Station</th><th>Heard</th><th>Share</th><th title="Frames no other station heard">Alone</th><th>Signal</th><th>Last</th><th></th></tr></thead>
            <tbody>${g.stations.map(
              (s, i) => html`<tr>
                <td title=${s.port}>${s.name}${s.arms ? html` <span class="chip tone-warn" title="Arm and Abort go out on this station">arms</span>` : nothing}</td>
                <td>${s.heard}</td><td>${s.share}</td>
                <td>${s.alone}</td>
                <td>${s.signal}</td>
                <td class=${s.stale ? "stale" : ""}>${s.last}</td>
                <td>${!replaying && (s.name === "yagi" || s.name === "monopole")
                  ? html`<button class="ghost" title="Tell this Heltec which antenna it is on"
                      @click=${() => send({ cmd: "station_antenna", second: i === 1, antenna: s.name === "yagi" ? 0 : 1 })}>
                      Set ${s.name === "yagi" ? "monopole" : "yagi"}</button>`
                  : nothing}</td>
              </tr>`,
            )}</tbody>
          </table>`
        : html`<p class="muted">No frames yet.</p>`}
      ${g.merged ? html`<p data-testid="merged">${g.merged}</p>` : nothing}
      ${replaying
        ? html`<div class="ground-actions">
            <span>Replaying ${g.replay}</span>
            ${[1, 4, 16].map((x) => html`<button class="ghost" @click=${() => send({ cmd: "ground_replay_speed", speed: x })}>${x}x</button>`)}
            <button @click=${() => send({ cmd: "ground_replay_stop" })}>Stop</button>
          </div>`
        : html`<div class="ground-actions">
            ${g.second.open
              ? html`<span class="muted">Second station: ${g.second.text}</span>
                  <button @click=${() => send({ cmd: "station_disconnect" })}>Disconnect it</button>`
              : html`<label>Second station
                    <select .value=${pickPort} @change=${(e: Event) => set({ secondPort: (e.target as HTMLSelectElement).value })}>
                      ${free.map((p) => html`<option value=${p.dev} ?selected=${p.dev === pickPort}>${p.label}</option>`)}
                    </select>
                  </label>
                  <button ?disabled=${!pickPort} @click=${() => send({ cmd: "station_connect", port: pickPort })}>Connect</button>`}
          </div>`}
      ${g.second.mismatch.length
        ? html`<div class="notice-inline tone-text-bad">
            <p>The stations' radio settings differ, so one of them cannot hear the rocket:</p>
            <ul>${g.second.mismatch.map((m) => html`<li>${m}</li>`)}</ul>
            <button @click=${() => send({ cmd: "station_copy_radio" })}>Give the second station the first one's settings</button>
          </div>`
        : nothing}
      ${g.log_file ? html`<p class="muted">Radio log: ${g.log_file}</p>` : nothing}
      ${replaying ? nothing : html`<div class="ground-actions">${replayButton(v)}${v.mode.can_replay ? nothing : html`<span class="muted">${v.mode.replay_note}</span>`}</div>`}
    </div>`,
  );
}

/** Ground mode's one tab: the rocket as heard. State and Arm on top; its
 * telemetry beside where it is; then the stations, its last report and the frames. */
function rocketTab(g: GroundView, v: View) {
  const [said, tone] = g.rocket ?? ["No rocket yet", "neutral"];
  return html`<div class="rocket-tab" data-testid="rocket">
    <div class="rocket-top">
      ${card(
        "Rocket",
        html`<div class="rocket-head">
            <div class="rocket-state tone-${tone}">${said}</div>
            <ol class="stages" data-testid="stages">
              ${v.stages.map((s) => html`<li class="stage ${s.status}" title=${s.how ? `${s.does}\nNext on: ${s.how}` : s.does}>${s.name}</li>`)}
            </ol>
          </div>
          <dl class="rows rocket-facts">
            <dt>Last heard</dt><dd class=${g.heard_stale ? "stale" : ""}>${g.heard}</dd>
            <dt>Signal</dt><dd>${g.signal}</dd>
            <dt>Battery</dt><dd>${g.battery}</dd>
            <dt title="The rocket's own launch/apogee/landing detection. Launch ends Abort; nothing fires on any of them.">Detected</dt>
            <dd data-testid="detected">${g.detected.length ? g.detected.join(" · ") : html`<span class="muted">nothing yet</span>`}</dd>
          </dl>
          <div class="ground-actions">
            ${ui.confirm
              ? html`<button class="danger" ?disabled=${!g.can_arm || (ui.confirm === "arm" && g.busy)}
                      @click=${() => (send({ cmd: ui.confirm === "arm" ? "ground_arm" : "ground_abort" }), set({ confirm: "" }))}>
                    ${ui.confirm === "arm" ? "Confirm: arm the rocket" : "Confirm: abort"}
                  </button>
                  <button class="ghost" @click=${() => set({ confirm: "" })}>Cancel</button>`
              : html`<button class="arm" ?disabled=${g.busy || !g.can_arm} @click=${() => askConfirm("arm")}>Arm</button>
                  <button ?disabled=${!g.can_arm} @click=${() => askConfirm("abort")}
                    title="Ends the log and returns the rocket to Idle. Only until it launches: then the rocket ignores it.">Abort</button>`}
          </div>
          <p class="muted" data-testid="arm-via">${g.arm_via}</p>
          ${g.command
            ? html`<p class=${g.busy ? "arm-progress" : "arm-outcome"} data-testid="ground-command">${g.command}</p>`
            : nothing}`,
      )}
    </div>
    <div class="rocket-mid">
      <div class="rocket-plots">
        ${v.live.note ? html`<p class="notice-inline" data-testid="live-note">${v.live.note}</p>` : nothing}
        ${liveCharts(v)}
      </div>
      <div class="rocket-gps">${gpsCard(g)}</div>
    </div>
    <div class="rocket-bottom">
      ${stationsCard(g, v)}
      ${card(
        "Status report",
        g.chips.length
          ? html`<table class="ground-table">
                <thead><tr><th>Chip</th><th>Result</th><th>What was read</th><th>When</th></tr></thead>
                <tbody>${g.chips.map(
                  (r) => html`<tr><td>${r.name}</td><td>${toned(r.result)}</td><td>${r.words}</td><td>${r.when === "boot" ? "boot only" : "live"}</td></tr>`,
                )}</tbody>
              </table>
              <table class="ground-table">
                <thead><tr><th>Input</th><th>Reading</th><th>Counts</th></tr></thead>
                <tbody>${g.adc.map((r) => {
                  const reading = r.value || r.pin_v;
                  const pin = r.value ? html`<span class="muted"> ${r.pin_v} at the pin</span>` : nothing;
                  return html`<tr><td>${r.name}</td><td>${reading}${pin}</td><td class="muted">${r.counts}</td></tr>`;
                })}</tbody>
              </table>`
          : html`<p class="muted">Waiting for the rocket's first Status report (after each heartbeat, ~10 s in Idle).</p>`,
      )}
      ${card(
        "Heard, newest first",
        html`<div class="ground-log"><table class="ground-table">
          <thead><tr><th>Time</th><th>Heard by</th><th>Frame</th><th>Seq</th><th>Signal</th><th></th></tr></thead>
          <tbody>${g.log.map(
            (r) => html`<tr class=${r.kind === "Gap" ? "gap" : ""}>
              <td class="nowrap">${r.t}</td><td>${r.station}</td>
              <td class="nowrap">${r.kind}${r.count > 1 ? html` <b>×${r.count}</b>` : nothing}</td>
              <td class="nowrap">${r.count > 1 ? `${r.seq}–${r.seq_last}` : r.count ? r.seq : ""}</td>
              <td class="nowrap">${r.rssi}</td><td>${r.summary}</td></tr>`,
          )}</tbody>
        </table></div>`,
      )}
    </div>
  </div>`;
}

// ---------------------------------------------------------------- map

function mapPack(): MapPack | null {
  if (!maps.packs || ui.mapPack === "none") return null;
  return maps.packs.find((p) => p.id === ui.mapPack) ?? maps.packs[0] ?? null;
}

function mapPoints(v: View): TrackPoint[] {
  return v.mode.map_track === "ground" ? maps.ground.points : maps.flight.points;
}

function mapTab(v: View) {
  const packs = maps.packs ?? [];
  const pack = mapPack();
  const track =
    v.mode.map_track === "ground"
      ? "Track: the rocket's GPS, as heard over the radio"
      : v.flights.shown
        ? "Track: the flight open on the Flights tab"
        : "Track: open a flight on the Flights tab to draw it";
  return html`<div class="toolbar">
      <span class="muted" data-testid="map-track">${track}</span>
      <label class="field-inline">
        <span>Map</span>
        <select aria-label="Map pack" @change=${(e: Event) => set({ mapPack: (e.target as HTMLSelectElement).value })}>
          ${packs.map((p) => html`<option value=${p.id} ?selected=${pack?.id === p.id}>${p.name}${p.terrain ? "" : " (no terrain)"}</option>`)}
          <option value="none" ?selected=${!pack}>No map (grid)</option>
        </select>
      </label>
      <span class="map-view" role="group" aria-label="View">
        <button aria-pressed=${ui.map3d ? "false" : "true"} @click=${() => set({ map3d: false })}>2D</button>
        <button aria-pressed=${ui.map3d ? "true" : "false"} @click=${() => set({ map3d: true })}>3D</button>
      </span>
      <label class="toggle" title="Keep the newest fix in the middle as it arrives">
        <input type="checkbox" .checked=${ui.mapFollow} @change=${(e: Event) => set({ mapFollow: (e.target as HTMLInputElement).checked })} />
        <span>Follow</span>
      </label>
      <button @click=${() => trackMap?.fit()}>Fit</button>
    </div>
    <p class="muted" data-testid="map-summary">${summary(mapPoints(v))}</p>
    ${maps.packs && !packs.length
      ? html`<p class="notice-inline">
          No map packs installed, so the track is drawn on a grid. Make one with internet before the trip:
          <code>python3 scripts/make_map_pack.py --name FAR --center 35.3466,-117.8085 --radius-km 15</code>
        </p>`
      : nothing}
    ${ui.map3d && !pack?.terrain ? html`<p class="muted">3D without terrain: the ground is flat, and the path is drawn from the height of its first fix.</p>` : nothing}
    <div class="map" data-testid="map"></div>`;
}

async function loadPacks() {
  maps.packs = await api.mapPacks().catch(() => []);
  draw();
}

/** Fetch whichever track changed, then bring the map up to date (Map tab only). */
async function syncMap(v: View) {
  if (current(v) !== "map") return;
  if (maps.packs === null) {
    maps.packs = [];
    void loadPacks();
    return;
  }
  if (!maps.busy) {
    maps.busy = true;
    try {
      let fetched = false;
      if (v.mode.map_track === "ground" && v.ground.track_rev !== maps.ground.rev) {
        const t = await api.groundTrack();
        maps.ground = { rev: t?.rev ?? v.ground.track_rev, points: t?.points ?? [], station: t?.station ?? null };
        fetched = true;
      }
      const id = v.flights.shown?.plot_id ?? 0;
      if (v.mode.map_track === "flight" && id !== maps.flight.id) {
        const p = id ? await api.flightPlot() : null;
        maps.flight = { id, points: p?.id === id ? p.track : [] };
        fetched = true;
      }
      if (fetched) return drawSoon(); // the summary line too; the next draw syncs the map
    } finally {
      maps.busy = false;
    }
  }
  const el = root.querySelector<HTMLElement>("[data-testid=map]");
  if (!el) return;
  if (!trackMap) {
    const { TrackMap } = await import("./map"); // MapLibre is most of the bundle: load it on first use
    trackMap ??= new TrackMap((pack, file, offset, length) => api.mapRead(pack, file, offset, length));
    if (new URLSearchParams(location.search).has("ws")) (window as unknown as { trackMap: TrackMap }).trackMap = trackMap;
  }
  const station = v.mode.map_track === "ground" ? maps.ground.station : null;
  trackMap.sync(el, { pack: mapPack(), points: mapPoints(v), threeD: ui.map3d, follow: ui.mapFollow, station });
}

// ---------------------------------------------------------------- flights

/** Play a ground station's radio log back: only with no board connected. */
function replayButton(v: View) {
  return html`<button
    class="ghost"
    data-tip=${v.mode.can_replay ? "Play a ground station's radio log back through the Rocket tab" : v.mode.replay_note}
    ?disabled=${!v.mode.can_replay}
    @click=${() => (pick("radio_log"), set({ tab: "rocket" }))}
  >Replay a radio log…</button>`;
}

function flightsTab(f: FlightsView, v: View) {
  const sel = f.entries.find((e) => e.session === ui.selected) ?? null;
  const openRow = (s: number, downloaded: boolean) =>
    send(downloaded ? { cmd: "flight_open", session: s } : { cmd: "flight_download", session: s });
  return html`<div class="toolbar">
      <label class="field-inline">
        <span>Card</span>
        <select
          aria-label="Card"
          ?disabled=${f.busy}
          @change=${(e: Event) => send({ cmd: "flight_card", card: Number((e.target as HTMLSelectElement).value) })}
        >
          ${f.cards.map((c, i) => html`<option value=${i} ?selected=${i === f.card}>${c}</option>`)}
        </select>
      </label>
      <button ?disabled=${!f.can_refresh} @click=${() => send({ cmd: "flights_refresh" })}>Refresh</button>
      <button class="primary" ?disabled=${!f.can_download || !sel} @click=${() => sel && send({ cmd: "flight_download", session: sel.session })}>
        ${sel?.downloaded ? "Download again" : "Download"}
      </button>
      ${f.busy ? html`<button @click=${() => send({ cmd: "flight_cancel" })}>Cancel</button>` : nothing}
      <button ?disabled=${!sel?.downloaded} @click=${() => sel && send({ cmd: "flight_open", session: sel.session })}>View</button>
      <button ?disabled=${!sel?.downloaded} @click=${() => sel && send({ cmd: "flight_reveal", session: sel.session })}>Show in folder</button>
      <span class="spacer"></span>
      <button class="ghost" @click=${() => pick("flight_folder")}>Open a downloaded flight…</button>
      ${replayButton(v)}
      <button
        title="Writes 16 KB to the card's spare area below the log, reads it back and compares. Flights are not touched."
        ?disabled=${!f.can_check}
        @click=${() => send({ cmd: "flight_check_card" })}
      >Test card</button>
      <button class="danger" ?disabled=${!f.can_wipe} @click=${() => set({ wipeOpen: true, wipeText: "" })}>Wipe card…</button>
    </div>
    <p class="muted" data-testid="flights-summary">${f.summary}</p>
    ${f.card_check ? html`<p class="muted" data-testid="card-check">${f.card_check}</p>` : nothing}
    ${f.progress
      ? html`<div class="progress" role="progressbar" aria-valuenow=${Math.round(f.progress.fraction * 100)} aria-valuemin="0" aria-valuemax="100">
          <div style="width:${(f.progress.fraction * 100).toFixed(1)}%"></div>
          <span>${f.progress.text}</span>
        </div>`
      : nothing}
    <section class="card flush">
      <table class="flights">
        <thead><tr><th>Flight</th><th>Started (UTC)</th><th>Length</th><th>Size</th><th>On this computer</th><th></th></tr></thead>
        <tbody>
          ${f.entries.length
            ? f.entries.map(
                (e) => html`<tr
                  class=${e.session === ui.selected ? "selected" : ""}
                  aria-selected=${e.session === ui.selected ? "true" : "false"}
                  @click=${() => set({ selected: e.session })}
                  @dblclick=${() => openRow(e.session, e.downloaded)}
                >
                  <td><b>${e.name}</b></td><td>${e.started}</td><td>${e.length}</td><td>${e.size}</td>
                  <td>${e.downloaded ? chip("downloaded", "good") : nothing}</td>
                  <td class="row-action">
                    ${e.downloaded
                      ? html`<button class="small" aria-label=${`View ${e.name}`}
                          @click=${(ev: Event) => (ev.stopPropagation(), set({ selected: e.session }), send({ cmd: "flight_open", session: e.session }))}>View</button>`
                      : nothing}
                  </td>
                </tr>`,
              )
            : html`<tr class="empty"><td colspan="6">No flights listed.</td></tr>`}
        </tbody>
      </table>
    </section>
    ${f.shown
      ? html`<div class="shown">
          <p data-testid="flight-detail">${f.shown.detail}</p>
          ${f.shown.warnings.map(([w, tone]) => html`<p class="banner tone-${tone}">${w}</p>`)}
          <p class="muted small">
            Files: <a href="#" @click=${(e: Event) => (e.preventDefault(), send({ cmd: "flight_reveal", session: null }))}>${f.shown.folder}</a>
            · drag to zoom, double-click to reset
          </p>
        </div>`
      : html`<p class="muted">Download a flight, or press View on a downloaded one, to plot it.</p>`}
    <div class="flight-charts" ?hidden=${!f.shown}>
      ${[0, 1, 2].map(
        (i) => html`<section class="chart-card"><header><h3 data-flight-title=${i}></h3><span class="legend" data-flight-legend=${i}></span></header><div class="chart" data-flight=${i}></div></section>`,
      )}
    </div>
    ${ui.wipeOpen ? wipeDialog(f) : nothing}`;
}

function wipeDialog(f: FlightsView) {
  const ok = ui.wipeText.trim() === f.wipe_word;
  return html`<div class="overlay">
    <div class="dialog" role="dialog" aria-modal="true" aria-labelledby="wipe-title">
      <h2 id="wipe-title">Wipe card</h2>
      <p>${f.wipe_warning}</p>
      <label class="stack">
        <span>Type ${f.wipe_word} to confirm</span>
        <input autofocus .value=${ui.wipeText} @input=${(e: Event) => set({ wipeText: (e.target as HTMLInputElement).value })} />
      </label>
      <div class="actions">
        <button @click=${() => set({ wipeOpen: false })}>Cancel</button>
        <button class="danger" ?disabled=${!ok} @click=${() => (send({ cmd: "flight_wipe", confirm: ui.wipeText }), set({ wipeOpen: false, selected: null }))}>Wipe</button>
      </div>
    </div>
  </div>`;
}

function noticeDialog(v: View) {
  const n = v.notices[0];
  if (!n) return nothing;
  return html`<div class="overlay">
    <div class="dialog" role="alertdialog" aria-modal="true" aria-labelledby="notice-title">
      <h2 id="notice-title">${n.title}</h2>
      <p class="pre">${n.text}</p>
      <div class="actions"><button class="primary" @click=${() => send({ cmd: "dismiss_notice" })}>OK</button></div>
    </div>
  </div>`;
}

// ---------------------------------------------------------------- the page

function page(v: View): TemplateResult {
  // Every tab stays in the page (hidden when not shown) so the charts keep
  // their data and canvas across tab switches.
  // Only this mode's tabs: a tab it lacks is never on screen (the window
  // falls back to the mode's first tab, so a mode change never leaves a blank page).
  // A mode's tabs only: the others are not in the page at all, so nothing of
  // theirs (the live charts, a note) is drawn twice.
  const on = current(v);
  const has = (t: Tab) => v.mode.tabs.includes(t);
  return html`${topbar(v)}${tabs(v)}
    <main>
      ${has("status") ? html`<div class="panel" ?hidden=${on !== "status"}>${statusTab(v.status)}</div>` : nothing}
      ${has("live") ? html`<div class="panel live" ?hidden=${on !== "live"}>${liveTab(v)}</div>` : nothing}
      ${has("config") ? html`<div class="panel" ?hidden=${on !== "config"}>${configTab(v.config)}</div>` : nothing}
      ${has("flights") ? html`<div class="panel" ?hidden=${on !== "flights"}>${flightsTab(v.flights, v)}</div>` : nothing}
      ${has("rocket") ? html`<div class="panel" ?hidden=${on !== "rocket"}>${rocketTab(v.ground, v)}</div>` : nothing}
      <div class="panel map-panel" ?hidden=${on !== "map"}>${mapTab(v)}</div>
    </main>
    ${noticeDialog(v)}`;
}

function syncInputs() {
  for (const el of root.querySelectorAll<HTMLInputElement>("input[data-text]")) {
    const text = el.dataset.text ?? "";
    if (el !== document.activeElement && el.value !== text) el.value = text;
  }
}

async function showFlight(id: number) {
  // No Flights panel in this mode: drop the charts, so they are drawn afresh
  // into the panel when it is back.
  if (!id || !root.querySelector("[data-flight]")) return flight.destroy();
  if (id === flight.shownId) return;
  const plot = await api.flightPlot();
  if (!plot || plot.id !== id) return;
  plot.charts.forEach((c, i) => {
    root.querySelector(`[data-flight-title="${i}"]`)!.innerHTML = `${c.title} <span class="unit">${c.unit}</span>`;
    root.querySelector(`[data-flight-legend="${i}"]`)!.innerHTML =
      c.lines.length > 1 ? c.lines.map((l, j) => `<span><i style="background:var(--s${j})"></i>${l.name}</span>`).join("") : "";
  });
  flight.render(plot, [...root.querySelectorAll<HTMLElement>("[data-flight]")]);
}

let drawQueued = false;
function drawSoon() {
  if (drawQueued) return;
  drawQueued = true;
  requestAnimationFrame(() => {
    drawQueued = false;
    draw();
  });
}

function draw() {
  if (!view) return;
  render(page(view), root);
  syncInputs();
  live.mount(view.live.plots, [...root.querySelectorAll<HTMLElement>("[data-live]")]);
  void showFlight(view.flights.shown?.plot_id ?? 0);
  void syncMap(view);
}

/** Hover text for anything with `data-tip`. Drawn here because WebView2 does
 * not reliably show native `title` tooltips. */
function tooltips(): void {
  const tip = document.createElement("div");
  tip.className = "tooltip";
  tip.setAttribute("role", "tooltip");
  document.body.append(tip);
  let shown: Element | null = null;
  const hide = () => {
    shown = null;
    tip.classList.remove("show");
  };
  document.addEventListener("mouseover", (e) => {
    const el = (e.target as Element).closest?.("[data-tip]");
    if (el === shown) return;
    if (!el) return hide();
    shown = el;
    tip.textContent = el.getAttribute("data-tip");
    tip.classList.add("show");
    const r = el.getBoundingClientRect();
    const w = tip.offsetWidth;
    const h = tip.offsetHeight;
    const left = Math.min(Math.max(8, r.left + r.width / 2 - w / 2), innerWidth - w - 8);
    const below = r.bottom + 6 + h < innerHeight - 8;
    tip.style.left = `${left}px`;
    tip.style.top = `${below ? r.bottom + 6 : r.top - 6 - h}px`;
  });
  document.addEventListener("mousedown", hide);
  document.addEventListener("scroll", hide, true);
}

async function main() {
  try {
    api = await connect();
  } catch (e) {
    root.innerHTML = `<p class="fatal">${(e as Error).message}</p>`;
    return;
  }
  root.replaceChildren(); // the "Starting…" placeholder; lit appends to what is there
  await api.listen({
    view: (v) => {
      if (ui.confirm && confirmBasis(v) !== confirmBasis(view)) ui.confirm = "";
      view = v;
      draw();
    },
    live: (b) => {
      live.push(b);
      // Batches come ~30 a second; redraw the readings once per frame at
      // most, and only while the Live tab is showing.
      ui.readings = b.readings;
      if (current(view) === "live") drawSoon();
    },
  });
  const v = await api.view();
  if (v && !view) {
    view = v;
    draw();
  }
  document.addEventListener("focusout", () => setTimeout(syncInputs));
  tooltips();
}

void main();
