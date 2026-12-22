//! Config: read, edit, apply and save the board's settings.
//!
//! Apply sends CONFIG_SET (the board validates and runs it from RAM); Save sends
//! CONFIG_SAVE (the board writes it to internal flash and boots with it from
//! then on). After each step the app reads the board's copy back and compares
//! it with what it sent, so "Saved" here means the board reported those exact
//! bytes back from flash.
//!
//! The editor lives here too: the window sends each field's text as typed and
//! gets back the parsed value, the checks and the radio figures. Apply and Save
//! are refused here, not just greyed out there, when the checks fail.

use std::collections::{BTreeMap, HashMap};
use std::path::Path;

use serde::{Deserialize, Serialize};

use super::format::Tone;
use super::{payload_of, Purpose, Shared};
use crate::config::{self as cfg, Field, Values};
use crate::lora;
use crate::protocol::{self as p, msg, slot, Frame};

/// Frame overhead + heartbeat payload (src/frame.h).
pub const HEARTBEAT_PAYLOAD: i64 = 7 + 7;
const SAVE_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(5);
const FREQ_KEY: &str = "radio_freq_hz";
const MASK_KEY: &str = "gnss_constellations";
const MODULATION: [&str; 3] = ["radio_sf", "radio_bw_hz", "radio_cr"];
/// The heartbeat interval fields, and how the duty lines name them. Armed, the
/// rocket sends telemetry instead (cfg::telemetry_busy).
const HEARTBEATS: [(&str, &str); 2] = [("hb_self_test_ms", "self-test"), ("hb_idle_ms", "idle")];
/// Above this share of the telemetry interval on air, a note: an armed rocket
/// hears an Abort only between its frames, and each Abort try waits longer.
const TELEMETRY_BUSY_NOTE: f64 = 0.40;
/// SX1262 transmitting at +22 dBm: 118 mA at 3.3 V (SX1261/2 datasheet Rev 2.2,
/// Table 3-5, HP PA, DC-DC). Lower powers draw less: this is the upper bound.
const TX_MA_3V3: f64 = 118.0;
/// The 2S pack (7.4 V nominal, DEVICE_CHECKS.md) through the 3.3 V regulator,
/// taken as 85 % efficient: an estimate, labelled as one.
const PACK_V: f64 = 7.4;
const REGULATOR_EFFICIENCY: f64 = 0.85;
const ARMED: &str = "The board is armed or flying: its settings cannot be changed until it is back in IDLE.";

#[derive(Serialize, Deserialize)]
struct ConfigFile {
    config_version: u8,
    values: BTreeMap<String, i64>,
}

pub fn export_json(v: &Values) -> String {
    serde_json::to_string_pretty(&ConfigFile { config_version: cfg::CONFIG_VERSION, values: v.to_map() }).expect("serialise config")
}

pub fn import_json(text: &str) -> Result<Values, String> {
    let doc: ConfigFile = serde_json::from_str(text).map_err(|e| e.to_string())?;
    let mut values = doc.values;
    if doc.config_version < 4 {
        values.remove("role"); // a setting until version 4
    }
    match doc.config_version {
        3 | cfg::CONFIG_VERSION => {}
        // Exported before the detection settings: those get their defaults.
        2 => {
            for f in cfg::fields().iter().filter(|f| f.group == "Detection") {
                values.entry(f.key.to_string()).or_insert(f.default);
            }
        }
        v => return Err(format!("file is config version {v}, this app reads 2 to {}", cfg::CONFIG_VERSION)),
    }
    Values::from_map(&values)
}

#[derive(Serialize, Clone, Debug, PartialEq)]
pub struct Opt {
    pub value: i64,
    pub label: String,
}

#[derive(Serialize, Clone, Debug, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum Kind {
    /// A drop-down of `options`.
    Select,
    /// A text box holding a number in `unit` (MHz for the frequency).
    Number,
    /// A checkbox per option; `value` is the bitmask.
    Mask,
}

#[derive(Serialize, Clone, Debug, PartialEq)]
pub struct FieldView {
    pub key: String,
    pub label: String,
    pub kind: Kind,
    pub value: i64,
    /// What the text box shows: the text as typed, or the value formatted.
    pub text: String,
    pub unit: String,
    pub options: Vec<Opt>,
    /// Hover text: what the setting does and where the allowed values come from.
    pub help: String,
    /// What the board is running, worded; None when not connected.
    pub board: Option<String>,
    pub differs: bool,
    /// Why this field blocks Apply, if it does.
    pub error: Option<String>,
}

#[derive(Serialize, Clone, Debug, PartialEq)]
pub struct Group {
    pub title: String,
    pub fields: Vec<FieldView>,
}

#[derive(Serialize, Clone, Debug, PartialEq, Default)]
pub struct ConfigView {
    pub groups: Vec<Group>,
    pub banner: String,
    pub banner_tone: Option<Tone>,
    /// Radio figures for the edited values, one line each.
    pub link: Vec<(String, String)>,
    /// The link's three verdicts, first: (what, worded, tone).
    pub verdicts: Vec<(String, String, Tone)>,
    /// "Radio link", or "The rocket's radio link" on a ground station.
    pub link_title: String,
    pub issues: Vec<String>,
    pub notes: Vec<String>,
    pub can_read: bool,
    /// Apply and Save: connected, IDLE or SELF_TEST, no issues.
    pub can_write: bool,
    pub can_revert: bool,
}

#[derive(Default)]
pub struct ConfigState {
    pub editor: Values,
    /// Text typed into a field, kept so the box shows exactly what was typed
    /// (and so a half-typed number is not overwritten while typing).
    pub texts: HashMap<usize, String>,
    /// Fields whose text is not a number: these block Apply.
    pub unparsed: HashMap<usize, String>,
    pub board_active: Option<Values>,
    pub board_saved: Option<Values>,
    /// Set after a save is confirmed by the flash read-back.
    pub saved_note: bool,
}

/// The value in the unit the text box uses.
fn shown_number(f: &Field, v: i64) -> String {
    if f.key == FREQ_KEY {
        format!("{:.3}", v as f64 / 1e6)
    } else {
        v.to_string()
    }
}

fn parse_number(f: &Field, text: &str) -> Result<i64, String> {
    let t = text.trim();
    if f.key == FREQ_KEY {
        match t.parse::<f64>() {
            Ok(mhz) if mhz.is_finite() => Ok((mhz * 1e6).round() as i64),
            _ => Err(format!("{}: \"{t}\" is not a number of MHz", f.label)),
        }
    } else {
        t.parse::<i64>().map_err(|_| format!("{}: \"{t}\" is not a whole number", f.label))
    }
}

/// "10 Hz", "3.33 Hz", "0.5 Hz": an interval in ms as a rate.
fn rate_hz(period_ms: f64) -> String {
    let s = format!("{:.2}", 1000.0 / period_ms);
    format!("{} Hz", s.trim_end_matches('0').trim_end_matches('.'))
}

/// The heartbeat's radio figures, or None while a modulation setting is not allowed.
fn heartbeat_figures(v: &Values) -> Option<lora::LinkFigures> {
    let ok = cfg::problems(v).iter().all(|(f, _)| !MODULATION.contains(&f.key));
    ok.then(|| lora::figures(v["radio_sf"], v["radio_bw_hz"], v["radio_cr"], v["radio_preamble"], HEARTBEAT_PAYLOAD))
}

impl ConfigState {
    pub fn on_disconnected(&mut self) {
        self.board_active = None;
        self.board_saved = None;
        self.saved_note = false;
    }

    /// Replace every value (read, import, defaults): typed text is dropped.
    pub fn set_editor(&mut self, v: Values) {
        self.editor = v;
        self.texts.clear();
        self.unparsed.clear();
    }

    pub fn edit(&mut self, key: &str, text: &str) {
        let Some(i) = cfg::fields().iter().position(|f| f.key == key) else { return };
        let f = &cfg::fields()[i];
        if f.key == MASK_KEY {
            return; // toggled bit by bit
        }
        self.texts.insert(i, text.to_string());
        match parse_number(f, text) {
            Ok(v) => {
                self.editor.0[i] = v;
                self.unparsed.remove(&i);
            }
            Err(e) => {
                self.unparsed.insert(i, e);
            }
        }
    }

    pub fn toggle(&mut self, key: &str, bit: i64) {
        if key == MASK_KEY && cfg::GNSS_NAMES.iter().any(|(b, _)| *b == bit) {
            self.editor[MASK_KEY] ^= bit;
        }
    }

    /// Problems that block Apply/Save, and notes that do not.
    pub fn checks(&self) -> (Vec<String>, Vec<String>) {
        let v = &self.editor;
        let mut unparsed: Vec<_> = self.unparsed.iter().collect();
        unparsed.sort();
        let mut issues: Vec<String> = unparsed.into_iter().map(|(_, e)| e.clone()).collect();
        let problems = cfg::problems(v);
        issues.extend(problems.iter().filter(|(f, _)| !self.unparsed.contains_key(&cfg::index(f.key))).map(|(_, m)| m.clone()));
        if let Some(toa) = heartbeat_figures(v).map(|fig| fig.time_on_air_ms) {
            for (key, _) in HEARTBEATS {
                if toa >= v[key] as f64 {
                    issues.push(format!(
                        "{}: a heartbeat takes {toa:.0} ms on air, longer than the {} ms interval",
                        cfg::by_key(key).label,
                        v[key]
                    ));
                }
            }
        }
        let mut notes = Vec::new();
        if let Some(busy) = cfg::telemetry_busy(v).filter(|b| (TELEMETRY_BUSY_NOTE..=cfg::TELEMETRY_MAX_BUSY).contains(b)) {
            notes.push(format!(
                "Armed, the radio is sending {:.0} % of the time: it hears an Abort only in the gaps, so Abort may take more tries.",
                busy * 100.0
            ));
        }
        if v["radio_bw_hz"] < 62_500 {
            notes.push("Bandwidth below 62.5 kHz: the radio's crystal drift becomes significant.".into());
        }
        (issues, notes)
    }

    fn writable(sh: &Shared) -> Result<(), String> {
        if !sh.client.is_ready() {
            Err("Not connected to a board.".into())
        } else if !sh.configurable() {
            Err(ARMED.into())
        } else {
            Ok(())
        }
    }

    pub fn can_write(&self, sh: &Shared) -> bool {
        Self::writable(sh).is_ok() && self.checks().0.is_empty()
    }

    // ---- board I/O
    pub fn read_board(&mut self, sh: &mut Shared, then_editor: bool) {
        sh.client.request(msg::CONFIG_GET, &[slot::ACTIVE], Purpose::ConfigRead { then_editor });
    }

    pub fn apply(&mut self, sh: &mut Shared, save: bool) {
        let title = if save { "Save" } else { "Apply" };
        if let Err(e) = Self::writable(sh) {
            return sh.warn(title, e);
        }
        let (issues, _) = self.checks();
        if !issues.is_empty() {
            return sh.warn(title, format!("Not sent; fix these first:\n{}", issues.join("\n")));
        }
        let vals = self.editor;
        match cfg::pack(&vals) {
            Ok(blob) => sh.client.request(msg::CONFIG_SET, &blob, Purpose::ConfigSet { vals, save }),
            Err(e) => sh.warn(title, e),
        }
    }

    pub fn revert(&mut self, sh: &mut Shared) {
        if let Err(e) = Self::writable(sh) {
            return sh.warn("Revert", e);
        }
        sh.client.request(msg::CONFIG_REVERT, &[], Purpose::ConfigRevert);
    }

    pub fn on_reply(&mut self, sh: &mut Shared, purpose: Purpose, res: Result<Frame, String>) {
        match purpose {
            Purpose::ConfigRead { then_editor } => match config_from(res) {
                Err(e) => sh.warn("Read config", format!("Could not read the board's config: {e}")),
                Ok(v) => {
                    self.board_active = Some(v);
                    sh.active_config = Some(v);
                    if then_editor {
                        self.set_editor(v);
                    }
                }
            },
            Purpose::ConfigSet { vals, save } => match ack_of(res) {
                Err(e) => sh.warn("Apply", format!("The board refused the settings: {e}")),
                Ok(()) => sh.client.request(msg::CONFIG_GET, &[slot::ACTIVE], Purpose::ConfigReadback { vals, save }),
            },
            Purpose::ConfigReadback { vals, save } => match config_from(res) {
                Err(e) => sh.warn("Apply", format!("Applied, but the read-back failed: {e}")),
                Ok(back) => {
                    self.board_active = Some(back);
                    sh.active_config = Some(back);
                    if back != vals {
                        let bad: Vec<_> = cfg::diff(&vals, &back).iter().map(|f| f.label).collect();
                        sh.warn("Apply", format!("The board is running something other than what was sent: {}", bad.join(", ")));
                    } else if save {
                        sh.client.request_with_timeout(msg::CONFIG_SAVE, &[], Purpose::ConfigSave { vals }, SAVE_TIMEOUT);
                    }
                }
            },
            Purpose::ConfigSave { vals } => match ack_of(res) {
                Err(e) => sh.warn("Save", format!("The board did not save: {e}")),
                Ok(()) => sh.client.request(msg::CONFIG_GET, &[slot::SAVED], Purpose::ConfigSavedReadback { vals }),
            },
            Purpose::ConfigSavedReadback { vals } => match config_from(res) {
                Ok(saved) if saved == vals => {
                    self.board_saved = Some(saved);
                    self.saved_note = true;
                }
                Ok(_) => sh.warn("Save", "Flash read-back does not match what was sent (different values)."),
                Err(e) => sh.warn("Save", format!("Flash read-back does not match what was sent ({e}).")),
            },
            Purpose::ConfigRevert => match ack_of(res) {
                Err(e) => sh.warn("Revert", format!("The board did not revert: {e}")),
                Ok(()) => self.read_board(sh, true),
            },
            _ => unreachable!("not a config purpose"),
        }
    }

    // ---- files
    pub fn export(&self, sh: &mut Shared, path: &Path) {
        if let Err(e) = std::fs::write(path, export_json(&self.editor)) {
            sh.warn("Export config", format!("Could not write {}: {e}", path.display()));
        }
    }

    pub fn import(&mut self, sh: &mut Shared, path: &Path) {
        match std::fs::read_to_string(path).map_err(|e| e.to_string()).and_then(|t| import_json(&t)) {
            Ok(v) => self.set_editor(v),
            Err(e) => sh.warn("Import config", format!("Could not import {}: {e}", path.display())),
        }
    }

    // ---- the view
    fn banner(&self, sh: &Shared) -> (String, Option<Tone>) {
        let Some(flags) = sh.flags() else {
            return ("Not connected. You can still edit, import and export.".into(), None);
        };
        if !sh.configurable() {
            (ARMED.into(), Some(Tone::Bad))
        } else if self.saved_note && flags & p::FLAG_CONFIG_UNSAVED == 0 {
            ("Saved. The board will boot with these settings.".into(), Some(Tone::Good))
        } else if flags & p::FLAG_CONFIG_DEFAULTS != 0 {
            (
                "The board found no valid config in flash and is running its built-in defaults. Save to make them stick.".into(),
                Some(Tone::Warn),
            )
        } else if flags & p::FLAG_CONFIG_UNSAVED != 0 {
            (
                "The board is running settings that are not saved. A reboot or power cycle goes back to the saved ones.".into(),
                Some(Tone::Warn),
            )
        } else {
            ("The board is running its saved settings.".into(), None)
        }
    }

    fn link_lines(&self) -> Vec<(String, String)> {
        let v = &self.editor;
        let Some(fig) = heartbeat_figures(v) else {
            return vec![("".into(), "The modulation settings are not valid.".into())];
        };
        let mut lines = vec![
            ("Symbol time".into(), format!("{:.2} ms", fig.symbol_ms)),
            ("Low-data-rate optimisation".into(), if fig.ldro { "on (required)".into() } else { "off".into() }),
            (format!("Heartbeat on air ({HEARTBEAT_PAYLOAD} B)"), format!("{:.1} ms", fig.time_on_air_ms)),
            ("Raw bit rate".into(), format!("{:.0} bit/s", fig.bitrate_bps)),
            ("Sensitivity (estimate)".into(), format!("{:.1} dBm", fig.sensitivity_dbm)),
        ];
        for (key, name) in HEARTBEATS {
            let duty = 100.0 * fig.time_on_air_ms / v[key].max(1) as f64;
            lines.push((format!("TX duty, {name}"), format!("{duty:.1} %")));
        }
        if let Some(busy) = cfg::telemetry_busy(v) {
            let period = v["hb_flight_ms"] as f64;
            let toa = busy * period;
            lines.push((format!("Telemetry on air ({} B)", cfg::TELEMETRY_FRAME_BYTES), format!("{toa:.1} ms")));
            lines.push(("Telemetry rate".into(), rate_hz(period)));
            lines.push(("Radio busy, armed".into(), format!("{:.0} %", busy * 100.0)));
            lines.push(("Listening for Abort".into(), format!("{:.0} ms of every {period:.0} ms", (period - toa).max(0.0))));
            let ma = TX_MA_3V3 * 3.3 / REGULATOR_EFFICIENCY / PACK_V * busy;
            lines.push(("Battery, telemetry (estimate)".into(), format!("+{ma:.0} mA at +22 dBm")));
        }
        lines
    }

    /// Does telemetry fit, can Abort get through, how far: one line each.
    fn verdicts(&self) -> Vec<(String, String, Tone)> {
        let v = &self.editor;
        let Some(fig) = heartbeat_figures(v) else { return Vec::new() };
        let mut out = Vec::new();
        if let Some(busy) = cfg::telemetry_busy(v) {
            let period = v["hb_flight_ms"] as f64;
            let tone = if busy <= 0.5 {
                Tone::Good
            } else if busy <= 0.8 {
                Tone::Warn
            } else {
                Tone::Bad
            };
            out.push(("Telemetry".into(), format!("{}, radio busy {:.0} % armed", rate_hz(period), busy * 100.0), tone));
            let listen = (1.0 - busy).max(0.0);
            let tone = if listen >= 0.5 {
                Tone::Good
            } else if listen >= 0.2 {
                Tone::Warn
            } else {
                Tone::Bad
            };
            out.push(("Abort".into(), format!("heard: listening {:.0} % of the time", listen * 100.0), tone));
        }
        let s = fig.sensitivity_dbm;
        let tone = if s <= -115.0 {
            Tone::Good
        } else if s <= -105.0 {
            Tone::Warn
        } else {
            Tone::Bad
        };
        out.push(("Range".into(), format!("sensitivity {s:.1} dBm (estimate)"), tone));
        out
    }

    fn field_view(&self, i: usize, f: &Field, problems: &[(&'static Field, String)]) -> FieldView {
        let v = self.editor.0[i];
        let (kind, options, unit) = if f.key == MASK_KEY {
            (Kind::Mask, cfg::GNSS_NAMES.iter().map(|(b, n)| Opt { value: *b, label: n.to_string() }).collect(), String::new())
        } else if let Some(choices) = f.choices {
            let mut o: Vec<Opt> = choices.iter().map(|&c| Opt { value: c, label: f.show(c) }).collect();
            if !choices.contains(&v) {
                o.insert(0, Opt { value: v, label: format!("{v} (not allowed)") });
            }
            (Kind::Select, o, String::new())
        } else if f.key == FREQ_KEY {
            (Kind::Number, Vec::new(), "MHz".into())
        } else {
            (Kind::Number, Vec::new(), f.unit.to_string())
        };
        // A brief explanation only. The datasheet section behind each limit
        // (`f.source`) is provenance for whoever changes the limits, in the code.
        let help = f.help.to_string();
        let error = self.unparsed.get(&i).cloned().or_else(|| problems.iter().find(|(pf, _)| pf.key == f.key).map(|(_, m)| m.clone()));
        FieldView {
            key: f.key.into(),
            label: f.label.into(),
            kind,
            value: v,
            text: self.texts.get(&i).cloned().unwrap_or_else(|| shown_number(f, v)),
            unit,
            options,
            help,
            board: self.board_active.map(|b| board_text(f, b.0[i])),
            differs: self.board_active.is_some_and(|b| b.0[i] != v),
            error,
        }
    }

    /// `ground`: a ground station is connected (Mode::Ground).
    pub fn view(&self, sh: &Shared, ground: bool) -> ConfigView {
        let problems = cfg::problems(&self.editor);
        let groups = cfg::GROUPS
            .iter()
            .map(|g| Group {
                title: if ground && *g == "IMU" { "Rocket's IMU ranges".into() } else { g.to_string() },
                fields: cfg::fields()
                    .iter()
                    .enumerate()
                    .filter(|(_, f)| f.group == *g && (!ground || on_the_ground(f.key)))
                    .map(|(i, f)| {
                        let mut v = self.field_view(i, f, &problems);
                        if let Some(h) = ground_help(f.key).filter(|_| ground) {
                            v.help = format!("{} {h}", v.help);
                        }
                        v
                    })
                    .collect(),
            })
            .filter(|g| !g.fields.is_empty())
            .collect();
        let (issues, mut notes) = self.checks();
        if ground {
            notes.insert(
                0,
                "A ground station uses only the radio settings (they must match the rocket's) and the rocket's IMU ranges, \
                 which scale its telemetry. The rest are the flight computer's and are not shown here."
                    .into(),
            );
        }
        let (banner, banner_tone) = self.banner(sh);
        let writable = Self::writable(sh).is_ok();
        ConfigView {
            groups,
            banner,
            banner_tone,
            link: self.link_lines(),
            verdicts: self.verdicts(),
            link_title: if ground { "The rocket's radio link".into() } else { "Radio link".into() },
            can_write: writable && issues.is_empty(),
            issues,
            notes,
            can_read: sh.client.is_ready(),
            can_revert: writable,
        }
    }
}

/// The fields that mean something on a ground station.
fn on_the_ground(key: &str) -> bool {
    match key {
        "radio_freq_hz" | "radio_sf" | "radio_bw_hz" | "radio_cr" | "radio_tx_dbm" | "radio_preamble" | "radio_sync_word" => true,
        // The rocket's raw IMU counts in telemetry are scaled with these (live.rs, ground.rs).
        "imu_accel_fs_g" | "imu_gyro_fs_dps" => true,
        _ => false,
    }
}

fn ground_help(key: &str) -> Option<&'static str> {
    match key {
        "radio_tx_dbm" => Some(
            "On a ground station this is not used: Arm and Abort always go out at the SX1262's lowest power, -9 dBm \
             (ground_core.h kArmPowerDbm).",
        ),
        "imu_accel_fs_g" | "imu_gyro_fs_dps" => Some("Set it to the rocket's: its telemetry is scaled with this station's value."),
        _ => None,
    }
}

fn board_text(f: &Field, v: i64) -> String {
    match f.key {
        MASK_KEY => cfg::gnss_mask_text(v),
        FREQ_KEY => format!("{:.3} MHz", v as f64 / 1e6),
        _ => f.show(v),
    }
}

pub(crate) fn ack_of(res: Result<Frame, String>) -> Result<(), String> {
    p::Ack::unpack(&payload_of(res, msg::ACK)?)?.check()
}

/// A CONFIG reply is u8 slot, then the blob.
pub(crate) fn config_from(res: Result<Frame, String>) -> Result<Values, String> {
    match payload_of(res, msg::CONFIG)?.get(1..) {
        Some(blob) => cfg::unpack(blob),
        None => Err(format!("unexpected reply 0x{:02X}", msg::CONFIG)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn json_round_trip_and_rejections() {
        let v = cfg::defaults().with("radio_sf", 10);
        assert_eq!(import_json(&export_json(&v)).unwrap(), v);
        let wrong = export_json(&v).replace("\"config_version\": 4", "\"config_version\": 9");
        assert!(import_json(&wrong).unwrap_err().contains("version"));
        // A version 3 export still imports, and a version 2 one (no detection settings) with
        // the detection settings at their defaults.
        let mut old: serde_json::Value = serde_json::from_str(&export_json(&v)).unwrap();
        old["values"]["role"] = 0.into(); // versions 2 and 3 had it
        old["config_version"] = 3.into();
        assert_eq!(import_json(&old.to_string()).unwrap(), v);
        old["config_version"] = 2.into();
        old["values"].as_object_mut().unwrap().retain(|k, _| !k.starts_with("det_"));
        assert_eq!(import_json(&old.to_string()).unwrap(), v);
        // ... but a version 3 file still needs every setting.
        old["config_version"] = 3.into();
        assert!(import_json(&old.to_string()).unwrap_err().contains("missing"));
        let unknown = export_json(&v).replace("\"radio_sf\"", "\"radio_spreading\"");
        assert!(import_json(&unknown).is_err());
    }

    #[test]
    fn heartbeat_longer_than_interval_blocks_writing() {
        let mut t = ConfigState::default();
        assert!(t.checks().0.is_empty());
        t.set_editor(cfg::defaults().with("radio_sf", 12).with("radio_bw_hz", 125_000).with("hb_flight_ms", 5000));
        // An SF12/125 kHz heartbeat is ~1.2 s on air: longer than the 1 s
        // self-test interval, shorter than the 10 s idle one. Telemetry (51 B,
        // ~2.5 s) fits in 5 s: 49 %, a note but not a block.
        let (issues, notes) = t.checks();
        assert_eq!(issues.len(), 1, "{issues:?}");
        assert!(issues[0].starts_with("Heartbeat in self-test") && issues[0].contains("longer than"));
        assert!(notes.iter().any(|n| n.contains("49 %")), "{notes:?}");
    }

    #[test]
    fn telemetry_rate_is_checked_against_its_own_frame() {
        let mut t = ConfigState::default();
        // Defaults: SF9/500 kHz, 200 ms: a 51 B frame is 82.2 ms (test_fc_config.c
        // by hand: 82.176 ms), 41 % busy. Allowed; the note says Abort may need tries.
        let (issues, notes) = t.checks();
        assert!(issues.is_empty(), "{issues:?}");
        assert!(notes.len() == 1 && notes[0].contains("41 %"), "{notes:?}");
        let lines = t.link_lines();
        let line = |k: &str| lines.iter().find(|(n, _)| n == k).map(|(_, v)| v.clone()).unwrap();
        assert_eq!(line("Telemetry on air (51 B)"), "82.2 ms");
        assert_eq!(line("Telemetry rate"), "5 Hz");
        assert_eq!(line("Radio busy, armed"), "41 %");
        assert_eq!(line("Listening for Abort"), "118 ms of every 200 ms");
        assert!(line("Battery, telemetry (estimate)").starts_with("+25 mA"));
        // The old SF7/500 kHz at 10 Hz: 25.7 ms, 26 % busy, no notes.
        t.set_editor(cfg::defaults().with("radio_sf", 7).with("hb_flight_ms", 100));
        assert!(t.checks().0.is_empty() && t.checks().1.is_empty());
        let lines = t.link_lines();
        let line = |k: &str| lines.iter().find(|(n, _)| n == k).map(|(_, v)| v.clone()).unwrap();
        assert_eq!(line("Telemetry on air (51 B)"), "25.7 ms");
        assert_eq!(line("Listening for Abort"), "74 ms of every 100 ms");
        assert!(line("Battery, telemetry (estimate)").starts_with("+16 mA"));
        // SF9/125 kHz at 10 Hz: 329 ms a frame in 100 ms. Blocked, and named
        // as the interval, as the firmware does (BAD_VALUE detail 10).
        t.set_editor(cfg::defaults().with("radio_sf", 9).with("radio_bw_hz", 125_000).with("hb_flight_ms", 100));
        let (issues, _) = t.checks();
        assert!(issues.iter().any(|i| i.starts_with("Telemetry interval") && i.contains("329 ms")), "{issues:?}");
        // 80 % passes, past it does not (fc_config.c, test_fc_config.c).
        t.set_editor(cfg::defaults().with("radio_sf", 9).with("radio_bw_hz", 125_000).with("hb_flight_ms", 411));
        assert!(t.checks().0.is_empty(), "{:?}", t.checks().0);
        t.set_editor(cfg::defaults().with("radio_sf", 9).with("radio_bw_hz", 125_000).with("hb_flight_ms", 410));
        assert!(!t.checks().0.is_empty());
        // 20 Hz at SF7/500: 51 % busy, allowed with a note.
        t.set_editor(cfg::defaults().with("radio_sf", 7).with("hb_flight_ms", 50));
        let (issues, notes) = t.checks();
        assert!(issues.is_empty() && notes.iter().any(|n| n.contains("51 %")), "{issues:?} {notes:?}");
    }

    #[test]
    fn typed_text_parses_here() {
        let mut t = ConfigState::default();
        t.edit("radio_freq_hz", "903.125");
        assert_eq!(t.editor["radio_freq_hz"], 903_125_000);
        t.edit("hb_idle_ms", "12x");
        let (issues, _) = t.checks();
        assert!(issues.iter().any(|i| i.contains("not a whole number")), "{issues:?}");
        let fv = t.field_view(cfg::index("hb_idle_ms"), cfg::by_key("hb_idle_ms"), &[]);
        assert_eq!(fv.text, "12x", "the box keeps what was typed");
        assert!(fv.error.is_some());
        t.edit("hb_idle_ms", "12000");
        assert!(t.checks().0.is_empty());
        t.toggle("gnss_constellations", cfg::GNSS_GALILEO);
        assert_eq!(
            t.editor["gnss_constellations"] & cfg::GNSS_GALILEO,
            cfg::defaults()["gnss_constellations"] & cfg::GNSS_GALILEO ^ cfg::GNSS_GALILEO
        );
    }
}
