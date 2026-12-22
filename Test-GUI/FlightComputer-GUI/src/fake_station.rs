//! A pretend Heltec ground station pair and the rocket they both hear.
//!
//! [`SimSky`] is the one rocket: a heartbeat and a Status report every 10 s in
//! Idle (as the flight computer sends them) until it is armed, then
//! telemetry every 100 ms, a flight a few seconds after arming (the fake board's
//! toy profile, drifting east), and recovery. Every frame goes to every
//! station that is listening, and each drops its own share (the monopole more
//! than the yagi), so the app's merge has frames heard by one, by both and by
//! neither.
//!
//! [`FakeStation`] answers like `firmware/Ground_Station/src/ground_core.cpp`
//! (PROTOCOL.md §8.1): INFO names the antenna, VALUE rows once a second, the
//! config, STATION_SET, and Arm / Abort (either
//! antenna sends them; the app picks which).

use std::sync::{Arc, Mutex};

use crate::config::{self as cfg, Values};
use crate::fake_board::{monotonic, Clock, Rng};
use crate::protocol::{self as p, msg, result, slot, state, Ack, Frame, FrameReader};
use crate::radio::{self, frame_type as ft};

pub const SIM_YAGI: &str = "sim://ground-yagi";
pub const SIM_MONOPOLE: &str = "sim://ground-monopole";

/// ground_core.cpp SETUP: the radio start-up step names.
const SETUP: &str = "OK,STANDBY,REGULATOR,TCXO,CALIBRATE,RF_SWITCH,PACKET_TYPE,FREQUENCY,IMAGE_CAL,PA_CONFIG,TX_PARAMS,\
BUFFER_BASE,MODULATION,PACKET_PARAMS,IRQ_MAP,TX_CLAMP,SYNC_WORD,DEVICE_ERRORS,START_RX";

/// The pad: FAR, Mojave (the fake board's GNSS position).
const PAD: (f64, f64, f64) = (35.3466, -117.8085, 610.0);
/// Armed this long before the simulated rocket lifts off.
const HOLD_S: f64 = 5.0;
const TELEMETRY_S: f64 = 0.1;
/// The rocket's frame count when the stations start listening.
pub const ROCKET_SEQ0: u16 = 137;
/// The rocket's Idle heartbeat period (fc_config hb_idle_ms default).
pub const HEARTBEAT_S: f64 = 10.0;
const WIND_E_MS: f64 = 6.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Antenna {
    Monopole = 0,
    Yagi = 1,
}

impl Antenna {
    pub fn name(self) -> &'static str {
        match self {
            Antenna::Monopole => "monopole",
            Antenna::Yagi => "yagi",
        }
    }
}

/// (east m, north m, up m above the pad, vertical velocity m/s, felt g) at
/// `t` seconds after lift-off: the fake board's toy flight, blown east.
pub fn flight_at(t: f64) -> (f64, f64, f64, f64, f64) {
    let (g, up, vup) = toy_flight(t);
    let east = if up > 0.0 { WIND_E_MS * t.max(0.0) } else { 0.0 };
    (east, 0.4 * east, up, vup, g)
}

/// What the rocket's detector (flight_detect.c) would have seen by `t`:
/// launch 0.1 s into the burn, apogee once 10 m below the peak for 0.5 s,
/// landing 5 s after touching down.
pub fn detected_at(t: f64) -> u8 {
    let (burn, g0, a) = (3.0, 9.80665, 8.0 * 9.80665);
    let (v_bo, h_bo) = (a * burn, 0.5 * a * burn * burn);
    let t_apo = burn + v_bo / g0;
    let h_apo = h_bo + v_bo * v_bo / (2.0 * g0);
    let t_down = t_apo + h_apo / 25.0;
    let mut d = 0;
    if t >= 0.1 {
        d |= radio::DETECTED_LAUNCH;
    }
    if t >= t_apo + 10.0 / 25.0 + 0.5 {
        d |= radio::DETECTED_APOGEE;
    }
    if t >= t_down + 5.0 {
        d |= radio::DETECTED_LANDING;
    }
    d
}

fn toy_flight(t: f64) -> (f64, f64, f64) {
    let (burn, g0) = (3.0, 9.80665);
    if t < 0.0 {
        return (1.0, 0.0, 0.0);
    }
    let a = 8.0 * g0;
    if t < burn {
        return (9.0, 0.5 * a * t * t, a * t);
    }
    let (v_bo, h_bo, tc) = (a * burn, 0.5 * a * burn * burn, t - burn);
    let t_apo = v_bo / g0;
    if tc < t_apo {
        return (0.0, h_bo + v_bo * tc - 0.5 * g0 * tc * tc, v_bo - g0 * tc);
    }
    let h_apo = h_bo + v_bo * t_apo - 0.5 * g0 * t_apo * t_apo;
    let up = (h_apo - 25.0 * (tc - t_apo)).max(0.0);
    (1.0, up, if up > 0.0 { -25.0 } else { 0.0 })
}

/// One radio frame as a station forwards it (RADIO_RX payload).
fn rx_payload(ty: u8, seq: u16, rssi_dbm: f64, snr_db: f64, payload: &[u8]) -> Vec<u8> {
    let mut f = vec![ty];
    f.extend(seq.to_le_bytes());
    f.extend(((rssi_dbm * 2.0).round() as i16).to_le_bytes());
    f.extend(((snr_db * 4.0).round() as i16).to_le_bytes());
    f.push(payload.len() as u8);
    f.extend(payload);
    f
}

struct Listener {
    antenna: Antenna,
    /// Share of frames this station misses.
    loss: f64,
    inbox: Vec<Vec<u8>>,
    /// This station's own transmit sequence (its Arm / Abort frames).
    tx_seq: u16,
}

/// The rocket both stations hear.
pub struct SimSky {
    clock: Clock,
    rng: Rng,
    state: u8,
    seq: u16,
    armed_at: Option<f64>,
    next_hb: f64,
    next_tel: f64,
    heartbeats: u32,
    /// Arm pairs sent to a sniffing rocket: it misses the first.
    arm_tries: u32,
    /// The newest command number the rocket accepted, from any station (arm_gate.cpp).
    last_command: Option<u16>,
    listeners: Vec<Listener>,
}

impl SimSky {
    pub fn new(clock: Clock) -> Arc<Mutex<Self>> {
        // The first heartbeat a second in: after a station's HELLO, so the app hears it.
        let first_hb = clock() + 1.0;
        Arc::new(Mutex::new(Self {
            clock,
            rng: Rng::new(7),
            state: state::IDLE,
            // A rocket that has been on a while, as on the bench (seq 137 when
            // the stations came up), so a station's own low numbers stand apart.
            seq: ROCKET_SEQ0,
            armed_at: None,
            next_hb: first_hb,
            next_tel: 0.0,
            heartbeats: 0,
            arm_tries: 0,
            last_command: None,
            listeners: Vec::new(),
        }))
    }

    pub fn now(&self) -> f64 {
        (self.clock)()
    }

    pub fn state(&self) -> u8 {
        self.state
    }

    /// A station starts listening; returns its index for [`SimSky::take`].
    fn listen(&mut self, antenna: Antenna, loss: f64) -> usize {
        // Each real station keeps its own count, so the two differ (saved in
        // blocks of 64): the monopole's is ahead here.
        let tx_seq = if antenna == Antenna::Monopole { 64 } else { 0 };
        self.listeners.push(Listener { antenna, loss, inbox: Vec::new(), tx_seq });
        self.listeners.len() - 1
    }

    fn take(&mut self, i: usize) -> Vec<Vec<u8>> {
        std::mem::take(&mut self.listeners[i].inbox)
    }

    /// Station `from` sent an Arm or Abort pair: the other stations hear it
    /// too, at close range, numbered with the sender's own sequence (as the
    /// real monopole hears the yagi beside it). Returns the pair's last number.
    fn uplink(&mut self, from: usize, ty: u8) -> u16 {
        for _ in 0..2 {
            let seq = self.listeners[from].tx_seq;
            self.listeners[from].tx_seq = seq.wrapping_add(1);
            for (i, l) in self.listeners.iter_mut().enumerate() {
                if i != from {
                    l.inbox.push(rx_payload(ty, seq, -20.0, 10.0, &[0x53, 0x54, 0x41, 0x52]));
                }
            }
        }
        self.listeners[from].tx_seq.wrapping_sub(1)
    }

    /// The rocket's gate: a pair is taken only if both its numbers are newer
    /// than the last accepted, whichever station sent that.
    fn gate(&mut self, last: u16) -> bool {
        let ok = self.last_command.is_none_or(|l| last.wrapping_sub(1).wrapping_sub(l) as i16 > 0);
        if ok {
            self.last_command = Some(last);
        }
        ok
    }

    /// A station sent the Arm pair. A sniffing rocket misses the first.
    fn arm(&mut self, from: usize) {
        let seq = self.uplink(from, ft::ARM);
        self.arm_tries += 1;
        if self.arm_tries >= 2 && self.gate(seq) && self.state == state::IDLE {
            self.state = state::ARMED;
            self.armed_at = Some(self.now());
            self.next_tel = 0.0;
        }
    }

    /// A station sent the Abort pair: it works in ARMED only, not once launched.
    fn abort(&mut self, from: usize) {
        let seq = self.uplink(from, ft::ABORT);
        if self.gate(seq) && self.state == state::ARMED {
            self.state = state::IDLE;
            self.armed_at = None;
            self.arm_tries = 0;
            self.next_hb = 0.0; // a heartbeat on entering Idle
        }
    }

    /// Whatever the rocket sends up to now, to every listener that hears it.
    pub fn tick(&mut self) {
        let now = self.now();
        let mut frames: Vec<(u8, Vec<u8>, f64)> = Vec::new(); // type, payload, range m
        let up_ms = (now * 1000.0) as u32;
        if self.state == state::IDLE && now >= self.next_hb {
            self.next_hb = now + HEARTBEAT_S;
            self.heartbeats += 1;
            let mut hb = vec![self.state, 0, 0];
            hb.extend((up_ms / 1000).to_le_bytes());
            frames.push((ft::HEARTBEAT, hb, 100.0));
            frames.push((ft::STATUS, crate::fake_board::sim_status(self.state, up_ms, self.heartbeats), 100.0));
        }
        if let Some(t_arm) = self.armed_at {
            while now >= self.next_tel {
                self.next_tel = if self.next_tel == 0.0 { now } else { self.next_tel } + TELEMETRY_S;
                let t = self.next_tel - TELEMETRY_S - t_arm - HOLD_S;
                let (e, n, up, vup, g) = flight_at(t);
                if t >= 0.0 && self.state == state::ARMED {
                    self.state = state::LAUNCHED;
                }
                if t > 10.0 && vup <= 0.0 && self.state == state::LAUNCHED {
                    self.state = state::RECOVERY;
                }
                let (lat, lon) = (PAD.0 + n / 111_320.0, PAD.1 + e / (111_320.0 * PAD.0.to_radians().cos()));
                let fields = radio::TelemetryFields {
                    state: self.state,
                    detected: detected_at(t),
                    uptime_ms: up_ms,
                    fresh: radio::FRESH_IMU | radio::FRESH_HIGHG | radio::FRESH_BARO | radio::FRESH_GNSS,
                    fix_type: 3,
                    accel: [0, 0, (g * 2048.0).round() as i16],
                    highg: [0, 0, (g / 0.78).round() as i8],
                    pressure_pa: (101_325.0 * (1.0 - (PAD.2 + up) / 44_330.8).powf(5.255)) as i32,
                    lat_e7: (lat * 1e7).round() as i32,
                    lon_e7: (lon * 1e7).round() as i32,
                    hmsl_mm: ((PAD.2 + up) * 1000.0) as i32,
                    vel_ned_mms: [(0.4 * WIND_E_MS * 1000.0) as i32, (WIND_E_MS * 1000.0) as i32, (-vup * 1000.0) as i32],
                    hacc_mm: 1500,
                    vacc_mm: 2500,
                    num_sv: 12,
                    ..Default::default()
                };
                frames.push((ft::TELEMETRY, fields.pack(), 300.0 + (e * e + n * n + up * up).sqrt()));
            }
        }
        for (ty, payload, range) in frames {
            let seq = self.seq;
            self.seq = self.seq.wrapping_add(1);
            for i in 0..self.listeners.len() {
                let (antenna, loss) = (self.listeners[i].antenna, self.listeners[i].loss);
                if self.rng.uniform() < loss {
                    continue;
                }
                // Free space at 915 MHz from +22 dBm, the yagi's 11 dBi gain.
                let gain = if antenna == Antenna::Yagi { 11.0 } else { 2.0 };
                let rssi = 22.0 + gain - (20.0 * range.log10() + 31.7) + self.rng.gauss(0.0, 2.0);
                let snr = (rssi + 117.0).min(12.0);
                let f = rx_payload(ty, seq, rssi, snr, &payload);
                self.listeners[i].inbox.push(f);
            }
        }
    }
}

/// A made-up Espressif MAC per simulated board (the d4:05:92 OUI), so the two differ.
fn mac_uid(a: Antenna) -> [u8; 12] {
    let mut u = [0u8; 12];
    u[..6].copy_from_slice(&[0xd4, 0x05, 0x92, 0x5a, 0x10, if a == Antenna::Yagi { 0x01 } else { 0x02 }]);
    u
}

/// One Heltec, as the app sees it over USB.
pub struct FakeStation {
    sky: Arc<Mutex<SimSky>>,
    me: usize,
    t0: f64,
    pub antenna: Antenna,
    pub dtr: bool,
    active: Values,
    saved: Values,
    reader: FrameReader,
    out: Vec<u8>,
    next_values: f64,
    heard: u32,
    sends: u32,
    /// The last frame's signal, as the SX1262 reported it (x2 dBm, x4 dB).
    last_rssi_x2: i16,
    last_snr_x4: i16,
    /// A config was saved to NVS (a new board runs the built-in defaults).
    has_saved: bool,
    /// The ESP32's MAC, then zeros, as main.cpp unique_id() fills it.
    uid: [u8; 12],
}

impl FakeStation {
    /// `loss`: the share of the rocket's frames this one misses.
    pub fn new(sky: Arc<Mutex<SimSky>>, antenna: Antenna, loss: f64) -> Self {
        let (me, t0) = {
            let mut s = sky.lock().unwrap();
            (s.listen(antenna, loss), s.now())
        };
        let c = cfg::defaults();
        let mut reader = FrameReader::new();
        reader.mark_synced();
        Self {
            sky,
            me,
            t0,
            antenna,
            dtr: false,
            active: c,
            saved: c,
            reader,
            out: Vec::new(),
            next_values: 0.0,
            heard: 0,
            sends: 0,
            last_rssi_x2: 0,
            last_snr_x4: 0,
            has_saved: false,
            uid: mac_uid(antenna),
        }
    }

    pub fn host_write(&mut self, data: &[u8]) {
        for fr in self.reader.feed(data) {
            self.handle(fr);
        }
    }

    pub fn host_read(&mut self) -> Vec<u8> {
        std::mem::take(&mut self.out)
    }

    fn send(&mut self, ty: u8, seq: u8, payload: &[u8]) {
        self.out.extend(p::encode_frame(ty, seq, payload));
    }

    fn ack(&mut self, fr: &Frame, res: u8, detail: u16) {
        self.send(msg::ACK, fr.seq, &Ack { for_type: fr.ty, result: res, detail }.pack());
    }

    fn values(&self, now: f64) -> Vec<p::Value> {
        use p::value_type::*;
        // ground_core.cpp flags(): on USB; RAM differs from flash; running defaults.
        let mut flags = p::FLAG_ON_USB_POWER;
        if !self.has_saved || self.active != self.saved {
            flags |= p::FLAG_CONFIG_UNSAVED;
        }
        if !self.has_saved {
            flags |= p::FLAG_CONFIG_DEFAULTS;
        }
        let rows: [(&str, u8, u32, &str, &str); 17] = [
            ("state", U8, state::IDLE as u32, "", "SELF_TEST,IDLE,ARMED,LAUNCHED,RECOVERY"),
            ("flags", U8, flags as u32, "", ""),
            ("antenna", U8, self.antenna as u32, "", "MONOPOLE,YAGI"),
            ("front_end", U8, 2, "", "UNKNOWN,GC1109 (V4.2),KCT8103L (V4.3)"),
            ("uptime", U32, ((now - self.t0) * 1000.0) as u32, "ms", ""),
            ("battery", U16, 0, "mV", ""),
            ("frames_heard", U32, self.heard, "", ""),
            ("frames_bad", U32, 0, "", ""),
            ("crc_errors", U32, 0, "", ""),
            ("last_rssi", I16, (self.last_rssi_x2 / 2) as i32 as u32, "dBm", ""),
            ("last_snr", I16, (self.last_snr_x4 / 4) as i32 as u32, "dB", ""),
            ("radio_setups", U32, 1, "", ""),
            ("radio_setup", U8, 0, "", SETUP),
            ("radio_device_errors", U16, 0, "", ""),
            ("radio_sends", U32, self.sends, "", ""),
            ("radio_send_errors", U32, 0, "", ""),
            ("stream_rate_hz", U16, 0, "Hz", ""),
        ];
        rows.iter()
            .enumerate()
            .map(|(i, (name, ty, v, unit, labels))| p::Value {
                index: i as u8,
                count: rows.len() as u8,
                ty: *ty,
                raw: *v,
                name: name.to_string(),
                unit: unit.to_string(),
                labels: labels.split(',').filter(|l| !l.is_empty()).map(String::from).collect(),
            })
            .collect()
    }

    fn send_values(&mut self, now: f64) {
        for v in self.values(now) {
            self.send(msg::VALUE, 0, &v.pack());
        }
    }

    fn handle(&mut self, fr: Frame) {
        let pl = fr.payload.clone();
        let now = self.sky.lock().unwrap().now();
        match fr.ty {
            msg::HELLO => {
                let info = p::Info {
                    protocol_version: p::PROTOCOL_VERSION,
                    config_version: cfg::CONFIG_VERSION,
                    config_size: cfg::SIZE as u16,
                    uptime_ms: ((now - self.t0) * 1000.0) as u32,
                    uid: self.uid,
                    fw_git: format!("heltec {}", self.antenna.name()),
                    build_unix: 0,
                };
                self.send(msg::INFO, fr.seq, &info.pack());
            }
            msg::GET_STATUS => {
                self.send_values(now);
                self.ack(&fr, result::OK, 0);
            }
            msg::SET_STREAM => self.ack(&fr, if pl.len() == 3 { result::OK } else { result::BAD_FRAME }, 0),
            msg::CONFIG_GET => {
                let v = match pl.first() {
                    Some(&slot::ACTIVE) => self.active,
                    Some(&slot::SAVED) => self.saved,
                    Some(&slot::DEFAULTS) => cfg::defaults(),
                    _ => return self.ack(&fr, result::BAD_VALUE, 0),
                };
                let mut out = vec![pl[0]];
                out.extend(cfg::pack(&v).expect("station config packs"));
                self.send(msg::CONFIG, fr.seq, &out);
            }
            msg::CONFIG_SET => match cfg::unpack(&pl) {
                Ok(v) => {
                    self.active = v;
                    self.ack(&fr, result::OK, 0);
                }
                Err(_) => self.ack(&fr, result::BAD_FRAME, 0),
            },
            msg::CONFIG_SAVE => {
                self.saved = self.active;
                self.has_saved = true;
                self.ack(&fr, result::OK, 0);
            }
            msg::CONFIG_REVERT => {
                self.active = self.saved;
                self.ack(&fr, result::OK, 0);
            }
            msg::RADIO_ARM | msg::RADIO_ABORT => {
                {
                    let mut sky = self.sky.lock().unwrap();
                    if fr.ty == msg::RADIO_ARM {
                        sky.arm(self.me)
                    } else {
                        sky.abort(self.me)
                    }
                }
                self.sends += 2;
                self.ack(&fr, result::OK, 0);
            }
            msg::STATION_SET => match pl.as_slice() {
                [0] | [1] => {
                    let a = if pl[0] == 1 { Antenna::Yagi } else { Antenna::Monopole };
                    self.antenna = a;
                    self.sky.lock().unwrap().listeners[self.me].antenna = a;
                    self.ack(&fr, result::OK, 0);
                }
                [v] => self.ack(&fr, result::BAD_VALUE, *v as u16),
                _ => self.ack(&fr, result::BAD_FRAME, 0),
            },
            _ => self.ack(&fr, result::NOT_IMPLEMENTED, 0),
        }
    }

    pub fn tick(&mut self) {
        let (now, heard) = {
            let mut sky = self.sky.lock().unwrap();
            sky.tick();
            (sky.now(), sky.take(self.me))
        };
        if !self.dtr {
            return;
        }
        if now >= self.next_values {
            self.next_values = now + 1.0;
            self.send_values(now);
        }
        for f in heard {
            if let Ok(rx) = radio::RadioRx::unpack(&f) {
                self.last_rssi_x2 = (rx.rssi_dbm * 2.0).round() as i16;
                self.last_snr_x4 = (rx.snr_db * 4.0).round() as i16;
            }
            self.heard += 1;
            self.send(msg::RADIO_RX, 0, &f);
        }
    }
}

/// The simulated pair the port list offers, sharing one sky.
pub fn pair() -> (FakeStation, FakeStation) {
    let sky = SimSky::new(monotonic());
    (FakeStation::new(sky.clone(), Antenna::Yagi, 0.10), FakeStation::new(sky, Antenna::Monopole, 0.30))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn manual() -> (Arc<Mutex<f64>>, Clock) {
        let t = Arc::new(Mutex::new(0.0));
        let t2 = t.clone();
        (t, Box::new(move || *t2.lock().unwrap()))
    }

    fn ask(s: &mut FakeStation, ty: u8, payload: &[u8]) -> Vec<Frame> {
        s.host_write(&p::encode_frame(ty, 9, payload));
        FrameReader::new().feed(&s.host_read())
    }

    #[test]
    fn both_stations_hear_the_same_frames_minus_their_losses() {
        let (t, clock) = manual();
        let sky = SimSky::new(clock);
        let (mut y, mut m) = (FakeStation::new(sky.clone(), Antenna::Yagi, 0.1), FakeStation::new(sky.clone(), Antenna::Monopole, 0.3));
        y.dtr = true;
        m.dtr = true;
        let mut seqs = [Vec::new(), Vec::new()];
        for i in 0..8000 {
            *t.lock().unwrap() = i as f64 * 0.05;
            for (k, s) in [&mut y, &mut m].into_iter().enumerate() {
                s.tick();
                for fr in FrameReader::new().feed(&s.host_read()) {
                    if fr.ty == msg::RADIO_RX {
                        seqs[k].push(radio::RadioRx::unpack(&fr.payload).unwrap().seq);
                    }
                }
            }
        }
        // 400 s of Idle: a heartbeat and a Status every 10 s, 80 frames.
        let (a, b) = (seqs[0].len() as f64, seqs[1].len() as f64);
        assert!((62.0..=79.0).contains(&a), "yagi heard {a}");
        assert!((42.0..=68.0).contains(&b), "monopole heard {b}");
        assert!(seqs[1].iter().any(|s| !seqs[0].contains(s)), "the monopole fills some of the yagi's gaps");
    }

    #[test]
    fn either_station_arms_and_the_rocket_flies() {
        let (t, clock) = manual();
        let sky = SimSky::new(clock);
        let (mut y, mut m) = (FakeStation::new(sky.clone(), Antenna::Yagi, 0.0), FakeStation::new(sky.clone(), Antenna::Monopole, 0.0));
        // Either antenna's Arm reaches the rocket (the app picks which sends).
        let ok = Ack::unpack(&ask(&mut m, msg::RADIO_ARM, &[])[0].payload).unwrap();
        assert_eq!(ok.result, result::OK);
        assert_eq!(sky.lock().unwrap().state(), state::IDLE, "the first Arm is missed");
        ask(&mut m, msg::RADIO_ARM, &[]);
        assert_eq!(sky.lock().unwrap().state(), state::ARMED, "armed by the monopole");
        ask(&mut y, msg::RADIO_ABORT, &[]);
        assert_eq!(sky.lock().unwrap().state(), state::ARMED, "the yagi's numbers are behind the monopole's: stale");
        ask(&mut m, msg::RADIO_ABORT, &[]);
        assert_eq!(sky.lock().unwrap().state(), state::IDLE, "aborted by the monopole");
        ask(&mut m, msg::RADIO_ARM, &[]);
        ask(&mut m, msg::RADIO_ARM, &[]);
        assert_eq!(sky.lock().unwrap().state(), state::ARMED);
        *t.lock().unwrap() = HOLD_S + 1.0;
        y.tick();
        assert_eq!(sky.lock().unwrap().state(), state::LAUNCHED);
        ask(&mut m, msg::RADIO_ABORT, &[]);
        assert_eq!(sky.lock().unwrap().state(), state::LAUNCHED, "Abort after launch is ignored");
        *t.lock().unwrap() = HOLD_S + 60.0;
        y.tick();
        assert_eq!(sky.lock().unwrap().state(), state::RECOVERY);
    }

    #[test]
    fn the_other_station_hears_the_arm_in_its_senders_numbering() {
        let (_, clock) = manual();
        let sky = SimSky::new(clock);
        let (mut y, mut m) = (FakeStation::new(sky.clone(), Antenna::Yagi, 0.0), FakeStation::new(sky.clone(), Antenna::Monopole, 0.0));
        y.dtr = true;
        m.dtr = true;
        ask(&mut y, msg::RADIO_ARM, &[]);
        m.tick();
        let heard: Vec<_> = FrameReader::new()
            .feed(&m.host_read())
            .into_iter()
            .filter(|f| f.ty == msg::RADIO_RX)
            .map(|f| radio::RadioRx::unpack(&f.payload).unwrap())
            .filter(|rx| rx.ty == ft::ARM)
            .map(|rx| rx.seq)
            .collect();
        assert_eq!(heard, [0, 1], "the yagi's own Arm pair, its own numbers");
        y.tick();
        let mine = FrameReader::new().feed(&y.host_read());
        assert!(
            !mine.iter().any(|f| f.ty == msg::RADIO_RX && radio::RadioRx::unpack(&f.payload).unwrap().ty == ft::ARM),
            "a station does not hear itself"
        );
    }

    #[test]
    fn the_station_names_its_antenna() {
        let (_, clock) = manual();
        let sky = SimSky::new(clock);
        let mut m = FakeStation::new(sky, Antenna::Monopole, 0.0);
        let info = p::Info::unpack(&ask(&mut m, msg::HELLO, &[])[0].payload).unwrap();
        assert_eq!(info.fw_git, "heltec monopole");
        ask(&mut m, msg::STATION_SET, &[1]);
        assert_eq!(m.antenna, Antenna::Yagi);
    }

    #[test]
    fn the_flight_goes_up_and_comes_down_downwind() {
        let (_, up0, ..) = flight_at(0.0);
        let (e, _, up, ..) = flight_at(20.0);
        let (_, _, down, ..) = flight_at(400.0);
        assert_eq!(up0, 0.0);
        assert!(up > 1000.0 && e > 100.0, "{up} {e}");
        assert_eq!(down, 0.0);
    }
}
