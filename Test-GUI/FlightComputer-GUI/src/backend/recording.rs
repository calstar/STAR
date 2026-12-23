//! Flight data recording: every live sample (USB stream, or the rocket's
//! telemetry on a ground station) from the moment the rocket is armed until STOP is
//! pressed. Each row goes to a CSV file as it arrives
//! (`Documents/STAR Flights/Flight data <date time>.csv`) and the file is
//! flushed at least every [`FLUSH`], so a crash or a forgotten button loses at
//! most that much. The rows are also kept in memory for *Save a copy*.

use std::fmt::Write as _;
use std::fs::File;
use std::io::{BufWriter, Write as _};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use serde::Serialize;

use crate::records::{self as rec, Decoded, REC_BARO, REC_GNSS, REC_HIGHG, REC_IMU};

/// The longest a recorded row waits in memory before it is on disk.
pub const FLUSH: Duration = Duration::from_millis(500);

#[derive(Clone, Copy, Debug, PartialEq, Default)]
enum Phase {
    /// Waiting for the rocket to arm.
    #[default]
    Waiting,
    Recording,
    /// STOP pressed: the file is closed; the rows are kept until the next arm.
    Stopped,
}

/// The CSV being written while recording.
struct CsvFile {
    out: BufWriter<File>,
    flushed: Instant,
}

#[derive(Default)]
pub struct Recorder {
    phase: Phase,
    t0: Option<Instant>,
    rows: Vec<(f64, Decoded)>,
    was_armed: bool,
    /// Where this recording is written (set on arm, kept after STOP).
    path: Option<PathBuf>,
    file: Option<CsvFile>,
    /// Why the file could not be written: the recording goes on in memory.
    file_error: Option<String>,
    /// A file error not yet shown to the operator (see [`Recorder::take_error`]).
    unreported: Option<String>,
    /// A copy saved with *Save a copy*.
    saved_to: Option<String>,
}

#[derive(Serialize, Clone, Debug, PartialEq, Default)]
pub struct RecordingView {
    /// "waiting", "recording" or "stopped".
    pub phase: String,
    pub text: String,
    /// The file being (or last) written, if it could be.
    pub path: Option<String>,
    /// Set when writing the file failed: what to tell the operator.
    pub error: Option<String>,
    pub can_stop: bool,
    pub can_save: bool,
}

fn kind(d: &Decoded) -> u8 {
    match d {
        Decoded::Imu(_) => REC_IMU,
        Decoded::HighG(_) => REC_HIGHG,
        Decoded::Baro(_) => REC_BARO,
        Decoded::Gnss(_) => REC_GNSS,
    }
}

/// The header line: time, sensor, then every sensor's columns.
fn header() -> String {
    let mut out = String::from("t_s,sensor");
    for t in rec::SENSORS {
        for c in rec::columns(t) {
            let _ = write!(out, ",{}_{c}", rec::name(t));
        }
    }
    out.push('\n');
    out
}

/// One row: its own sensor's columns filled, the others blank.
fn row(out: &mut String, t: f64, d: &Decoded) {
    let k = kind(d);
    let _ = write!(out, "{t:.6},{}", rec::name(k));
    for s in rec::SENSORS {
        if s == k {
            for v in d.csv() {
                let _ = write!(out, ",{v}");
            }
        } else {
            out.push_str(&",".repeat(rec::columns(s).len()));
        }
    }
    out.push('\n');
}

/// `Flight data 2026-12-05 181500.csv` (UTC), with ` (2)`... if that is taken.
fn new_path(root: &Path) -> PathBuf {
    let t = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let (y, mo, d, h, mi, s) = super::format::utc(t);
    let stem = format!("Flight data {y:04}-{mo:02}-{d:02} {h:02}{mi:02}{s:02}");
    let mut path = root.join(format!("{stem}.csv"));
    let mut n = 2;
    while path.exists() {
        path = root.join(format!("{stem} ({n}).csv"));
        n += 1;
    }
    path
}

impl Recorder {
    /// Called with the rocket's armed state on every pass: arming starts a new
    /// recording, written under `root`. Also flushes the file when it is due,
    /// so the last rows reach the disk even if the samples stop coming.
    pub fn on_armed(&mut self, armed: bool, root: &Path) {
        if armed && !self.was_armed && self.phase != Phase::Recording {
            self.phase = Phase::Recording;
            self.t0 = Some(Instant::now());
            self.rows.clear();
            self.saved_to = None;
            self.file_error = None;
            self.file = None;
            let path = new_path(root);
            let opened = std::fs::create_dir_all(root).and_then(|_| File::create(&path)).and_then(|f| {
                let mut out = BufWriter::new(f);
                out.write_all(header().as_bytes())?;
                out.flush()?;
                Ok(out)
            });
            match opened {
                Ok(out) => self.file = Some(CsvFile { out, flushed: Instant::now() }),
                Err(e) => self.fail(format!("Could not create {}: {e}", path.display())),
            }
            self.path = Some(path);
        }
        self.was_armed = armed;
        if self.file.as_ref().is_some_and(|f| f.flushed.elapsed() >= FLUSH) {
            self.flush();
        }
    }

    pub fn on_sample(&mut self, d: Decoded) {
        if self.phase != Phase::Recording {
            return;
        }
        let t = self.t0.map_or(0.0, |t0| t0.elapsed().as_secs_f64());
        let written = self.file.as_mut().map(|f| {
            let mut line = String::new();
            row(&mut line, t, &d);
            f.out.write_all(line.as_bytes()).map(|()| f.flushed.elapsed() >= FLUSH)
        });
        self.rows.push((t, d));
        match written {
            Some(Err(e)) => self.fail(format!("Could not write {}: {e}", self.where_())),
            Some(Ok(true)) => self.flush(),
            _ => {}
        }
    }

    /// STOP: the file is flushed and closed.
    pub fn stop(&mut self) {
        if self.phase != Phase::Recording {
            return;
        }
        self.phase = Phase::Stopped;
        if let Some(f) = self.file.take() {
            if let Err(e) = f.out.into_inner().map_err(|e| e.into_error()).and_then(|f| f.sync_all()) {
                self.fail(format!("Could not finish {}: {e}", self.where_()));
            }
        }
    }

    fn flush(&mut self) {
        let Some(f) = self.file.as_mut() else { return };
        f.flushed = Instant::now();
        if let Err(e) = f.out.flush() {
            self.fail(format!("Could not write {}: {e}", self.where_()));
        }
    }

    /// The file is given up (the rows stay in memory). The first error waits
    /// in [`Recorder::take_error`] for the window.
    fn fail(&mut self, e: String) {
        self.file = None;
        if self.file_error.is_none() {
            self.unreported = Some(e.clone());
        }
        self.file_error = Some(e);
    }

    /// A file error that has not been shown yet; each is returned once.
    pub fn take_error(&mut self) -> Option<String> {
        self.unreported.take()
    }

    fn where_(&self) -> String {
        self.path.as_ref().map_or_else(|| "the recording".into(), |p| p.display().to_string())
    }

    /// The whole recording as one CSV (what *Save a copy* writes).
    pub fn csv(&self) -> String {
        let mut out = header();
        for (t, d) in &self.rows {
            row(&mut out, *t, d);
        }
        out
    }

    pub fn save(&mut self, path: &Path) -> Result<(), String> {
        std::fs::write(path, self.csv()).map_err(|e| format!("Could not write {}: {e}", path.display()))?;
        self.saved_to = Some(path.display().to_string());
        Ok(())
    }

    pub fn view(&self) -> RecordingView {
        let n = self.rows.len();
        let secs = self.rows.last().map_or(0.0, |r| r.0);
        let file = self.path.as_ref().and_then(|p| p.file_name()).map(|f| f.to_string_lossy().into_owned());
        let on_disk = self.file_error.is_none() && file.is_some();
        let (phase, text) = match self.phase {
            Phase::Waiting => ("waiting", "Recording starts when the rocket is armed".to_string()),
            Phase::Recording if on_disk => ("recording", format!("Recording: {n} samples, {secs:.1} s")),
            Phase::Recording => ("recording", format!("Recording in memory only: {n} samples, {secs:.1} s")),
            Phase::Stopped => (
                "stopped",
                match (&self.saved_to, on_disk) {
                    (Some(p), _) => format!("Saved {n} samples; a copy is in {p}"),
                    (None, true) => format!("Saved {n} samples, {secs:.1} s"),
                    (None, false) => format!("Stopped: {n} samples, {secs:.1} s, not saved"),
                },
            ),
        };
        RecordingView {
            phase: phase.into(),
            text,
            path: if on_disk { self.path.as_ref().map(|p| p.display().to_string()) } else { None },
            error: self.file_error.clone(),
            can_stop: self.phase == Phase::Recording,
            can_save: self.phase == Phase::Stopped && n > 0,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::records::Baro;

    fn baro() -> Decoded {
        Decoded::Baro(Baro { t_us: 0, temp_c: 20.0, pressure_pa: 101325.0, altitude_m: 0.0 })
    }

    fn on_disk(path: &Path) -> String {
        std::fs::read_to_string(path).unwrap()
    }

    #[test]
    fn records_only_from_arm_to_stop() {
        let dir = tempfile::tempdir().unwrap();
        let mut r = Recorder::default();
        r.on_sample(baro());
        assert_eq!(r.view().phase, "waiting");
        r.on_armed(true, dir.path());
        r.on_sample(baro());
        r.on_sample(baro());
        assert!(r.view().can_stop && !r.view().can_save);
        r.stop();
        r.on_sample(baro());
        let v = r.view();
        assert!(v.can_save && !v.can_stop, "{v:?}");
        let csv = r.csv();
        assert_eq!(csv.lines().count(), 3, "{csv}");
        let width = csv.lines().next().unwrap().split(',').count();
        assert!(csv.lines().all(|l| l.split(',').count() == width), "{csv}");
        // The file on disk is the same recording, with no button pressed.
        assert_eq!(on_disk(Path::new(v.path.as_deref().unwrap())), csv);
        // Staying armed does not restart; a new arm does, into a new file.
        r.on_armed(true, dir.path());
        assert_eq!(r.view().phase, "stopped");
        r.on_armed(false, dir.path());
        r.on_armed(true, dir.path());
        assert_eq!(r.view().phase, "recording");
        assert!(r.rows.is_empty());
        assert_ne!(r.view().path, v.path, "a second arm in the same second must not overwrite the first");
        assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 2);
    }

    /// Nobody presses Stop and the app dies: what was recorded more than
    /// FLUSH ago is already in the file.
    #[test]
    fn rows_reach_the_disk_without_stop() {
        let dir = tempfile::tempdir().unwrap();
        let mut r = Recorder::default();
        r.on_armed(true, dir.path());
        let path = PathBuf::from(r.view().path.unwrap());
        assert!(path.starts_with(dir.path()));
        assert!(path.file_name().unwrap().to_string_lossy().starts_with("Flight data "));
        // The header is there from the moment of arming.
        assert_eq!(on_disk(&path), header());
        r.on_sample(baro());
        r.on_sample(baro());
        std::thread::sleep(FLUSH);
        // The samples stop (radio lost): the controller's pass still flushes.
        r.on_armed(true, dir.path());
        assert_eq!(on_disk(&path).lines().count(), 3);
        r.on_sample(baro());
        std::thread::sleep(FLUSH);
        r.on_sample(baro());
        assert_eq!(on_disk(&path).lines().count(), 5);
        // A crash: the recorder is gone without Stop; nothing recorded is lost.
        let csv = r.csv();
        std::mem::forget(r);
        assert_eq!(on_disk(&path), csv);
    }

    /// A folder that cannot be written: the recording goes on in memory,
    /// the operator is told once, and Save a copy still works.
    #[test]
    fn an_unwritable_folder_records_in_memory_and_says_so() {
        let dir = tempfile::tempdir().unwrap();
        let blocked = dir.path().join("not a folder");
        std::fs::write(&blocked, "").unwrap();
        let mut r = Recorder::default();
        r.on_armed(true, &blocked);
        let e = r.take_error().expect("the failure is reported");
        assert!(e.contains("Could not create"), "{e}");
        assert_eq!(r.take_error(), None, "reported once");
        r.on_sample(baro());
        let v = r.view();
        assert_eq!(v.path, None);
        assert!(v.error.is_some() && v.text.contains("in memory only"), "{v:?}");
        r.stop();
        assert!(r.view().text.contains("not saved"), "{:?}", r.view());
        let copy = dir.path().join("copy.csv");
        r.save(&copy).unwrap();
        assert_eq!(on_disk(&copy).lines().count(), 2);
    }
}
