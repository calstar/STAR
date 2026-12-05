//! Status: the board's value table (firmware `src/app/gui_map.c`), shown as
//! sent. A row added to that table appears here with no change to the app.

use std::collections::VecDeque;

use serde::Serialize;

use super::format::{label_tone, Tone};
use super::Shared;
use crate::protocol as p;

pub const TEXT_LINES: usize = 200;
/// Rows named `self_test_*` go in the self-test list, the rest under Board.
const SELF_TEST_PREFIX: &str = "self_test_";

#[derive(Serialize, Clone, Debug, PartialEq)]
pub struct Row {
    pub name: String,
    pub value: String,
    /// Shown as a coloured chip instead of plain text.
    pub chip: Option<Tone>,
    /// Hover text.
    pub hint: Option<String>,
}

/// The self-test button: green only when every chip passed.
#[derive(Serialize, Clone, Debug, PartialEq, Default)]
pub struct SelfTestSummary {
    pub ok: bool,
    /// Button text: "Self-test: Barometer, IMU not answering".
    pub label: String,
    /// Hover text: one line per chip that did not pass.
    pub detail: String,
    /// Names (as in `self_test`) of the chips that did not pass.
    pub failed: Vec<String>,
}

/// One line of the health summary: a subsystem and how it is.
#[derive(Serialize, Clone, Debug, PartialEq)]
pub struct Health {
    pub name: String,
    pub value: String,
    pub tone: Option<Tone>,
}

#[derive(Serialize, Clone, Debug, PartialEq, Default)]
pub struct StatusView {
    /// One line per subsystem, worded from the value rows: what to read first.
    pub health: Vec<Health>,
    /// Every row as the board sent it, named for people, flags in words and
    /// ADC counts with volts (a disclosure, closed by default).
    pub raw: Vec<Row>,
    /// Firmware, board ID, uptime and the USB link's frame counts.
    pub board: Vec<Row>,
    pub self_test: Vec<Row>,
    pub self_test_summary: SelfTestSummary,
    /// TEXT lines from the board (its debug log), newest last.
    pub messages: Vec<String>,
    /// Ground mode: what was left out of the table, and why.
    pub note: Option<String>,
}

/// Rows a ground station never updates: the flight computer's tasks that a
/// receiver does not start (ground_task.h), and on a Heltec its constant ones.
fn idle_on_the_ground(name: &str, station: bool) -> bool {
    const ALWAYS: [&str; 2] = ["state", "stream_rate_hz"];
    const FC_TASKS: [&str; 7] = ["battery", "idle_", "adc_", "gnss_", "emmc", "nand", "sensor_errors"];
    ALWAYS.contains(&name) || (!station && FC_TASKS.iter().any(|p| name.starts_with(p)))
}

fn row(name: &str, value: String) -> Row {
    Row { name: name.into(), value, chip: None, hint: None }
}

/// "emmc_blocks_used" -> "eMMC blocks used": the row names, for people.
fn title(name: &str) -> String {
    let words: Vec<String> = name
        .split('_')
        .filter(|w| *w != "hz")
        .map(|w| match w {
            "emmc" => "eMMC".into(),
            "nand" => "NAND".into(),
            "gnss" => "GNSS".into(),
            "adc" => "ADC".into(),
            "imu" => "IMU".into(),
            "rssi" => "RSSI".into(),
            "snr" => "SNR".into(),
            "crc" => "CRC".into(),
            "vbat" => "VBAT".into(),
            "curr" => "current".into(),
            "ext" => "ext.".into(),
            "cont" => "continuity".into(),
            "alt" => "alt.".into(),
            w => w.to_string(),
        })
        .collect();
    let joined = words.join(" ");
    let mut c = joined.chars();
    match c.next() {
        Some(f) if f.is_ascii_lowercase() => f.to_uppercase().chain(c).collect(),
        Some(f) => std::iter::once(f).chain(c).collect(),
        None => String::new(),
    }
}

/// The flags row in words (PROTOCOL.md: FLAG_*).
fn flags_text(f: u8) -> String {
    let mut w = Vec::new();
    if f & p::FLAG_ON_USB_POWER != 0 {
        w.push("on USB power");
    }
    if f & p::FLAG_CONFIG_UNSAVED != 0 {
        w.push("settings not saved");
    }
    if f & p::FLAG_STREAMING != 0 {
        w.push("streaming");
    }
    if f & p::FLAG_CONFIG_DEFAULTS != 0 {
        w.push("running built-in defaults");
    }
    if w.is_empty() {
        "none".into()
    } else {
        w.join(", ")
    }
}

/// A raw row as people read it: flags in words, ADC counts with volts.
fn raw_row(v: &p::Value) -> Row {
    let name = title(&v.name);
    if v.name == "flags" {
        return Row { hint: Some(format!("raw {}", v.raw)), ..row(&name, flags_text(v.raw as u8)) };
    }
    if v.name.starts_with("adc_") {
        return row(&name, format!("{} counts, {:.3} V", v.raw, super::ground::adc_pin_volts(v.raw)));
    }
    value_row(v, &v.name)
}

/// The health summary, from whichever rows this board has.
fn health(sh: &Shared) -> Vec<Health> {
    let v = |n: &str| sh.value(n);
    let label = |n: &str| v(n).and_then(|x| x.label()).map(str::to_string);
    let num = |n: &str| v(n).map(|x| x.number() as f64);
    let line = |name: &str, value: String, tone: Option<Tone>| Health { name: name.into(), value, tone };
    let mut out = Vec::new();
    if let Some(mv) = num("battery") {
        let state = label("battery_state");
        let volts = if mv > 0.0 { format!("{:.2} V", mv / 1000.0) } else { "not measured".into() };
        let value = state.as_ref().map_or(volts.clone(), |s| format!("{volts} · {s}"));
        out.push(line("Battery", value, state.as_deref().map(label_tone)));
    }
    if let Some(fix) = label("gnss_fix") {
        let sats = num("gnss_satellites").unwrap_or(0.0);
        let words = match fix.as_str() {
            "NO_FIX" => "no fix".to_string(),
            f => format!("{} fix", f.replace('_', " ")),
        };
        out.push(line("GNSS", format!("{words}, {sats:.0} sats"), Some(if fix == "3D" { Tone::Good } else { Tone::Warn })));
    }
    for (key, name) in [("emmc", "eMMC"), ("nand", "NAND")] {
        let Some(state) = label(key) else { continue };
        let used = num(&format!("{key}_blocks_used")).unwrap_or(0.0);
        let total = num(&format!("{key}_blocks_total")).unwrap_or(0.0);
        let dropped = num(&format!("{key}_dropped")).unwrap_or(0.0);
        let mut value = format!("{name} {}", state.to_lowercase());
        if total > 0.0 {
            value.push_str(&format!(" · {:.2} % used", 100.0 * used / total));
        }
        value.push_str(&format!(" · {dropped:.0} dropped"));
        let tone = if dropped > 0.0 { Some(Tone::Bad) } else { Some(label_tone(&state)) };
        out.push(line(if key == "emmc" { "Storage" } else { "Backup storage" }, value, tone));
    }
    if let Some(last) = label("idle_last_send") {
        let n = num("idle_heartbeats").unwrap_or(0.0);
        out.push(line("Radio", format!("{n:.0} idle heartbeats · last send {last}"), Some(label_tone(&last))));
    } else if let Some(setup) = label("radio_setup") {
        let heard = num("frames_heard").unwrap_or(0.0);
        let crc = num("crc_errors").unwrap_or(0.0);
        out.push(line("Radio", format!("set up {setup} · {heard:.0} frames heard · {crc:.0} CRC errors"), Some(label_tone(&setup))));
    }
    if let Some(e) = num("sensor_errors") {
        out.push(line("Sensors", format!("{e:.0} errors"), Some(if e == 0.0 { Tone::Good } else { Tone::Bad })));
    }
    out
}

fn value_row(v: &p::Value, name: &str) -> Row {
    Row { chip: v.label().map(label_tone), ..row(&title(name), v.text()) }
}

/// "high_g" -> "High-g": the firmware's device names (self_test_devices.h).
fn device_name(key: &str) -> String {
    let squash = |s: &str| s.chars().filter(char::is_ascii_alphanumeric).collect::<String>().to_lowercase();
    p::self_test::DEVICES.iter().find(|d| squash(d) == squash(key)).map_or_else(|| title(key), |d| d.to_string())
}

/// What the self-test button says about the `self_test_*` rows.
pub fn summary(tests: &[&p::Value]) -> SelfTestSummary {
    use p::self_test as st;
    if tests.is_empty() {
        return SelfTestSummary { label: "Self-test".into(), detail: "No results from the board yet".into(), ..Default::default() };
    }
    let name = |v: &p::Value| device_name(&v.name[SELF_TEST_PREFIX.len()..]);
    let bad: Vec<&p::Value> = tests.iter().copied().filter(|v| v.raw != st::PASS as u32).collect();
    let failed: Vec<String> = bad.iter().map(|v| name(v)).collect();
    let detail = bad.iter().map(|v| format!("{}: {}", name(v), st::name(v.raw as u8))).collect::<Vec<_>>().join("\n");
    if bad.is_empty() {
        return SelfTestSummary {
            ok: true,
            label: "Self-test: all pass".into(),
            detail: "Every chip answered. Click to check again.".into(),
            failed,
        };
    }
    if bad.iter().all(|v| v.raw == st::PENDING as u32) {
        return SelfTestSummary { ok: false, label: "Self-test: checking".into(), detail, failed };
    }
    // "not answering": a chip that failed or timed out; "not checked": the
    // firmware has no probe for it, or it is not fitted.
    let silent = |v: &&p::Value| v.raw == st::FAIL as u32 || v.raw == st::TIMEOUT as u32;
    let why = if bad.iter().all(silent) {
        "not answering"
    } else if !bad.iter().any(silent) {
        "not checked"
    } else {
        "not passing"
    };
    let who = if failed.len() <= 3 { failed.join(", ") } else { format!("{} chips", failed.len()) };
    SelfTestSummary { ok: false, label: format!("Self-test: {who} {why}"), detail, failed }
}

/// `ground`: the board is a ground station (Mode::Ground); `station`: a Heltec.
pub fn view(sh: &Shared, messages: &VecDeque<String>, ground: bool, station: bool) -> StatusView {
    let dash = || "—".to_string();
    let info = sh.client.info.as_ref();
    let (good, bad) = sh.client.frame_counts();
    let mut board = vec![
        row("Firmware", info.map_or_else(dash, |i| format!("{}  (protocol v{})", i.fw_git, i.protocol_version))),
        row(if station { "Board ID (MAC)" } else { "Board ID" }, info.map_or_else(dash, |i| super::stations::board_id(Some(i)))),
    ];
    if let Some(up) = sh.value("uptime") {
        board.push(value_row(up, "uptime"));
    }
    board.push(row("USB frames good / bad", if sh.client.is_open() { format!("{good} / {bad}") } else { dash() }));
    let mut self_test = Vec::new();
    let mut raw = Vec::new();
    // Signal of the last frame: nothing to say until one is heard.
    let heard_none = sh.value("frames_heard").is_some_and(|v| v.raw == 0);
    for v in sh.values.iter().flatten() {
        match v.name.strip_prefix(SELF_TEST_PREFIX) {
            // A receiver's chip results are its boot check's, never re-run.
            Some(_) if ground => {}
            Some(device) => self_test.push(Row { name: device_name(device), ..value_row(v, device) }),
            // The top bar already shows the state; the Board disclosure the uptime.
            None if v.name == "state" || v.name == "uptime" => {}
            None if ground && idle_on_the_ground(&v.name, station) => {}
            None if heard_none && (v.name == "last_rssi" || v.name == "last_snr") => raw.push(row(&title(&v.name), dash())),
            None => raw.push(raw_row(v)),
        }
    }
    StatusView {
        health: health(sh),
        raw,
        board,
        self_test,
        self_test_summary: summary(&sh.values.iter().flatten().filter(|v| v.name.starts_with(SELF_TEST_PREFIX)).collect::<Vec<_>>()),
        messages: messages.iter().cloned().collect(),
        note: ground.then(|| {
            if station {
                "A ground station: the rocket's own state and readings are on the Rocket tab.".to_string()
            } else {
                "This flight computer is a receiver (Role on the Config tab): it runs the radio only, so its sensors, GNSS, \
                 eMMC and self-test rows are left out. The rocket's are on the Rocket tab."
                    .to_string()
            }
        }),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use p::self_test as st;

    fn chips(results: &[(&str, u8)]) -> Vec<p::Value> {
        results
            .iter()
            .map(|&(name, r)| p::Value {
                index: 0,
                count: 1,
                ty: p::value_type::U8,
                raw: r as u32,
                name: format!("self_test_{name}"),
                unit: String::new(),
                labels: vec![],
            })
            .collect()
    }

    fn sum(results: &[(&str, u8)]) -> SelfTestSummary {
        let v = chips(results);
        summary(&v.iter().collect::<Vec<_>>())
    }

    #[test]
    fn green_only_when_every_chip_passes() {
        let s = sum(&[("imu", st::PASS), ("high_g", st::PASS), ("emmc", st::PASS)]);
        assert!(s.ok && s.failed.is_empty());
        assert!(!sum(&[]).ok);
        let s = sum(&[("imu", st::PASS), ("nand", st::NOT_IMPLEMENTED)]);
        assert!(!s.ok);
        assert_eq!(s.label, "Self-test: NAND not checked");
    }

    #[test]
    fn names_the_chips_that_did_not_answer() {
        let s = sum(&[("imu", st::TIMEOUT), ("high_g", st::PASS), ("barometer", st::FAIL)]);
        assert!(!s.ok);
        assert_eq!(s.failed, ["IMU", "Barometer"]);
        assert_eq!(s.label, "Self-test: IMU, Barometer not answering");
        assert_eq!(s.detail, "IMU: timeout\nBarometer: fail");
        let s = sum(&[("imu", st::FAIL), ("ethernet", st::NOT_CONFIGURED)]);
        assert_eq!(s.label, "Self-test: IMU, Ethernet not passing");
        let s = sum(&[("imu", st::PENDING), ("emmc", st::PENDING)]);
        assert_eq!(s.label, "Self-test: checking");
    }

    #[test]
    fn device_names_follow_the_firmware() {
        assert_eq!(device_name("high_g"), "High-g");
        assert_eq!(device_name("emmc"), "eMMC");
        assert_eq!(device_name("new_chip"), "New chip");
    }
}
