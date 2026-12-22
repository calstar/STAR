//! Two ground stations heard as one (PROTOCOL.md §8.1).
//!
//! The field station is two receivers, a yagi and a monopole, each on its own
//! USB port. The board the app connected to is the first; the second is
//! opened here, beside it. Every frame either one hears goes through
//! [`Merge`]: the first copy is the rocket's, a second copy only counts toward
//! that station's reception. The radio frame's sequence number says how many
//! the rocket sent, so each station's share and the merged loss are known.
//!
//! Every copy, duplicates included, is written to a radio log as it arrives
//! ([`RadioLog`]): replaying it ([`Replay`]) runs the same merge again.

use std::collections::HashMap;
use std::fs::File;
use std::io::{BufRead, BufReader, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use serde::Serialize;

use super::Purpose;
use crate::config::Values;
use crate::link::Client;
use crate::protocol::{self as p, Info};
use crate::radio::RadioRx;

/// A copy heard again within this long is the same frame.
const DUP_WINDOW: Duration = Duration::from_secs(10);
/// A sequence number this far behind the newest is a restarted rocket, not a
/// late copy (two stations deliver the same frame milliseconds apart).
const LATE: u16 = 64;
/// Further ahead than this is a restart too, not lost frames.
const MAX_GAP: u16 = 2000;

/// Radio fields both stations and the rocket must agree on.
pub const RADIO_KEYS: [&str; 5] = ["radio_freq_hz", "radio_sf", "radio_bw_hz", "radio_cr", "radio_sync_word"];

/// Which of the app's two links a frame or a command is on.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Link {
    Primary = 0,
    Second = 1,
}

/// "yagi" or "monopole", from its antenna row or its INFO; "receiver" if
/// neither says.
pub fn station_name(values: &[Option<p::Value>], info: Option<&Info>) -> String {
    if let Some(l) = values.iter().flatten().find(|v| v.name == "antenna").and_then(|v| v.label()) {
        return l.to_lowercase();
    }
    match info.map(|i| i.fw_git.as_str()) {
        Some(g) if g.starts_with("heltec ") => g["heltec ".len()..].to_string(),
        _ => "receiver".into(),
    }
}

/// A board's ID as people read it: a Heltec's is its ESP32 MAC (the first 6
/// bytes, as esptool and the box label print it), a flight computer's the
/// STM32's 96-bit UID in hex.
pub fn board_id(info: Option<&Info>) -> String {
    let Some(i) = info else { return String::new() };
    if is_station(Some(i)) {
        i.uid[..6].iter().map(|b| format!("{b:02x}")).collect::<Vec<_>>().join(":")
    } else {
        i.uid.iter().map(|b| format!("{b:02X}")).collect::<Vec<_>>().join(" ")
    }
}

/// A Heltec ground station (its INFO names it), not a flight computer.
pub fn is_station(info: Option<&Info>) -> bool {
    info.is_some_and(|i| i.fw_git.starts_with("heltec"))
}

/// The second station's link and what it has said.
pub struct Second {
    pub client: Client<Purpose>,
    pub port: String,
    pub conn: String,
    pub values: Vec<Option<p::Value>>,
    /// Its ACTIVE config, as last read.
    pub config: Option<Values>,
}

impl Second {
    pub fn name(&self) -> String {
        station_name(&self.values, self.client.info.as_ref())
    }
}

/// The radio settings that differ, worded; empty when they match.
pub fn radio_mismatch(a: &Values, b: &Values) -> Vec<String> {
    RADIO_KEYS
        .iter()
        .filter(|k| a[**k] != b[**k])
        .map(|k| {
            let f = crate::config::by_key(k);
            format!("{}: {} here, {} there", f.label, f.show(a[*k]), f.show(b[*k]))
        })
        .collect()
}

#[derive(Default, Clone, Debug, PartialEq)]
pub struct StationStats {
    pub name: String,
    pub heard: u64,
    /// Frames no other station heard (counted once the copy window closes).
    pub alone: u64,
    pub last: Option<(Instant, f64, f64)>,
}

#[derive(PartialEq)]
enum Step {
    Restart,
    Ahead(u16),
    Late,
}

struct Seen {
    at: Instant,
    by: u8, // bit per Link
}

/// A frame a ground station sends to the rocket (frame.h FrameType Arm, Abort).
pub fn uplink(ty: u8) -> bool {
    ty == crate::radio::frame_type::ARM || ty == crate::radio::frame_type::ABORT
}

/// One stream from two stations: the first copy of each frame passes.
#[derive(Default)]
pub struct Merge {
    seen: HashMap<(u16, u8, u32), Seen>,
    last_seq: Option<u16>,
    /// The last new frame was sent before one already heard (the other
    /// station delivered it late): what it says is old.
    pub late: bool,
    /// Frames the rocket sent since the first heard, by sequence number.
    pub expected: u64,
    /// Frames heard by at least one station.
    pub unique: u64,
    pub stations: [StationStats; 2],
}

impl Merge {
    /// True the first time this frame is heard, by either station. A ground
    /// station's own Arm / Abort, heard by the other station, is not the
    /// rocket's: it never enters the merge, the shares or the loss count
    /// (its sequence numbers are the station's, not the rocket's).
    pub fn first(&mut self, now: Instant, link: Link, name: &str, rx: &RadioRx) -> bool {
        if uplink(rx.ty) {
            return false;
        }
        self.prune(now);
        let st = &mut self.stations[link as usize];
        st.name = name.to_string();
        st.heard += 1;
        st.last = Some((now, rx.rssi_dbm, rx.snr_db));
        let key = (rx.seq, rx.ty, crc32fast::hash(&rx.payload));
        if let Some(s) = self.seen.get_mut(&key) {
            s.by |= 1 << link as u8;
            return false;
        }
        self.seen.insert(key, Seen { at: now, by: 1 << link as u8 });
        self.unique += 1;
        // What this sequence number says about frames nobody heard.
        let step = match self.last_seq {
            None => Step::Restart,
            Some(l) => {
                let (ahead, behind) = (rx.seq.wrapping_sub(l), l.wrapping_sub(rx.seq));
                if ahead != 0 && ahead <= MAX_GAP {
                    Step::Ahead(ahead)
                } else if ahead != 0 && behind <= LATE {
                    Step::Late // its number was already counted
                } else {
                    Step::Restart // same number with new content, or a jump: a restarted rocket
                }
            }
        };
        self.expected += match step {
            Step::Restart => 1,
            Step::Ahead(a) => a as u64,
            Step::Late => 0,
        };
        self.late = step == Step::Late;
        if !self.late {
            self.last_seq = Some(rx.seq);
        }
        true
    }

    fn prune(&mut self, now: Instant) {
        let stations = &mut self.stations;
        self.seen.retain(|_, s| {
            let keep = now.duration_since(s.at) < DUP_WINDOW;
            if !keep && s.by.count_ones() == 1 {
                stations[s.by.trailing_zeros() as usize].alone += 1;
            }
            keep
        });
    }

    /// Lost frames, merged: the rocket sent `expected`, nobody heard the rest.
    pub fn lost(&self) -> u64 {
        self.expected.saturating_sub(self.unique)
    }
}

/// The radio log reaches the disk at least this often.
pub const LOG_FLUSH: Duration = Duration::from_secs(1);

/// Every radio frame either station delivered, as it arrived: one JSON line
/// each, `{"t": s since the log began, "station": "yagi", "rx": RADIO_RX hex}`.
pub struct RadioLog {
    out: BufWriter<File>,
    pub path: PathBuf,
    t0: Instant,
    pub lines: u64,
    flushed: Instant,
    /// Lines written since the last flush.
    dirty: bool,
}

impl RadioLog {
    /// `Radio 2026-12-05 181500.jsonl` under `root`.
    pub fn create(root: &Path) -> std::io::Result<Self> {
        std::fs::create_dir_all(root)?;
        let t = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
        let (y, mo, d, h, mi, s) = super::format::utc(t);
        let path = root.join(format!("Radio {y:04}-{mo:02}-{d:02} {h:02}{mi:02}{s:02}.jsonl"));
        let out = BufWriter::new(File::create(&path)?);
        Ok(Self { out, path, t0: Instant::now(), lines: 0, flushed: Instant::now(), dirty: false })
    }

    pub fn write(&mut self, now: Instant, station: &str, rx: &RadioRx) -> std::io::Result<()> {
        let line = serde_json::json!({
            "t": (now.duration_since(self.t0).as_secs_f64() * 1000.0).round() / 1000.0,
            "station": station,
            "rx": hex(&rx.pack()),
        });
        writeln!(self.out, "{line}")?;
        self.lines += 1;
        self.dirty = true;
        self.tick(now)
    }

    /// Flushes once a second while there is something unwritten. Called on
    /// every frame and from the controller's pass, so the last frames reach
    /// the disk even when the frames stop (out of range, landed) and a crash
    /// comes before the next one: a crash loses at most a second.
    pub fn tick(&mut self, now: Instant) -> std::io::Result<()> {
        if self.dirty && now.saturating_duration_since(self.flushed) >= LOG_FLUSH {
            self.flushed = now;
            self.dirty = false;
            self.out.flush()?;
        }
        Ok(())
    }

    pub fn flush(&mut self) {
        self.dirty = false;
        let _ = self.out.flush();
    }
}

impl Drop for RadioLog {
    fn drop(&mut self) {
        self.flush();
    }
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn unhex(s: &str) -> Result<Vec<u8>, String> {
    if !s.len().is_multiple_of(2) {
        return Err("odd hex".into());
    }
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).map_err(|e| e.to_string())).collect()
}

/// One logged copy: when, which station, what.
#[derive(Clone, Debug, PartialEq)]
pub struct Logged {
    pub t: f64,
    pub station: String,
    pub rx: RadioRx,
}

pub fn read_log(path: &Path) -> Result<Vec<Logged>, String> {
    let f = File::open(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let mut out = Vec::new();
    for (n, line) in BufReader::new(f).lines().enumerate() {
        let line = line.map_err(|e| e.to_string())?;
        if line.trim().is_empty() {
            continue;
        }
        let bad = |e: String| format!("line {}: {e}", n + 1);
        let v: serde_json::Value = serde_json::from_str(&line).map_err(|e| bad(e.to_string()))?;
        let t = v["t"].as_f64().ok_or_else(|| bad("no time".into()))?;
        let station = v["station"].as_str().unwrap_or("receiver").to_string();
        let rx = RadioRx::unpack(&unhex(v["rx"].as_str().ok_or_else(|| bad("no frame".into()))?).map_err(bad)?).map_err(bad)?;
        out.push(Logged { t, station, rx });
    }
    if out.is_empty() {
        return Err(format!("{} holds no radio frames", path.display()));
    }
    Ok(out)
}

/// A radio log played back at its own pace (or faster).
pub struct Replay {
    pub name: String,
    frames: Vec<Logged>,
    next: usize,
    started: Instant,
    pub speed: f64,
    /// Log time already played when `started` was last set.
    offset: f64,
}

impl Replay {
    pub fn new(path: &Path) -> Result<Self, String> {
        let frames = read_log(path)?;
        let name = path.file_name().map_or_else(|| path.display().to_string(), |n| n.to_string_lossy().into_owned());
        Ok(Self { name, frames, next: 0, started: Instant::now(), speed: 1.0, offset: 0.0 })
    }

    fn played(&self) -> f64 {
        self.offset + self.started.elapsed().as_secs_f64() * self.speed
    }

    pub fn set_speed(&mut self, speed: f64) {
        self.offset = self.played();
        self.started = Instant::now();
        self.speed = speed.clamp(0.25, 64.0);
    }

    /// The copies due by now.
    pub fn due(&mut self) -> Vec<Logged> {
        let played = self.played();
        let start = self.next;
        while self.next < self.frames.len() && self.frames[self.next].t <= played {
            self.next += 1;
        }
        self.frames[start..self.next].to_vec()
    }

    pub fn done(&self) -> bool {
        self.next >= self.frames.len()
    }

    /// "1:05 of 12:40, 4x".
    pub fn progress(&self) -> String {
        let end = self.frames.last().map_or(0.0, |f| f.t);
        let at = self.played().min(end);
        let speed = if self.speed == 1.0 { String::new() } else { format!(", {}x", self.speed) };
        format!("{} of {}{speed}", mmss(at), mmss(end))
    }
}

fn mmss(s: f64) -> String {
    let s = s.max(0.0) as u64;
    format!("{}:{:02}", s / 60, s % 60)
}

/// One station as the Ground tab shows it.
#[derive(Serialize, Clone, Debug, PartialEq, Default)]
pub struct StationView {
    pub name: String,
    /// "COM7", or "replay".
    pub port: String,
    pub heard: String,
    /// Its share of what the rocket sent, "91 %".
    pub share: String,
    pub alone: String,
    pub signal: String,
    pub last: String,
    pub stale: bool,
    /// It sends Arm / Abort.
    pub arms: bool,
    /// Its board ID (a Heltec's MAC); empty in a replay.
    pub id: String,
}

pub fn station_views(m: &Merge, ports: [&str; 2], ids: &[String; 2], arming: Option<Link>) -> Vec<StationView> {
    let mut out = Vec::new();
    for (i, s) in m.stations.iter().enumerate() {
        if s.name.is_empty() && ports[i].is_empty() {
            continue;
        }
        let pct = |n: u64| if m.expected == 0 { "—".to_string() } else { format!("{:.0} %", 100.0 * n as f64 / m.expected as f64) };
        out.push(StationView {
            name: if s.name.is_empty() { "station".into() } else { s.name.clone() },
            port: ports[i].to_string(),
            heard: s.heard.to_string(),
            share: pct(s.heard),
            alone: s.alone.to_string(),
            signal: s.last.map_or_else(|| "—".into(), |(_, r, n)| format!("{r:.0} dBm, {n:.1} dB")),
            last: s.last.map_or_else(|| "nothing yet".into(), |(t, ..)| format!("{:.0} s ago", t.elapsed().as_secs_f64())),
            stale: s.last.is_some_and(|(t, ..)| t.elapsed() >= Duration::from_secs(15)),
            arms: arming == Some(if i == 0 { Link::Primary } else { Link::Second }),
            id: ids[i].clone(),
        });
    }
    out
}

/// "412 frames from the rocket, 9 lost by both (2.1 %)".
pub fn merged_text(m: &Merge) -> String {
    if m.expected == 0 {
        return String::new();
    }
    let lost = m.lost();
    format!("{} frames from the rocket, {lost} lost by every station ({:.1} %)", m.unique, 100.0 * lost as f64 / m.expected as f64)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rx(seq: u16, payload: u8) -> RadioRx {
        RadioRx { ty: 0x21, seq, rssi_dbm: -80.0, snr_db: 5.0, payload: vec![payload; 4] }
    }

    #[test]
    fn a_frame_heard_twice_passes_once() {
        let mut m = Merge::default();
        let t = Instant::now();
        assert!(m.first(t, Link::Primary, "yagi", &rx(10, 1)));
        assert!(!m.first(t, Link::Second, "monopole", &rx(10, 1)));
        assert!(m.first(t, Link::Second, "monopole", &rx(11, 2)), "the monopole fills a gap");
        assert!(m.first(t, Link::Primary, "yagi", &rx(14, 5)));
        assert_eq!((m.unique, m.expected, m.lost()), (3, 5, 2), "12 and 13: lost by both");
        assert_eq!((m.stations[0].heard, m.stations[1].heard), (2, 2));
    }

    #[test]
    fn the_other_stations_arm_is_not_a_rocket_frame() {
        // The monopole hears the yagi's Arm pair (its own seq 6, 7) between
        // the rocket's 137 and 138: nothing is lost, nothing is merged.
        let mut m = Merge::default();
        let t = Instant::now();
        let arm = |seq| RadioRx { ty: crate::radio::frame_type::ARM, seq, rssi_dbm: -20.0, snr_db: 10.0, payload: vec![1; 4] };
        assert!(m.first(t, Link::Primary, "yagi", &rx(137, 1)));
        assert!(!m.first(t, Link::Second, "monopole", &arm(6)));
        assert!(!m.first(t, Link::Second, "monopole", &arm(7)));
        assert!(m.first(t, Link::Primary, "yagi", &rx(138, 2)));
        assert_eq!((m.unique, m.expected, m.lost()), (2, 2, 0));
        assert_eq!(m.stations[1].heard, 0, "the monopole heard no rocket frame");
    }

    #[test]
    fn a_late_copy_is_not_counted_again_and_wraps_are_steps() {
        let mut m = Merge::default();
        let t = Instant::now();
        m.first(t, Link::Primary, "yagi", &rx(65534, 1));
        m.first(t, Link::Primary, "yagi", &rx(1, 2)); // across the wrap: 65535, 0 lost
        assert!(m.first(t, Link::Second, "monopole", &rx(0, 3)), "a late frame the yagi missed");
        assert_eq!((m.unique, m.expected), (3, 4));
    }

    #[test]
    fn a_rocket_that_restarts_its_count_is_not_thousands_lost() {
        let mut m = Merge::default();
        let t = Instant::now();
        m.first(t, Link::Primary, "yagi", &rx(5000, 1));
        assert!(m.first(t, Link::Primary, "yagi", &rx(0, 2)), "new content: a new frame");
        m.first(t, Link::Primary, "yagi", &rx(1, 3));
        assert_eq!((m.unique, m.expected, m.lost()), (3, 3, 0));
    }

    #[test]
    fn frames_only_one_station_heard_are_counted_when_the_window_closes() {
        let mut m = Merge::default();
        let t = Instant::now();
        m.first(t, Link::Primary, "yagi", &rx(1, 1));
        m.first(t, Link::Second, "monopole", &rx(1, 1));
        m.first(t, Link::Second, "monopole", &rx(2, 2));
        m.first(t + DUP_WINDOW + Duration::from_secs(1), Link::Primary, "yagi", &rx(3, 3));
        assert_eq!((m.stations[0].alone, m.stations[1].alone), (0, 1));
    }

    #[test]
    fn the_log_reads_back_what_was_written() {
        let dir = tempfile::tempdir().unwrap();
        let mut log = RadioLog::create(dir.path()).unwrap();
        let (a, b) = (rx(7, 9), RadioRx { rssi_dbm: -101.5, snr_db: -7.25, ..rx(8, 4) });
        log.write(Instant::now(), "yagi", &a).unwrap();
        log.write(Instant::now(), "monopole", &b).unwrap();
        let path = log.path.clone();
        drop(log);
        let back = read_log(&path).unwrap();
        assert_eq!(back.iter().map(|l| (l.station.as_str(), l.rx.clone())).collect::<Vec<_>>(), [("yagi", a), ("monopole", b)]);
        assert!(path.file_name().unwrap().to_string_lossy().starts_with("Radio "));
    }

    #[test]
    fn the_last_frames_reach_the_disk_when_the_frames_stop() {
        let dir = tempfile::tempdir().unwrap();
        let mut log = RadioLog::create(dir.path()).unwrap();
        let t = Instant::now();
        log.write(t, "yagi", &rx(1, 1)).unwrap();
        log.write(t, "yagi", &rx(2, 1)).unwrap();
        let on_disk = |log: &RadioLog| std::fs::read_to_string(&log.path).unwrap().lines().count();
        // No frame comes after these two (the rocket landed out of range);
        // only the controller's pass runs. The log is still open: a crash
        // now must not lose them.
        log.tick(t + Duration::from_millis(500)).unwrap();
        log.tick(t + LOG_FLUSH + Duration::from_millis(10)).unwrap();
        assert_eq!(on_disk(&log), 2, "both frames on the disk without another frame or a close");
        assert!(!log.dirty);
    }

    #[test]
    fn replay_plays_at_its_pace() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("r.jsonl");
        let line = |t: f64, seq: u16| format!("{{\"t\":{t},\"station\":\"yagi\",\"rx\":\"{}\"}}\n", hex(&rx(seq, 1).pack()));
        std::fs::write(&path, line(0.0, 1) + &line(30.0, 2)).unwrap();
        let mut r = Replay::new(&path).unwrap();
        assert_eq!(r.due().len(), 1);
        assert!(r.due().is_empty() && !r.done());
        r.set_speed(64.0);
        r.offset = 29.99;
        std::thread::sleep(Duration::from_millis(5));
        assert_eq!(r.due().len(), 1);
        assert!(r.done());
        assert!(read_log(&dir.path().join("missing.jsonl")).is_err());
    }

    #[test]
    fn names_come_from_the_antenna_row_or_info() {
        let info = |g: &str| Info {
            protocol_version: 1,
            config_version: 2,
            config_size: 43,
            uptime_ms: 0,
            uid: [0; 12],
            fw_git: g.into(),
            build_unix: 0,
        };
        assert_eq!(station_name(&[], Some(&info("heltec monopole"))), "monopole");
        assert_eq!(station_name(&[], Some(&info("abc1234"))), "receiver");
        assert!(is_station(Some(&info("heltec yagi"))) && !is_station(Some(&info("abc1234"))));
    }
}
