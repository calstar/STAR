//! The app's brain, with no GUI in it.
//!
//! A controller thread owns the link to the board and every rule: what may be
//! sent when, what a reply means, what each line of the window says. It takes
//! [`Command`]s and publishes a [`View`], a plain snapshot of everything the
//! window shows, already worded. The window (the Tauri webview, or a test)
//! renders the view and sends commands; it decides nothing. That keeps every
//! check here, where a stale or skipped frontend cannot get around it, and lets
//! the whole app run headless in tests.
//!
//! Two things stream past the view because they are bulky: live samples (the
//! `live` event, batched) and a flight's plot data (fetched by `plot_id`).
//!
//! Replies come back tagged with the [`Purpose`] they were sent for, so the
//! part of the controller that asked handles them with plain `&mut self`.

pub mod config;
pub mod flights;
pub mod format;
pub mod ground;
pub mod heartbeats;
pub mod live;
pub mod recording;
pub mod stages;
pub mod stations;
pub mod status;

use std::path::PathBuf;
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::config::Values;
use crate::fake_station::{self, SimSky};
use crate::link::{Client, Event};
use crate::protocol::{self as p, msg, Frame};
use crate::transport::{self, SerialTransport, SimStationTransport, SimTransport};
use format::Tone;
use stations::{Link, RadioLog, Replay, Second};

/// What a request was for: its reply is routed by this.
#[derive(Clone, Debug)]
pub enum Purpose {
    Status,
    Stream,
    ConfigRead { then_editor: bool },
    ConfigSet { vals: Values, save: bool },
    ConfigReadback { vals: Values, save: bool },
    ConfigSave { vals: Values },
    ConfigSavedReadback { vals: Values },
    ConfigRevert,
    LogInfo { gen: u32 },
    LogSessions { gen: u32 },
    LogRead { id: u32 },
    LogAbort,
    LogWipe,
    LogTest, // LOG_TEST: the eMMC write/read-back check
    LogSelect,
    Ground { id: u32 }, // RADIO_ARM / RADIO_ABORT to a ground station
    SelfTest,           // SELF_TEST: the board checks its chips again
    // The ground stations (stations.rs): which antenna a Heltec is, and the
    // second station's radio settings.
    StationSet { link: stations::Link },
    StationConfigRead,
    StationConfigSet,
    StationConfigSave,
}

/// Everything the window can ask for. Each is checked here before anything is
/// sent; a command that is not allowed right now becomes a notice, not a frame.
/// (Plain `//` comments on the variants keep rustfmt from spreading each over lines.)
#[derive(Deserialize, Debug, Clone, PartialEq)]
#[serde(tag = "cmd", rename_all = "snake_case")]
pub enum Command {
    Rescan,
    SelectPort { port: String },
    Connect,
    Disconnect,
    SetStream { rate: u16, mask: u8 },
    // A field's text as typed (numbers parse here, frequency in MHz).
    ConfigEdit { key: String, text: String },
    // Flip one bit of a bitmask field (the GNSS constellations).
    ConfigToggle { key: String, bit: i64 },
    ConfigRead,
    ConfigApply,
    ConfigSave,
    ConfigRevert,
    ConfigDefaults,
    ConfigImport { path: PathBuf },
    ConfigExport { path: PathBuf },
    RecordingStop,                   // stop recording flight data (it starts on arm)
    RecordingSave { path: PathBuf }, // save the recorded flight data as one CSV file
    FlightsRefresh,
    FlightDownload { session: u32 },
    FlightCancel,
    FlightOpen { session: u32 },        // plot a downloaded flight of the connected board's card
    FlightOpenFolder { path: PathBuf }, // plot a flight folder from disk
    // Show a flight's folder in Finder / Explorer: this card's flight
    // `session` if given, else the plotted one.
    FlightReveal { session: Option<u32> },
    FlightWipe { confirm: String }, // `confirm` must be exactly "WIPE"
    // Write a test chunk to the card's spare area and read it back (LOG_TEST).
    FlightCheckCard,
    FlightCard { card: u8 }, // which card the Flights tab reads: 0 eMMC, 1 SD NAND (the backup)
    DismissNotice,
    // Arm the rocket, or abort (before launch), retried until it shows it.
    // Abort replaces an Arm still being retried.
    GroundArm,
    GroundAbort,
    // Ground station position: from the rocket's latest fix, typed, or none.
    GroundStationFromFix,
    GroundStationSet { text: String },
    GroundStationClear,
    SelfTest, // have the board check its chips again (SELF_TEST), then show the results
    // The second ground station, on its own port beside the first.
    StationConnect { port: String },
    StationDisconnect,
    // A Heltec station's antenna: 0 monopole, 1 yagi (STATION_SET). `second`: which link.
    StationAntenna { second: bool, antenna: u8 },
    // Give the second station the first one's radio settings, and save them there.
    StationCopyRadio,
    // Play a radio log back through the Ground tab, at `speed` x.
    GroundReplay { path: PathBuf },
    GroundReplaySpeed { speed: f64 },
    GroundReplayStop,
}

/// Where the controller sends what the window should know. The Tauri app emits
/// these as webview events; tests collect them.
pub trait Sink: Send + Sync {
    /// `"view"` with a [`View`], or `"live"` with a [`live::Batch`].
    fn emit(&self, event: &str, payload: serde_json::Value);
}

/// A message for the person at the bench, shown until dismissed.
#[derive(Serialize, Clone, Debug, PartialEq)]
pub struct Notice {
    pub title: String,
    pub text: String,
}

#[derive(Serialize, Clone, Debug, PartialEq)]
pub struct PortView {
    pub dev: String,
    pub label: String,
}

#[derive(Serialize, Clone, Debug, PartialEq, Default)]
pub struct LinkView {
    pub open: bool,
    pub ready: bool,
    /// "Connected: COM5 · firmware abc123", or why not (hover text).
    pub text: String,
    /// The top bar's few words beside the mode: the firmware once connected
    /// ("heltec yagi", "firmware usb-link"), else what `text` says.
    pub short: String,
    pub heartbeat_lost: bool,
    /// The board is a Heltec ground station: it has no flight log, so the
    /// window hides the Flights tab.
    pub station: bool,
}

/// What the app is connected to. Decided in one place ([`Controller::mode`]);
/// the tabs, the top bar and every tab's contents follow it.
#[derive(Serialize, Clone, Copy, Debug, PartialEq, Eq, Default)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    /// Nothing connected (and no replay): the offline tools only.
    #[default]
    None,
    /// The flight computer itself on the bench, over USB .
    Bench,
    /// A ground station (firmware/Ground_Station), or a radio log being replayed: the rocket is heard over the radio.
    Ground,
}

/// A tab the window may show, in order.
pub const TAB_STATUS: &str = "status";
pub const TAB_LIVE: &str = "live";
pub const TAB_CONFIG: &str = "config";
pub const TAB_FLIGHTS: &str = "flights";
/// Ground mode's one rocket tab: state, Arm, telemetry plots, GPS, stations, log.
pub const TAB_ROCKET: &str = "rocket";
pub const TAB_MAP: &str = "map";

#[derive(Serialize, Clone, Debug, PartialEq, Default)]
pub struct ModeView {
    pub mode: Mode,
    /// The top bar's label: "Bench: flight computer over USB".
    pub label: String,
    /// Hover text: what that means here.
    pub detail: String,
    /// The tabs to show, in order; the window falls back to the first.
    pub tabs: Vec<String>,
    /// The Self-test button (only a flight computer on the bench re-runs its checks).
    pub self_test: bool,
    /// Replaying a radio log is allowed now (no board connected).
    pub can_replay: bool,
    pub replay_note: String,
    /// The Map tab's track: "ground" (heard over the radio) or "flight" (downloaded).
    pub map_track: String,
}

/// The whole window, worded. Rebuilt and compared every tick; emitted when it changes.
#[derive(Serialize, Clone, Debug, PartialEq, Default)]
pub struct View {
    pub ports: Vec<PortView>,
    pub port: String,
    pub link: LinkView,
    pub mode: ModeView,
    /// The flight state chip in the top bar: the board's on the bench, the
    /// rocket's (as heard) on the ground.
    pub state: Option<(String, Tone)>,
    pub notices: Vec<Notice>,
    pub status: status::StatusView,
    /// The flight stages, for the Live tab's side panel.
    pub stages: Vec<stages::Stage>,
    pub live: live::LiveView,
    pub config: config::ConfigView,
    pub flights: flights::FlightsView,
    pub ground: ground::GroundView,
    pub recording: recording::RecordingView,
}

/// What every part may touch: the link, the notice queue, what the board said.
pub struct Shared {
    pub client: Client<Purpose>,
    pub notices: Vec<Notice>,
    /// The config the board reported as ACTIVE: live samples are scaled with it.
    pub active_config: Option<Values>,
    /// The board's value table, by row index (firmware gui_map.c).
    pub values: Vec<Option<p::Value>>,
    pub flights_root: PathBuf,
}

impl Shared {
    pub fn warn(&mut self, title: &str, text: impl Into<String>) {
        self.notices.push(Notice { title: title.into(), text: text.into() });
    }
    /// A row of the board's table, by its GUI name.
    pub fn value(&self, name: &str) -> Option<&p::Value> {
        self.values.iter().flatten().find(|v| v.name == name)
    }
    pub fn state(&self) -> Option<u8> {
        self.value("state").map(|v| v.number() as u8)
    }
    pub fn flags(&self) -> Option<u8> {
        self.value("flags").map(|v| v.number() as u8)
    }
    pub fn configurable(&self) -> bool {
        self.state().is_some_and(p::state::configurable)
    }
}

/// A reply's payload if it is a `ty` frame; else why not: the board's refusal
/// (an ACK) or an unexpected reply.
pub(crate) fn payload_of(res: Result<Frame, String>, ty: u8) -> Result<Vec<u8>, String> {
    let fr = res?;
    match fr.ty {
        t if t == ty => Ok(fr.payload),
        msg::ACK => Err(p::Ack::unpack(&fr.payload)?.describe()),
        t => Err(format!("unexpected reply 0x{t:02X}")),
    }
}

/// `Documents/STAR Flights`, or the home folder if there is no Documents.
pub fn default_flights_root() -> PathBuf {
    dirs::document_dir().or_else(dirs::home_dir).unwrap_or_else(|| PathBuf::from(".")).join("STAR Flights")
}

pub struct Options {
    /// The simulated board keeps its config flash in this file.
    pub sim_flash: PathBuf,
    /// Downloaded flights go here, one folder each.
    pub flights_root: PathBuf,
    /// Connect to the simulated board at start.
    pub connect_sim: bool,
}

impl Default for Options {
    fn default() -> Self {
        Self { sim_flash: std::env::temp_dir().join("star-fc-sim-flash.bin"), flights_root: default_flights_root(), connect_sim: false }
    }
}

const HEARTBEAT_LIMIT: Duration = Duration::from_secs(4);
const PORT_SCAN: Duration = Duration::from_secs(2);
/// The view is rebuilt at least this often (the watchdog needs it).
const TICK: Duration = Duration::from_millis(50);
/// The live batch is flushed this often (~30 Hz): the window draws on its
/// next animation frame, so this, not TICK, is how fresh the charts are.
const LIVE_FLUSH: Duration = Duration::from_millis(33);

/// The controller's state. Lives on its own thread; `Backend` is the handle.
pub struct Controller {
    pub sh: Shared,
    pub live: live::LiveState,
    pub heartbeats: heartbeats::Heartbeats,
    pub config: config::ConfigState,
    pub flights: flights::FlightsState,
    pub ground: ground::GroundState,
    pub messages: std::collections::VecDeque<String>,
    /// The second ground station, when one is open.
    pub second: Option<Second>,
    radio_log: Option<RadioLog>,
    /// Connected, flight list not read yet: read once the mode is known.
    flights_pending: bool,
    replay: Option<Replay>,
    /// Station names a replay has seen, in order: the first plays as the
    /// first link, the next as the second.
    replay_names: Vec<String>,
    /// The simulated stations' shared rocket.
    sky: Option<Arc<Mutex<SimSky>>>,
    pub ports: Vec<(String, String)>,
    pub port: String,
    pub conn: String,
    sim_flash: PathBuf,
    last_heartbeat: Instant,
    last_scan: Instant,
}

impl Controller {
    pub fn new(opts: &Options) -> Self {
        let mut c = Self {
            sh: Shared {
                client: Client::new(),
                notices: Vec::new(),
                active_config: None,
                values: Vec::new(),
                flights_root: opts.flights_root.clone(),
            },
            live: live::LiveState::default(),
            heartbeats: heartbeats::Heartbeats::default(),
            config: config::ConfigState::default(),
            flights: flights::FlightsState::default(),
            ground: ground::GroundState::default(),
            messages: Default::default(),
            second: None,
            radio_log: None,
            flights_pending: false,
            replay: None,
            replay_names: Vec::new(),
            sky: None,
            ports: Vec::new(),
            port: String::new(),
            conn: "Not connected".into(),
            sim_flash: opts.sim_flash.clone(),
            last_heartbeat: Instant::now(),
            last_scan: Instant::now(),
        };
        c.rescan();
        c
    }

    pub fn rescan(&mut self) {
        self.last_scan = Instant::now();
        self.ports = transport::list_ports();
        if !self.ports.iter().any(|(d, _)| *d == self.port) {
            self.port = self.ports.first().map(|p| p.0.clone()).unwrap_or_default();
        }
    }

    fn port_label(&self, dev: &str) -> String {
        match self.ports.iter().find(|(d, _)| d == dev) {
            Some((d, desc)) if transport::is_sim(d) => desc.clone(),
            Some((d, desc)) => format!("{d} — {desc}"),
            None => dev.to_string(),
        }
    }

    pub fn connect(&mut self, dev: &str) {
        if self.sh.client.is_open() {
            return;
        }
        self.port = dev.to_string();
        let t = self.transport(dev);
        self.conn = format!("Connecting to {}…", self.port_label(dev));
        self.sh.client.open(t);
    }

    fn transport(&mut self, dev: &str) -> Box<dyn transport::Transport> {
        match dev {
            transport::SIM_PORT => Box::new(SimTransport::new(Some(self.sim_flash.clone()))),
            fake_station::SIM_YAGI | fake_station::SIM_MONOPOLE => {
                let sky = self.sky.get_or_insert_with(|| SimSky::new(crate::fake_board::monotonic())).clone();
                let (antenna, loss) = if dev == fake_station::SIM_YAGI {
                    (fake_station::Antenna::Yagi, 0.10)
                } else {
                    (fake_station::Antenna::Monopole, 0.30)
                };
                Box::new(SimStationTransport::new(sky, antenna, loss))
            }
            _ => Box::new(SerialTransport::new(dev)),
        }
    }

    /// Open the second ground station beside the first.
    fn connect_second(&mut self, dev: &str) {
        if self.second.as_ref().is_some_and(|s| s.client.is_open()) || dev == self.port || dev.is_empty() {
            return;
        }
        let mut client = Client::new();
        if let Some(w) = self.sh.client.waker() {
            client.set_waker(w);
        }
        client.open(self.transport(dev));
        self.second = Some(Second {
            client,
            port: dev.to_string(),
            conn: format!("Connecting to {}…", self.port_label(dev)),
            values: Vec::new(),
            config: None,
        });
    }

    /// This link is a ground station that can send now.
    fn station_ready(&self, link: Link) -> bool {
        match link {
            Link::Primary => self.sh.client.is_ready() && stations::is_station(self.sh.client.info.as_ref()),
            Link::Second => self.second.as_ref().is_some_and(|s| s.client.is_ready() && stations::is_station(s.client.info.as_ref())),
        }
    }

    fn any_open(&self) -> bool {
        self.sh.client.is_open() || self.second.as_ref().is_some_and(|s| s.client.is_open())
    }

    /// The link a new Arm or Abort goes out on. One station ready: that one,
    /// whichever antenna and port it is. Two: the yagi, pointed at the rocket.
    /// Two on the same antenna (two monopoles, the field setup of
    /// 2026-12-05): the one the app connected to first, a rule the operator
    /// chooses by connecting that board first (arm_via names it by board ID).
    fn sending_link(&self) -> Result<Link, String> {
        if self.replay.is_some() {
            return Err("Replaying a radio log: nothing is sent".into());
        }
        match (self.station_ready(Link::Primary), self.station_ready(Link::Second)) {
            (false, false) => Err("No ground station connected".into()),
            (true, false) => Ok(Link::Primary),
            (false, true) => Ok(Link::Second),
            (true, true) => {
                let yagi = |l| self.station_name(l) == "yagi";
                Ok(if yagi(Link::Second) && !yagi(Link::Primary) { Link::Second } else { Link::Primary })
            }
        }
    }

    fn station_name(&self, link: Link) -> String {
        match link {
            Link::Primary => stations::station_name(&self.sh.values, self.sh.client.info.as_ref()),
            Link::Second => self.second.as_ref().map_or_else(|| "station".into(), |s| s.name()),
        }
    }

    fn client_mut(&mut self, link: Link) -> &mut Client<Purpose> {
        match (link, self.second.as_mut()) {
            (Link::Second, Some(s)) => &mut s.client,
            _ => &mut self.sh.client,
        }
    }

    /// A frame a station heard: logged as it came, then merged.
    fn on_radio(&mut self, link: Link, rx: crate::radio::RadioRx) {
        let name = self.station_name(link);
        let now = Instant::now();
        if self.radio_log.is_none() {
            match RadioLog::create(&self.sh.flights_root) {
                Ok(l) => self.radio_log = Some(l),
                Err(e) => self.sh.warn("Radio log not written", format!("{}: {e}", self.sh.flights_root.display())),
            }
        }
        if let Some(log) = &mut self.radio_log {
            if let Err(e) = log.write(now, &name, &rx) {
                self.radio_log = None;
                self.sh.warn("Radio log stopped", e.to_string());
            }
        }
        self.ground.on_radio(&self.sh, &mut self.live, link, &name, rx);
    }

    fn start_replay(&mut self, path: &std::path::Path) {
        if self.any_open() {
            return self.sh.warn("Replay", REPLAY_BUSY);
        }
        match Replay::new(path) {
            Ok(r) => {
                self.ground.clear();
                self.live.restart();
                self.replay = Some(r);
                self.replay_names.clear();
            }
            Err(e) => self.sh.warn("Replay", e),
        }
    }

    fn tick_replay(&mut self) {
        let Some(r) = &mut self.replay else { return };
        for f in r.due() {
            let i = match self.replay_names.iter().position(|n| *n == f.station) {
                Some(i) => i,
                None => {
                    self.replay_names.push(f.station.clone());
                    self.replay_names.len() - 1
                }
            };
            let link = if i == 0 { Link::Primary } else { Link::Second };
            self.ground.on_radio(&self.sh, &mut self.live, link, &f.station, f.rx);
        }
    }

    /// The second station's events: its frames join the merge; it answers
    /// only what was asked of it here.
    fn tick_second(&mut self) {
        let Some(sec) = &mut self.second else { return };
        let events = sec.client.poll();
        for ev in events {
            match ev {
                Event::Connected(info) => {
                    let sec = self.second.as_mut().unwrap();
                    sec.conn = format!("Connected: {}  ·  {}", sec.port, info.fw_git);
                    if !stations::is_station(Some(&info)) && info.fw_git != "simulated" {
                        sec.conn.push_str(" (not a ground station?)");
                    }
                    sec.client.request(msg::GET_STATUS, &[], Purpose::Status);
                    sec.client.request(msg::CONFIG_GET, &[p::slot::ACTIVE], Purpose::StationConfigRead);
                }
                Event::Disconnected(why) => {
                    let sec = self.second.as_mut().unwrap();
                    sec.conn = format!("Not connected ({why})");
                    sec.values.clear();
                    sec.config = None;
                }
                Event::Value(v) => {
                    let sec = self.second.as_mut().unwrap();
                    let (i, n) = (v.index as usize, v.count as usize);
                    sec.values.resize(n, None);
                    sec.values[i] = Some(v);
                }
                Event::Radio(r) => self.on_radio(Link::Second, r),
                Event::Reply(purpose, res) => self.route_station(Link::Second, purpose, res),
                Event::Sample(..) | Event::Text(_) | Event::Block(..) => {}
            }
        }
    }

    /// Replies about the stations, from either link.
    fn route_station(&mut self, link: Link, purpose: Purpose, res: Result<Frame, String>) {
        use Purpose::*;
        match purpose {
            Ground { id } => {
                let client = match (link, self.second.as_mut()) {
                    (Link::Second, Some(s)) => &mut s.client,
                    _ => &mut self.sh.client,
                };
                self.ground.on_reply(client, id, res)
            }
            StationSet { .. } => match config::ack_of(res) {
                Ok(()) => self.client_mut(link).request(msg::GET_STATUS, &[], Status),
                Err(e) => self.sh.warn("Antenna not set", e),
            },
            StationConfigRead => match config::config_from(res) {
                Ok(v) => {
                    if let Some(s) = &mut self.second {
                        s.config = Some(v)
                    }
                }
                Err(e) => self.sh.warn("Second station", format!("Could not read its radio settings: {e}")),
            },
            StationConfigSet => match config::ack_of(res) {
                Ok(()) => self.client_mut(Link::Second).request(msg::CONFIG_SAVE, &[], StationConfigSave),
                Err(e) => self.sh.warn("Second station not changed", e),
            },
            StationConfigSave => {
                if let Err(e) = config::ack_of(res) {
                    self.sh.warn("Second station: settings applied, not saved", e);
                }
                self.client_mut(Link::Second).request(msg::CONFIG_GET, &[p::slot::ACTIVE], StationConfigRead);
            }
            _ => {}
        }
    }

    /// The first station's radio fields into the second's config, applied and saved.
    fn copy_radio(&mut self) {
        let (Some(src), Some(sec)) = (self.sh.active_config, self.second.as_mut()) else {
            return self.sh.warn("Second station", "Both stations must be connected, with their settings read.");
        };
        let Some(mut v) = sec.config else {
            return self.sh.warn("Second station", "Its settings have not been read yet.");
        };
        for k in stations::RADIO_KEYS {
            v[k] = src[k];
        }
        match crate::config::pack(&v) {
            Ok(blob) => sec.client.request(msg::CONFIG_SET, &blob, Purpose::StationConfigSet),
            Err(e) => self.sh.warn("Second station not changed", e),
        }
    }

    pub fn command(&mut self, c: Command) {
        use Command::*;
        let ready = self.sh.client.is_ready();
        match c {
            Rescan => self.rescan(),
            SelectPort { port } => {
                if !self.sh.client.is_open() && self.ports.iter().any(|(d, _)| *d == port) {
                    self.port = port;
                }
            }
            Connect => {
                if !self.port.is_empty() {
                    let dev = self.port.clone();
                    self.connect(&dev);
                }
            }
            Disconnect => {
                self.sh.client.close("disconnected by you");
                if let Some(mut s) = self.second.take() {
                    s.client.close("the first station was disconnected");
                }
            }
            SetStream { rate, mask } => self.live.set_stream(&mut self.sh, rate, mask),
            ConfigEdit { key, text } => self.config.edit(&key, &text),
            ConfigToggle { key, bit } => self.config.toggle(&key, bit),
            ConfigRead => {
                if ready {
                    self.config.read_board(&mut self.sh, true)
                }
            }
            ConfigApply => self.config.apply(&mut self.sh, false),
            ConfigSave => self.config.apply(&mut self.sh, true),
            ConfigRevert => self.config.revert(&mut self.sh),
            ConfigDefaults => self.config.set_editor(crate::config::defaults()),
            ConfigImport { path } => self.config.import(&mut self.sh, &path),
            ConfigExport { path } => self.config.export(&mut self.sh, &path),
            RecordingStop => self.live.recorder.stop(),
            RecordingSave { path } => {
                if let Err(e) = self.live.recorder.save(&path) {
                    self.sh.warn("Flight data not saved", e);
                }
            }
            FlightsRefresh => {
                if ready && !self.flights.busy() {
                    self.flights.refresh(&mut self.sh)
                }
            }
            FlightDownload { session } => self.flights.download(&mut self.sh, session),
            FlightCancel => self.flights.cancel(&mut self.sh),
            FlightOpen { session } => self.flights.open_session(&mut self.sh, session),
            FlightOpenFolder { path } => self.flights.open_folder(&mut self.sh, &path),
            FlightReveal { session } => self.flights.reveal(session),
            FlightWipe { confirm } => self.flights.wipe(&mut self.sh, &confirm),
            FlightCheckCard => self.flights.check_card(&mut self.sh),
            FlightCard { card } => self.flights.select_card(&mut self.sh, card),
            GroundArm | GroundAbort => {
                // An Abort that replaces an Arm goes out on the Arm's station:
                // on the other one it would collide with the Arm still on the air.
                let pinned = self.ground.command_link().filter(|l| self.station_ready(*l));
                match pinned.map_or_else(|| self.sending_link(), Ok) {
                    Ok(link) => {
                        let client = match (link, self.second.as_mut()) {
                            (Link::Second, Some(s)) => &mut s.client,
                            _ => &mut self.sh.client,
                        };
                        if c == GroundArm {
                            self.ground.arm(link, client)
                        } else {
                            self.ground.abort(link, client)
                        }
                    }
                    Err(e) => self.sh.warn(if c == GroundArm { "Not armed" } else { "Not aborted" }, e),
                }
            }
            StationConnect { port } => {
                if self.station_ready(Link::Primary) && self.ports.iter().any(|(d, _)| *d == port) {
                    self.connect_second(&port)
                }
            }
            StationDisconnect => {
                if let Some(mut s) = self.second.take() {
                    s.client.close("disconnected by you");
                }
            }
            StationAntenna { second, antenna } => {
                let link = if second { Link::Second } else { Link::Primary };
                if antenna <= 1 {
                    self.client_mut(link).request(msg::STATION_SET, &[antenna], Purpose::StationSet { link });
                }
            }
            StationCopyRadio => self.copy_radio(),
            GroundReplay { path } => self.start_replay(&path),
            GroundReplaySpeed { speed } => {
                if let Some(r) = &mut self.replay {
                    r.set_speed(speed)
                }
            }
            GroundReplayStop => self.replay = None,
            GroundStationFromFix => self.ground.station_from_fix(),
            GroundStationSet { text } => self.ground.station_set(&text),
            GroundStationClear => self.ground.station_clear(),
            SelfTest => match self.mode() {
                Mode::Bench => self.sh.client.request(msg::SELF_TEST, &[], Purpose::SelfTest),
                Mode::Ground if ready => self.sh.warn(
                    "Self-test not run",
                    "A ground station does not re-run chip checks. The rocket's own checks arrive in its Status report (Ground tab).",
                ),
                _ => {}
            },
            DismissNotice => {
                if !self.sh.notices.is_empty() {
                    self.sh.notices.remove(0);
                }
            }
        }
    }

    /// Drain the link and route what came in.
    pub fn tick(&mut self) {
        if let Some(log) = &mut self.radio_log {
            if let Err(e) = log.tick(Instant::now()) {
                self.radio_log = None;
                self.sh.warn("Radio log stopped", e.to_string());
            }
        }
        // A board plugged in (or flashed) after the app started shows up on its own.
        if self.last_scan.elapsed() > PORT_SCAN {
            self.rescan();
        }
        for ev in self.sh.client.poll() {
            match ev {
                Event::Connected(info) => {
                    self.last_heartbeat = Instant::now();
                    self.conn = format!("Connected: {}  ·  firmware {}", self.port_label(&self.port), info.fw_git);
                    self.live.restart();
                    self.heartbeats.clear();
                    if !self.station_ready(Link::Second) {
                        self.ground.clear();
                        self.radio_log = None; // a new log for this connection
                    } // else the second station carried on: so do its rocket and any command
                    self.replay = None;
                    self.sh.client.request(msg::GET_STATUS, &[], Purpose::Status);
                    self.live.push_stream(&mut self.sh);
                    self.config.read_board(&mut self.sh, true);
                    // The flight log is read once the board turns out to be on the
                    // bench: a ground station keeps none .
                    self.flights_pending = true;
                }
                Event::Disconnected(why) => {
                    self.conn = format!("Not connected ({why})");
                    if let Some(l) = &mut self.radio_log {
                        l.flush();
                    }
                    self.sh.active_config = None;
                    self.sh.values.clear();
                    self.config.on_disconnected();
                    self.flights.on_disconnected(&mut self.sh);
                }
                Event::Value(v) => {
                    self.last_heartbeat = Instant::now();
                    let (i, n) = (v.index as usize, v.count as usize);
                    self.sh.values.resize(n, None); // a table that changed size drops the rows past it
                    self.sh.values[i] = Some(v);
                    if i + 1 == n {
                        self.heartbeats.on_round(&self.sh);
                    }
                }
                Event::Sample(t, d) => self.live.on_sample(&self.sh, t, &d),
                Event::Radio(r) => self.on_radio(Link::Primary, r),
                Event::Text(line) => {
                    if self.messages.len() == status::TEXT_LINES {
                        self.messages.pop_front();
                    }
                    self.messages.push_back(line);
                }
                Event::Reply(purpose, res) => self.route(purpose, res),
                Event::Block(Purpose::LogRead { id }, fr) => self.flights.on_block(id, &fr),
                Event::Block(..) => {}
            }
            self.note_armed();
        }
        if self.flights_pending && self.mode() != Mode::None {
            self.flights_pending = false;
            if self.mode() == Mode::Bench {
                self.flights.refresh(&mut self.sh);
            }
        }
        self.tick_second();
        self.tick_replay();
        self.note_armed();
        // Arm/Abort: confirmed yet, or send again, on the link it went out on.
        if let Some(link) = self.ground.command_link() {
            let client = match (link, self.second.as_mut()) {
                (Link::Second, Some(s)) => &mut s.client,
                _ => &mut self.sh.client,
            };
            self.ground.tick(client);
        }
    }

    /// Arming (this board, or the rocket heard by a ground station) starts a recording.
    fn note_armed(&mut self) {
        let ground = self.mode() == Mode::Ground;
        self.live.set_radio(ground);
        let st = if ground { self.ground.rocket_state() } else { self.sh.state() };
        self.live.recorder.on_armed(st.is_some_and(|s| s >= p::state::ARMED), &self.sh.flights_root);
        if let Some(e) = self.live.recorder.take_error() {
            self.sh.warn("Flight data not written to disk", format!("{e}. The recording goes on in memory: press Stop, then Save a copy."));
        }
    }

    fn route(&mut self, purpose: Purpose, res: Result<Frame, String>) {
        use Purpose::*;
        match purpose {
            Status => {}
            Stream => self.live.on_stream_reply(res),
            ConfigRead { .. }
            | ConfigSet { .. }
            | ConfigReadback { .. }
            | ConfigSave { .. }
            | ConfigSavedReadback { .. }
            | ConfigRevert => self.config.on_reply(&mut self.sh, purpose, res),
            LogInfo { .. } | LogSessions { .. } | LogRead { .. } | LogAbort | LogWipe | LogTest | LogSelect => {
                self.flights.on_reply(&mut self.sh, purpose, res)
            }
            Ground { .. } | StationSet { .. } | StationConfigRead | StationConfigSet | StationConfigSave => {
                self.route_station(Link::Primary, purpose, res)
            }
            SelfTest => self.on_self_test(res),
        }
    }

    /// The board sent its VALUE rows before this ACK; anything else gets a
    /// notice, and the last results are read again so the list is current.
    fn on_self_test(&mut self, res: Result<Frame, String>) {
        let ack = res.and_then(|fr| p::Ack::unpack(&fr.payload));
        let why = match &ack {
            Ok(a) if a.ok() => return,
            Ok(a) if a.result == p::result::NOT_IMPLEMENTED || a.result == p::result::UNKNOWN_TYPE => {
                "This firmware cannot re-run the chip checks (no SELF_TEST command). Showing its boot results; flash newer firmware to re-check.".to_string()
            }
            Ok(a) if a.result == p::result::WRONG_STATE => {
                format!("The board checks its chips again only in IDLE: {}. Showing its last results.", a.describe())
            }
            Ok(a) => format!("The board refused: {}.", a.describe()),
            Err(e) => format!("No answer from the board: {e}."),
        };
        self.sh.warn("Self-test not run", why);
        self.sh.client.request(msg::GET_STATUS, &[], Purpose::Status);
    }

    pub fn heartbeat_lost(&self) -> bool {
        self.sh.client.is_ready() && self.last_heartbeat.elapsed() > HEARTBEAT_LIMIT
    }

    /// What is connected: see [`Mode`]. A ground station's INFO says it is one.
    pub fn mode(&self) -> Mode {
        if self.sh.client.is_ready() && !self.station_ready(Link::Primary) {
            Mode::Bench
        } else if self.station_ready(Link::Primary) || self.station_ready(Link::Second) || self.replay.is_some() {
            Mode::Ground // the second station carries on when the first drops out
        } else {
            Mode::None
        }
    }

    fn mode_view(&self) -> ModeView {
        let mode = self.mode();
        let open = self.sh.client.is_open();
        let tabs: &[&str] = match mode {
            Mode::None => &[TAB_STATUS, TAB_FLIGHTS, TAB_MAP],
            Mode::Bench => &[TAB_STATUS, TAB_LIVE, TAB_CONFIG, TAB_FLIGHTS, TAB_MAP],
            Mode::Ground if !open => &[TAB_ROCKET, TAB_MAP, TAB_FLIGHTS], // a replay, or the second station alone
            Mode::Ground => &[TAB_ROCKET, TAB_MAP, TAB_CONFIG],
        };
        let (label, detail) = match mode {
            Mode::None if open => ("Connecting…", "Waiting for the board to say what it is."),
            Mode::None => ("Not connected", "Pick a port and press Connect. Downloaded flights and radio logs open without a board."),
            Mode::Bench => (
                "Bench: flight computer over USB",
                "The flight computer itself: its own readings, settings, self-test and flight log, over the USB cable.",
            ),
            Mode::Ground if self.replay.is_some() => ("Replay: radio log", "A radio log played back as a ground station heard it. No board is connected."),
            Mode::Ground => (
                "Ground station: rocket over radio",
                "A Heltec ground station. Everything about the rocket was heard over the radio; the board itself only listens and sends Arm / Abort.",
            ),
        };
        ModeView {
            mode,
            label: label.into(),
            detail: detail.into(),
            tabs: tabs.iter().map(|t| t.to_string()).collect(),
            self_test: mode == Mode::Bench,
            can_replay: !self.any_open(),
            replay_note: if self.any_open() { REPLAY_BUSY.into() } else { String::new() },
            map_track: if mode == Mode::Ground { "ground".into() } else { "flight".into() },
        }
    }

    /// The link line. A Heltec's INFO names the antenna it booted with; after
    /// STATION_SET its antenna row is the current one, so the line uses that.
    fn link_text(&self) -> String {
        if self.sh.client.is_ready() && stations::is_station(self.sh.client.info.as_ref()) {
            return format!("Connected: {}  ·  heltec {}", self.port_label(&self.port), self.station_name(Link::Primary));
        }
        self.conn.clone()
    }

    pub fn view(&self) -> View {
        let lost = self.heartbeat_lost();
        let mode = self.mode();
        let ground = mode == Mode::Ground;
        let rocket_or_board = if ground { self.ground.rocket_state() } else { self.sh.state() };
        View {
            mode: self.mode_view(),
            ports: self.ports.iter().map(|(d, _)| PortView { dev: d.clone(), label: self.port_label(d) }).collect(),
            port: self.port.clone(),
            link: LinkView {
                open: self.sh.client.is_open(),
                ready: self.sh.client.is_ready(),
                text: if lost { "No heartbeat from the board for 4 s".into() } else { self.link_text() },
                short: if lost {
                    "No heartbeat for 4 s".into()
                } else {
                    match (self.sh.client.is_ready(), self.sh.client.info.as_ref()) {
                        (true, Some(i)) if stations::is_station(Some(i)) => format!("heltec {}", self.station_name(Link::Primary)),
                        (true, Some(i)) => format!("firmware {}", i.fw_git),
                        _ => self.conn.clone(),
                    }
                },
                heartbeat_lost: lost,
                station: stations::is_station(self.sh.client.info.as_ref()),
            },
            // On the ground, the rocket's state as last heard: a ground
            // station's own state says nothing about the rocket.
            state: match mode {
                Mode::Ground => self.ground.rocket_state().map(|s| {
                    let n = p::state::name(s);
                    (format!("Rocket {}", n.replace('_', " ")), format::label_tone(&n))
                }),
                Mode::Bench => self.sh.value("state").and_then(|v| v.label()).map(|l| (l.replace('_', " "), format::label_tone(l))),
                Mode::None => None,
            },
            notices: self.sh.notices.clone(),
            status: status::view(&self.sh, &self.messages, ground),
            stages: stages::stages(rocket_or_board),
            live: self.live_view(),
            config: self.config.view(&self.sh, ground),
            flights: self.flights.view(&self.sh),
            ground: self.ground_view(),
            recording: self.live.recorder.view(),
        }
    }

    /// SELF_TEST and IDLE show the heartbeats; graphs from ARMED on, or
    /// whenever samples arrive (the bench build, the simulated board).
    fn live_view(&self) -> live::LiveView {
        let mode = self.mode();
        if mode == Mode::Ground {
            // The rocket's telemetry, heard over the radio: sent only once armed.
            let armed = self.ground.rocket_state().is_some_and(|s| s >= p::state::ARMED);
            let note = match (self.live.has_data(), self.live.receiving(), armed) {
                (_, true, _) => None,
                (_, false, true) => Some("Armed: waiting for its telemetry (5 a second at the default settings).".into()),
                (false, false, false) => Some(
                    "Telemetry starts when the rocket is armed. Until then it sends only a heartbeat and a status report \
                     about every 10 s: see the Ground tab."
                        .into(),
                ),
                (true, false, false) => Some("No telemetry now: the rocket is not armed. These are the last values heard.".into()),
            };
            return live::LiveView { heartbeats: None, show_graphs: self.live.has_data(), note, ..self.live.view() };
        }
        // The bench board's SELF_TEST and IDLE show its heartbeats.
        let quiet = mode == Mode::Bench && self.sh.state().is_some_and(|s| s == p::state::SELF_TEST || s == p::state::IDLE);
        live::LiveView {
            heartbeats: quiet.then(|| self.heartbeats.rows()),
            show_graphs: !quiet || self.live.receiving(),
            ..self.live.view()
        }
    }

    fn ground_view(&self) -> ground::GroundView {
        let replaying = self.replay.is_some();
        let mut g = self.ground.view(self.mode() == Mode::Ground);
        let sending = self.ground.command_link().map_or_else(|| self.sending_link(), Ok);
        let (p1, p2) = if replaying {
            ("replay".to_string(), "replay".to_string())
        } else {
            (self.port.clone(), self.second.as_ref().map_or_else(String::new, |s| s.port.clone()))
        };
        let ids = if replaying {
            [String::new(), String::new()]
        } else {
            [
                stations::board_id(self.sh.client.info.as_ref()),
                self.second.as_ref().map_or_else(String::new, |s| stations::board_id(s.client.info.as_ref())),
            ]
        };
        g.stations = stations::station_views(&self.ground.merge, [&p1, &p2], &ids, sending.as_ref().ok().copied());
        g.can_arm = sending.is_ok();
        g.arm_via = match &sending {
            Ok(link)
                if self.station_ready(Link::Primary)
                    && self.station_ready(Link::Second)
                    && self.station_name(Link::Primary) == self.station_name(Link::Second) =>
            {
                format!(
                    "Arm and Abort go out on the first-connected {} station ({})",
                    self.station_name(*link),
                    stations::board_id(self.sh.client.info.as_ref())
                )
            }
            Ok(link) => format!("Arm and Abort go out on the {} station", self.station_name(*link)),
            Err(e) => e.clone(),
        };
        if let Some(s) = &self.second {
            let mismatch = match (self.sh.active_config, s.config) {
                (Some(a), Some(b)) => stations::radio_mismatch(&a, &b),
                _ => Vec::new(),
            };
            g.second = ground::SecondView {
                open: s.client.is_open(),
                ready: s.client.is_ready(),
                port: s.port.clone(),
                // A Heltec's antenna can change after its INFO: name it as it is now.
                text: if s.client.is_ready() && stations::is_station(s.client.info.as_ref()) {
                    format!("Connected: {}  ·  heltec {}", s.port, s.name())
                } else {
                    s.conn.clone()
                },
                mismatch,
            };
        }
        g.log_file = self.radio_log.as_ref().map_or_else(String::new, |l| {
            format!("{}, {} frames", l.path.file_name().map_or_else(String::new, |n| n.to_string_lossy().into_owned()), l.lines)
        });
        g.replay = self.replay.as_ref().map(|r| format!("{}: {}{}", r.name, r.progress(), if r.done() { " (done)" } else { "" }));
        g
    }

    /// Every fix of the flight on the Ground tab, for the map.
    pub fn track(&self) -> ground::Track {
        self.ground.track()
    }

    pub fn shutdown(&mut self) {
        self.sh.client.close("closing");
        if let Some(mut s) = self.second.take() {
            s.client.close("closing");
        }
    }
}

const REPLAY_BUSY: &str = "Disconnect the board to replay a radio log: its live data and the log's would mix.";

enum Msg {
    Cmd(Command),
    Wake,
    Stop,
}

/// The handle the window holds. Dropping it stops the controller and closes the port.
pub struct Backend {
    tx: Sender<Msg>,
    view: Arc<Mutex<View>>,
    plot: Arc<Mutex<Option<flights::FlightPlot>>>,
    track: Arc<Mutex<ground::Track>>,
    /// Map packs live here: `STAR_FC_MAPS` if set, else `Maps` in the flights folder.
    maps_root: PathBuf,
    thread: Option<JoinHandle<()>>,
}

impl Backend {
    pub fn start(opts: Options, sink: Arc<dyn Sink>) -> Self {
        let (tx, rx) = mpsc::channel::<Msg>();
        let view = Arc::new(Mutex::new(View::default()));
        let plot = Arc::new(Mutex::new(None));
        let track = Arc::new(Mutex::new(ground::Track::default()));
        let maps_root = std::env::var_os("STAR_FC_MAPS").map_or_else(|| crate::maps::root(&opts.flights_root), PathBuf::from);
        let (view2, plot2, track2, wake_tx) = (view.clone(), plot.clone(), track.clone(), tx.clone());
        let thread = std::thread::Builder::new()
            .name("fc-controller".into())
            .spawn(move || {
                let mut c = Controller::new(&opts);
                c.sh.client.set_waker(Arc::new(move || {
                    let _ = wake_tx.send(Msg::Wake);
                }));
                if opts.connect_sim {
                    c.connect(transport::SIM_PORT);
                }
                let mut last = View::default();
                let mut last_build = Instant::now() - TICK;
                let mut last_flush = Instant::now();
                let mut plot_id = 0;
                loop {
                    // A command's effect shows at once; otherwise the view is
                    // rebuilt at most every TICK (frames can arrive at hundreds a second).
                    let mut urgent = false;
                    let wait = LIVE_FLUSH.saturating_sub(last_flush.elapsed()).max(Duration::from_millis(1));
                    match rx.recv_timeout(wait) {
                        Ok(Msg::Stop) | Err(RecvTimeoutError::Disconnected) => break,
                        Ok(Msg::Cmd(cmd)) => {
                            c.command(cmd);
                            urgent = true;
                        }
                        Ok(Msg::Wake) | Err(RecvTimeoutError::Timeout) => {}
                    }
                    c.tick();
                    let rev = c.ground.track_rev();
                    if track2.lock().unwrap().rev != rev {
                        *track2.lock().unwrap() = c.track();
                    }
                    if c.flights.plot_id() != plot_id {
                        plot_id = c.flights.plot_id();
                        *plot2.lock().unwrap() = c.flights.plot();
                        urgent = true;
                    }
                    if urgent || last_build.elapsed() >= TICK {
                        last_build = Instant::now();
                        let v = c.view();
                        if v != last {
                            *view2.lock().unwrap() = v.clone();
                            sink.emit("view", serde_json::to_value(&v).expect("view serialises"));
                            last = v;
                        }
                    }
                    if last_flush.elapsed() >= LIVE_FLUSH {
                        last_flush = Instant::now();
                        if let Some(b) = c.live.take_batch() {
                            sink.emit("live", serde_json::to_value(&b).expect("batch serialises"));
                        }
                    }
                }
                c.shutdown();
            })
            .expect("spawn controller");
        Self { tx, view, plot, track, maps_root, thread: Some(thread) }
    }

    pub fn send(&self, c: Command) {
        let _ = self.tx.send(Msg::Cmd(c));
    }

    /// The latest view (what was last emitted).
    pub fn view(&self) -> View {
        self.view.lock().unwrap().clone()
    }

    /// The plotted flight's data; its `id` matches `view.flights.shown.plot_id`.
    pub fn flight_plot(&self) -> Option<flights::FlightPlot> {
        self.plot.lock().unwrap().clone()
    }

    /// Every fix of the flight on the Ground tab; its `rev` matches
    /// `view.ground.track_rev`.
    pub fn ground_track(&self) -> ground::Track {
        self.track.lock().unwrap().clone()
    }

    /// The offline map packs on this machine (maps.rs).
    pub fn map_packs(&self) -> Vec<crate::maps::MapPack> {
        crate::maps::list(&self.maps_root)
    }

    /// A byte range of a map pack's archive; the window's PMTiles reader asks.
    pub fn map_read(&self, pack: &str, file: &str, offset: u64, length: u32) -> Result<Vec<u8>, String> {
        crate::maps::read(&self.maps_root, pack, file, offset, length)
    }

    pub fn maps_folder(&self) -> PathBuf {
        self.maps_root.clone()
    }

    pub fn stop(&mut self) {
        let _ = self.tx.send(Msg::Stop);
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}

impl Drop for Backend {
    fn drop(&mut self) {
        self.stop();
    }
}
