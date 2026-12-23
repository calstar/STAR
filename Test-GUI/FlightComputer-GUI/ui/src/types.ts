// The backend's view and commands, as they arrive over IPC. Mirrors the Rust
// structs in src/backend (serde's JSON shapes: tuples are arrays, enums are
// snake_case strings). Nothing here is computed: the window renders these.

export type Tone = "neutral" | "good" | "warn" | "bad" | "info";
/** A word and the tone it is shown in. */
export type Toned = [string, Tone];

export interface Notice {
  title: string;
  text: string;
}

export interface Row {
  name: string;
  value: string;
  chip: Tone | null;
  hint: string | null;
}

export interface SelfTestSummary {
  /** Every chip passed: the only time the button is green. */
  ok: boolean;
  label: string;
  /** One line per chip that did not pass. */
  detail: string;
  /** Names (as in self_test) of the chips that did not pass. */
  failed: string[];
}

export interface StatusView {
  /** One line per subsystem, first. */
  health: { name: string; value: string; tone: Tone | null }[];
  /** Every row as sent, named for people (a closed disclosure). */
  raw: Row[];
  /** Firmware, board ID, uptime, USB frames. */
  board: Row[];
  self_test: Row[];
  self_test_summary: SelfTestSummary;
  messages: string[];
  /** Ground mode: what was left out of the table, and why. */
  note: string | null;
}

export interface PlotSpec {
  title: string;
  unit: string;
  series: string[];
}

export interface LiveView {
  rate: number;
  rates: Opt[];
  mask: number;
  sensors: [number, string][];
  error: string | null;
  plots: PlotSpec[];
  window_s: number;
  /** SELF_TEST and IDLE: the Idle heartbeats, newest first. */
  heartbeats: HeartbeatRow[] | null;
  show_graphs: boolean;
  /** Ground mode: the rocket's telemetry over the radio; no stream controls. */
  radio: boolean;
  /** Why the charts are empty, when they are. */
  note: string | null;
}

export interface Opt {
  value: number;
  label: string;
}

export interface FieldView {
  key: string;
  label: string;
  kind: "select" | "number" | "mask";
  value: number;
  text: string;
  unit: string;
  options: Opt[];
  help: string;
  board: string | null;
  differs: boolean;
  error: string | null;
}

export interface ConfigView {
  groups: { title: string; fields: FieldView[] }[];
  banner: string;
  banner_tone: Tone | null;
  link: [string, string][];
  /** Telemetry, Abort, Range: the link's verdicts, first. */
  verdicts: [string, string, Tone][];
  link_title: string;
  issues: string[];
  notes: string[];
  can_read: boolean;
  can_write: boolean;
  can_revert: boolean;
}

export interface EntryView {
  session: number;
  name: string;
  started: string;
  length: string;
  size: string;
  downloaded: boolean;
}

export interface FlightsView {
  summary: string;
  entries: EntryView[];
  busy: boolean;
  can_refresh: boolean;
  can_download: boolean;
  can_wipe: boolean;
  progress: { fraction: number; text: string } | null;
  wipe_warning: string;
  wipe_word: string;
  shown: { plot_id: number; detail: string; warnings: Toned[]; folder: string } | null;
  root: string;
  can_check: boolean;
  card: number;
  cards: string[];
  card_check: string;
}

export type Tab = "status" | "live" | "config" | "flights" | "rocket" | "map";

/** What is connected (backend `Mode`), and what the window shows for it. */
export interface ModeView {
  mode: "none" | "bench" | "ground";
  label: string;
  detail: string;
  /** The tabs to show, in order; the first is the fallback. */
  tabs: Tab[];
  self_test: boolean;
  can_replay: boolean;
  replay_note: string;
  map_track: "ground" | "flight";
}

export interface View {
  ports: { dev: string; label: string }[];
  port: string;
  link: { open: boolean; ready: boolean; text: string; short: string; heartbeat_lost: boolean; station: boolean };
  mode: ModeView;
  state: Toned | null;
  notices: Notice[];
  status: StatusView;
  stages: Stage[];
  live: LiveView;
  config: ConfigView;
  flights: FlightsView;
  ground: GroundView;
  recording: RecordingView;
}

export interface RecordingView {
  phase: "waiting" | "recording" | "stopped";
  text: string;
  /** The CSV being written as it records (Documents/STAR Flights/Flight data ….csv). */
  path: string | null;
  /** Writing the file failed: the recording is in memory only. */
  error: string | null;
  can_stop: boolean;
  can_save: boolean;
}

/** The `live` event: samples since the last one. `y` has a value per line of chart `plot`. */
export interface Batch {
  points: { plot: number; t: number; y: (number | null)[] }[];
  session: number;
  readings: Reading[];
}

export interface FlightPlot {
  id: number;
  charts: { title: string; unit: string; lines: { name: string; x: number[]; y: number[] }[] }[];
  events: [number, string][];
  x_label: string;
  /** GNSS fixes for the Map tab (state is 255: the log does not carry it). */
  track: TrackPoint[];
}

export type Command =
  | { cmd: "rescan" }
  | { cmd: "select_port"; port: string }
  | { cmd: "connect" }
  | { cmd: "disconnect" }
  | { cmd: "set_stream"; rate: number; mask: number }
  | { cmd: "config_edit"; key: string; text: string }
  | { cmd: "config_toggle"; key: string; bit: number }
  | { cmd: "config_read" }
  | { cmd: "config_apply" }
  | { cmd: "config_save" }
  | { cmd: "config_revert" }
  | { cmd: "config_defaults" }
  | { cmd: "flights_refresh" }
  | { cmd: "flight_download"; session: number }
  | { cmd: "flight_cancel" }
  | { cmd: "recording_stop" }
  | { cmd: "flight_open"; session: number }
  | { cmd: "flight_reveal"; session: number | null }
  | { cmd: "flight_wipe"; confirm: string }
  | { cmd: "flight_check_card" }
  | { cmd: "flight_card"; card: number }
  | { cmd: "dismiss_notice" }
  | { cmd: "ground_arm" }
  | { cmd: "ground_abort" }
  | { cmd: "ground_station_from_fix" }
  | { cmd: "ground_station_set"; text: string }
  | { cmd: "ground_station_clear" }
  | { cmd: "self_test" }
  | { cmd: "station_connect"; port: string }
  | { cmd: "station_disconnect" }
  | { cmd: "station_antenna"; second: boolean; antenna: number }
  | { cmd: "station_copy_radio" }
  | { cmd: "ground_replay_speed"; speed: number }
  | { cmd: "ground_replay_stop" };

/** Native file dialogs (Rust side); the chosen path goes straight to the backend. */
export type Pick = "config_import" | "config_export" | "flight_folder" | "flight_csv" | "radio_log";

/** A box of current values on the Live tab (see live.rs `Reading`). */
export interface Reading {
  label: string;
  values: [string, string][];
  unit: string;
  stale: boolean;
}

/** One Idle heartbeat on the Live tab (see heartbeats.rs). */
export interface HeartbeatRow {
  n: number;
  uptime: string;
  battery: string;
  battery_state: Toned | null;
  chips: string;
  radio: Toned | null;
}

/** A flight stage on the Live tab's side panel (see stages.rs). */
export interface Stage {
  name: string;
  does: string;
  status: "done" | "current" | "next" | "later";
  how: string | null;
}

/** The Rocket tab: a ground station's view of the rocket (see ground.rs). */
export interface GroundView {
  show: boolean;
  rocket: Toned | null;
  heard: string;
  heard_stale: boolean;
  signal: string;
  battery: string;
  adc: { name: string; counts: number; pin_v: string; value: string }[];
  chips: { name: string; result: Toned; value: string; expected: string; words: string; when: string }[];
  telemetry: string;
  place: string;
  where_note: string;
  track: [number, number][];
  track_rev: number;
  stations: StationView[];
  merged: string;
  second: { open: boolean; ready: boolean; port: string; text: string; mismatch: string[] };
  /** What the rocket's detector has seen this arming ("Launch, heard at 12.3 s"). */
  detected: string[];
  arm_via: string;
  /** A station is ready to send. Arm also waits for `busy`; Abort never does. */
  can_arm: boolean;
  log_file: string;
  replay: string | null;
  gps: GpsView;
  /** Newest first; a run of telemetry in one state is one row (`count` frames, `seq`–`seq_last`), a pause a "Gap" row. */
  log: { t: string; station: string; kind: string; seq: number; seq_last: number; count: number; rssi: string; summary: string }[];
  command: string;
  busy: boolean;
}

/** One ground station's reception (stations.rs StationView). */
export interface StationView {
  name: string;
  port: string;
  heard: string;
  share: string;
  alone: string;
  signal: string;
  last: string;
  stale: boolean;
  arms: boolean;
  /** Its board ID: a Heltec's MAC. Empty in a replay. */
  id: string;
}

/** Every fix of the flight on the Ground tab (ground.rs Track), fetched when `track_rev` changes. */
export interface Track {
  rev: number;
  points: TrackPoint[];
  /** The ground station's position as set on the GPS card: [lat, lon, alt m or null]. */
  station: [number, number, number | null] | null;
}

/** One GNSS fix: seconds, degrees, metres above sea level, flight state. */
export interface TrackPoint {
  t: number;
  lat: number;
  lon: number;
  alt: number;
  state: number;
}

/** An offline map pack (maps.rs MapPack). */
export interface MapPack {
  id: string;
  name: string;
  bbox: [number, number, number, number];
  center: [number, number];
  basemap: boolean;
  terrain: boolean;
  basemap_maxzoom: number;
  terrain_maxzoom: number;
  attribution: string[];
}

/** The GPS card (ground.rs GpsView). Course is direction of travel from
 * successive fixes; tilt is from the accelerometer; there is no compass heading. */
export interface GpsView {
  has_fix: boolean;
  fix: Toned;
  sats: string;
  lat: string;
  lon: string;
  alt: string;
  age: string;
  age_stale: boolean;
  course_deg: number | null;
  course: string;
  speed: string;
  vspeed: string;
  tilt_deg: number | null;
  tilt: string;
  tilt_note: string;
  station_set: boolean;
  station: string;
  station_error: string;
  bearing_deg: number | null;
  range: string;
  elevation: string;
  station_en: [number, number] | null;
}
