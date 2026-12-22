//! The whole app minus the webview, against the simulated board.
//!
//! The backend is where every rule lives and the window only renders its view,
//! so these drive it exactly as the window does (commands in, `view` and `live`
//! events out): the link thread, the controller, a flight download to disk and
//! a config save through to the board's flash. The browser tests (e2e/) check
//! the window draws the view and sends the right commands.

use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use star_fc::backend::format::Tone;
use star_fc::backend::live::PLOT_ACCEL;
use star_fc::backend::{Backend, Command, Controller, Mode, Options, Sink, View};
use star_fc::fake_board::{monotonic, FakeBoard};
use star_fc::fake_station::{SIM_MONOPOLE, SIM_YAGI};

#[derive(Default)]
struct Collect {
    live: Mutex<Vec<serde_json::Value>>,
    views: Mutex<u32>,
}

impl Sink for Collect {
    fn emit(&self, event: &str, payload: serde_json::Value) {
        match event {
            "live" => self.live.lock().unwrap().push(payload),
            "view" => *self.views.lock().unwrap() += 1,
            other => panic!("unexpected event {other}"),
        }
    }
}

struct Rig {
    b: Backend,
    sink: Arc<Collect>,
    dir: tempfile::TempDir,
}

impl Rig {
    /// Connected to `port` (a simulated ground station) instead of the board.
    fn on(port: &str) -> Self {
        let dir = tempfile::tempdir().unwrap();
        let sink = Arc::new(Collect::default());
        let b = Backend::start(
            Options { sim_flash: dir.path().join("flash.bin"), flights_root: dir.path().join("flights"), connect_sim: false },
            sink.clone(),
        );
        b.send(Command::SelectPort { port: port.into() });
        b.send(Command::Connect);
        let r = Self { b, sink, dir };
        assert!(r.wait(10.0, |v| v.link.ready && v.ground.show), "{:?}", r.b.view().link);
        r
    }

    fn new() -> Self {
        let dir = tempfile::tempdir().unwrap();
        let sink = Arc::new(Collect::default());
        let b = Backend::start(
            Options { sim_flash: dir.path().join("flash.bin"), flights_root: dir.path().join("flights"), connect_sim: true },
            sink.clone(),
        );
        let r = Self { b, sink, dir };
        assert!(r.wait(10.0, |v| v.link.ready && v.state.as_ref().is_some_and(|s| s.0 == "IDLE")), "{:?}", r.b.view().link);
        r
    }

    /// Wait until the view satisfies `until`, or `secs` pass.
    fn wait(&self, secs: f64, until: impl Fn(&View) -> bool) -> bool {
        let end = Instant::now() + Duration::from_secs_f64(secs);
        while Instant::now() < end {
            if until(&self.b.view()) {
                return true;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        until(&self.b.view())
    }

    fn send(&self, c: Command) {
        self.b.send(c);
    }

    fn field(&self, key: &str) -> star_fc::backend::config::FieldView {
        self.b.view().config.groups.into_iter().flat_map(|g| g.fields).find(|f| f.key == key).unwrap()
    }
}

impl Drop for Rig {
    fn drop(&mut self) {
        let notices = self.b.view().notices;
        self.b.stop();
        if !std::thread::panicking() {
            assert!(notices.is_empty(), "unexpected notices: {notices:?}");
        }
    }
}

#[test]
fn status_and_live() {
    let r = Rig::new();
    // The Status tab is the board's value table, shown as sent (gui_map.c).
    let st = r.b.view().status;
    assert_eq!(st.self_test.len(), 8);
    assert!(st.self_test.iter().all(|row| row.value != "—"));
    assert!(st.self_test_summary.ok, "{:?}", st.self_test_summary);
    // The button has the board check its chips again (SELF_TEST), no notice.
    r.send(Command::SelfTest);
    std::thread::sleep(Duration::from_millis(200));
    assert!(r.b.view().notices.is_empty(), "{:?}", r.b.view().notices);
    assert!(r.b.view().status.self_test_summary.ok);
    // First the health summary, a line per subsystem, worded from the rows.
    let health = |name: &str| st.health.iter().find(|h| h.name == name).unwrap_or_else(|| panic!("{name}: {:?}", st.health)).clone();
    assert!(health("Battery").value.ends_with(" V · OK") && health("Battery").tone == Some(Tone::Good), "{:?}", health("Battery"));
    assert_eq!(health("GNSS").value, "3D fix, 11 sats");
    assert!(health("Storage").value.starts_with("eMMC ") && health("Storage").value.ends_with(" · 0 dropped"), "{:?}", health("Storage"));
    assert!(health("Radio").value.contains("last send PASS"), "{:?}", health("Radio"));
    assert_eq!(health("Sensors").value, "0 errors");
    // Then every row as sent, named for people; the state is in the top bar.
    let rows: Vec<_> = st.raw.iter().collect();
    let find = |name: &str| {
        rows.iter().find(|r| r.name == name).unwrap_or_else(|| panic!("{name}: {:?}", rows.iter().map(|r| &r.name).collect::<Vec<_>>()))
    };
    assert!(!rows.iter().any(|r| r.name == "State"), "the top bar shows the state");
    assert_eq!(r.b.view().state.map(|s| s.0), Some("IDLE".into()));
    assert!(find("Flags").value.contains("on USB power"), "flags in words: {}", find("Flags").value);
    assert!(st.board.iter().any(|r| r.name == "USB frames good / bad"));
    // The simulated board reads 7890-7909 mV, shown in volts.
    let battery = find("Battery");
    let volts: f64 = battery.value.strip_suffix(" V").and_then(|v| v.parse().ok()).unwrap_or_else(|| panic!("{}", battery.value));
    assert!((7.85..=7.95).contains(&volts), "{}", battery.value);
    assert_eq!((find("Battery state").value.as_str(), find("Battery state").chip), ("OK", Some(Tone::Good)));
    assert_eq!(find("GNSS satellites").value, "11", "a row the app has no code for is still shown");
    // Samples are scaled with the ACTIVE config: a resting board reads ~1 g.
    let az = || -> Option<f64> {
        let live = r.sink.live.lock().unwrap();
        live.iter()
            .rev()
            .flat_map(|v| v["points"].as_array().cloned().unwrap_or_default())
            .find(|p| p["plot"] == PLOT_ACCEL)
            .and_then(|p| p["y"][2].as_f64())
    };
    let end = Instant::now() + Duration::from_secs(10);
    while az().is_none() && Instant::now() < end {
        std::thread::sleep(Duration::from_millis(20));
    }
    let az = az().expect("live accel samples");
    assert!((az - 1.0).abs() < 0.1, "resting board reads ~1 g, got {az}");
    // Stream off: the board stops (it says so in its stream_rate_hz row).
    r.send(Command::SetStream { rate: 0, mask: 0x0F });
    assert!(r.wait(5.0, |v| v.status.raw.iter().any(|r| r.name == "Stream rate" && r.value == "0 Hz")));
    assert!(*r.sink.views.lock().unwrap() > 0);
}

#[test]
fn idle_shows_its_heartbeats_newest_first() {
    let r = Rig::new();
    // The simulated board counts a heartbeat every 10 s from its start, as the firmware does.
    assert!(r.wait(15.0, |v| v.live.heartbeats.as_ref().is_some_and(|h| h.len() >= 2)), "{:?}", r.b.view().live.heartbeats);
    let rows = r.b.view().live.heartbeats.unwrap();
    assert!(rows[0].n > rows[1].n, "newest first");
    assert_eq!(rows[0].chips, "8 of 8 pass");
    assert!(r.b.view().live.show_graphs, "the simulated board streams in IDLE, so its graphs stay");
}

#[test]
fn ground_arms_the_rocket_retrying_until_it_shows_it() {
    let r = Rig::on(SIM_YAGI);
    assert!(r.wait(15.0, |v| v.ground.chips.len() == 8), "the rocket's Status report arrives");
    let g = r.b.view().ground;
    assert_eq!(g.rocket.as_ref().map(|x| x.0.as_str()), Some("IDLE"));
    assert_eq!((g.chips[0].value.as_str(), g.chips[0].expected.as_str()), ("0x6B (WHO_AM_I)", "0x6B"));
    assert_eq!(g.chips[3].when, "boot", "the W5500 is held in reset in Idle");
    assert_eq!(g.adc[0].value, "5.03 V supply", "VBAT 31000 counts: battery_counts_to_mv gives 5025.6 mV");
    // The simulated rocket never hears the first Arm: the app sends again.
    r.send(Command::GroundArm);
    assert!(r.wait(15.0, |v| v.ground.command.starts_with("Armed")), "{}", r.b.view().ground.command);
    assert!(r.b.view().ground.command.contains("after 2 tries"), "{}", r.b.view().ground.command);
    assert!(r.wait(5.0, |v| v.live.show_graphs), "the rocket's telemetry draws the Live graphs");
    assert_eq!(r.b.view().state.map(|s| s.0), Some("Rocket ARMED".into()), "the rocket's state, not the station's IDLE");
    r.send(Command::GroundAbort);
    assert!(r.wait(10.0, |v| v.ground.command.starts_with("Aborted")), "{}", r.b.view().ground.command);
    assert!(r.wait(5.0, |v| v.ground.log[0].kind == "Status"), "newest first: the Idle report after the heartbeat");
}

/// The controller itself, so a test can pull a station's cable.
struct Pad {
    c: Controller,
    _dir: tempfile::TempDir,
}

impl Pad {
    /// Connected to simulated stations, the rocket heard in IDLE.
    fn new(first: &str, second: Option<&str>) -> Self {
        let dir = tempfile::tempdir().unwrap();
        let opts = Options { sim_flash: dir.path().join("flash.bin"), flights_root: dir.path().join("flights"), connect_sim: false };
        let mut p = Self { c: Controller::new(&opts), _dir: dir };
        p.c.connect(first);
        assert!(p.wait(5.0, |v| v.ground.can_arm), "{}", p.c.conn);
        if let Some(port) = second {
            p.c.command(Command::StationConnect { port: port.into() });
            assert!(p.wait(5.0, |v| v.ground.second.ready));
        }
        assert!(p.wait(15.0, |v| p_state(v) == "Rocket IDLE"), "no heartbeat");
        p
    }

    fn wait(&mut self, secs: f64, until: impl Fn(&View) -> bool) -> bool {
        let end = Instant::now() + Duration::from_secs_f64(secs);
        loop {
            self.c.tick();
            if until(&self.c.view()) {
                return true;
            }
            if Instant::now() > end {
                return false;
            }
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    fn said(&self) -> String {
        self.c.view().ground.command
    }
}

fn p_state(v: &View) -> String {
    v.state.as_ref().map_or_else(String::new, |s| s.0.clone())
}

#[test]
fn abort_preempts_a_retrying_arm() {
    let mut p = Pad::new(SIM_YAGI, None);
    // The rocket misses the first Arm, so the app is waiting to send it again.
    p.c.command(Command::GroundArm);
    assert!(p.said().starts_with("Arm: try 1"), "{}", p.said());
    p.c.command(Command::GroundAbort);
    assert!(p.said().starts_with("Abort: try 1"), "at once, not after the Arm: {}", p.said());
    // The rocket was last heard in IDLE, but before the Abort: no proof.
    assert!(!p.wait(1.0, |v| !v.ground.busy), "confirmed by an old frame: {}", p.said());
    assert!(p.wait(15.0, |v| !v.ground.busy));
    assert!(p.said().starts_with("Aborted (the rocket confirmed it)"), "{}", p.said());
    assert!(!p.wait(4.0, |v| p_state(v) != "Rocket IDLE"), "the Arm was not cancelled: {}", p_state(&p.c.view()));
}

#[test]
fn abort_goes_out_on_the_second_station_when_the_first_is_down() {
    let mut p = Pad::new(SIM_YAGI, Some(SIM_MONOPOLE));
    p.c.command(Command::GroundArm);
    assert!(p.wait(15.0, |v| v.ground.command.starts_with("Armed")), "{}", p.said());
    p.c.sh.client.close("unplugged");
    assert!(p.wait(1.0, |v| !v.link.ready));
    let v = p.c.view();
    assert!(v.mode.mode == Mode::Ground && v.ground.show, "the second station carries on");
    assert_eq!(p_state(&v), "Rocket ARMED", "what was heard is kept");
    assert_eq!(v.ground.arm_via, "Arm and Abort go out on the monopole station");
    p.c.command(Command::GroundAbort);
    assert!(p.wait(4.0, |v| v.ground.command.starts_with("Aborted")), "{}", p.said());
    assert_eq!(p_state(&p.c.view()), "Rocket IDLE");
}

#[test]
fn a_command_stays_on_its_station() {
    let mut p = Pad::new(SIM_MONOPOLE, None);
    p.c.command(Command::GroundArm);
    // The yagi would be picked for a new command, not for this one's retry.
    p.c.command(Command::StationConnect { port: SIM_YAGI.into() });
    assert!(p.wait(2.0, |v| v.ground.second.ready && v.ground.busy));
    assert_eq!(p.c.view().ground.arm_via, "Arm and Abort go out on the monopole station");
    // Its station goes away: the command ends and says so, it does not hang.
    p.c.sh.client.close("unplugged");
    assert!(p.wait(1.0, |v| !v.ground.busy));
    assert_eq!(p.said(), "Not armed: its ground station disconnected");
}

#[test]
fn abort_after_launch_says_it_is_refused() {
    let mut p = Pad::new(SIM_YAGI, None);
    p.c.command(Command::GroundArm);
    assert!(p.wait(20.0, |v| p_state(v) == "Rocket LAUNCHED"), "{}", p.said());
    p.c.command(Command::GroundAbort);
    assert!(p.wait(5.0, |v| !v.ground.busy));
    assert_eq!(p.said(), "Not aborted: the rocket has launched and ignores Abort now");
    assert_eq!(p_state(&p.c.view()), "Rocket LAUNCHED");
}

#[test]
fn download_a_flight() {
    let r = Rig::new();
    assert!(r.wait(10.0, |v| v.flights.entries.len() == 2));
    let v = r.b.view();
    assert_eq!(v.flights.entries[0].name, "#2", "newest first");
    assert!(v.flights.can_download);
    r.send(Command::FlightDownload { session: 2 }); // flight 2 has a config record
    assert!(r.wait(30.0, |v| v.flights.entries.iter().any(|e| e.session == 2 && e.downloaded)), "{}", r.b.view().flights.summary);
    let shown = r.b.view().flights.shown.expect("the downloaded flight is plotted");
    let folder = Path::new(&shown.folder);
    assert!(folder.starts_with(r.dir.path().join("flights")));
    for name in ["flight.slg", "meta.json", "imu.csv", "highg.csv", "baro.csv", "gnss.csv", "events.csv", "session.txt"] {
        assert!(folder.join(name).metadata().map(|m| m.len() > 0).unwrap_or(false), "{name}");
    }
    assert!(shown.warnings.is_empty(), "flight 2 is scaled with its own config record: {:?}", shown.warnings);
    // baro.csv's altitude is above the pad (the simulated pad is ~700 m up):
    // ~0 before launch, and its apogee matches the flight's.
    let baro = std::fs::read_to_string(folder.join("baro.csv")).unwrap();
    let mut rows = baro.lines();
    let col = rows.next().unwrap().split(',').position(|c| c == "altitude_m").expect("altitude_m column");
    let alt: Vec<(f64, f64)> =
        rows.map(|l| l.split(',').collect::<Vec<_>>()).map(|c| (c[0].parse::<f64>().unwrap() / 1000.0, c[col].parse().unwrap())).collect();
    let pad: Vec<f64> = alt.iter().filter(|(t, _)| *t < 5.0).map(|a| a.1).collect();
    assert!(pad.iter().all(|a| a.abs() < 3.0), "on the pad: {:?}", &pad[..5]);
    let top = alt.iter().map(|a| a.1).fold(f64::MIN, f64::max);
    assert!((top - 3178.0).abs() < 30.0, "toy apogee ~3178 m above the pad: {top}");
    let txt = std::fs::read_to_string(folder.join("session.txt")).unwrap();
    assert!(txt.contains("(the pad: the barometer's first second after arming)"), "{txt}");
    // The board's detector records launch and apogee; both land in the CSVs.
    let events = std::fs::read_to_string(folder.join("events.csv")).unwrap();
    assert!(events.contains("launch detected (accel): at t_us 5000000"), "{events}");
    assert!(events.contains("apogee detected (baro)"), "{events}");
    let detected = std::fs::read_to_string(folder.join("flight_events.csv")).unwrap();
    let rows: Vec<&str> = detected.lines().collect();
    assert_eq!(rows[0], "t_ms,event,happened_t_us,decided_t_us,altitude_m,sensor,source");
    assert_eq!(rows.len(), 3, "{detected}");
    assert!(rows[1].contains(",launch,5000000,5100") && rows[1].ends_with(",accel,emmc"), "{}", rows[1]);
    let apogee: Vec<&str> = rows[2].split(',').collect();
    assert_eq!(apogee[1], "apogee");
    let peak_s = apogee[2].parse::<f64>().unwrap() / 1e6;
    assert!((peak_s - (5.0 + 3.0 + 24.0)).abs() < 0.05, "the toy flight peaks 27 s after launch: {peak_s}");
    // Every CSV row says which card it came from.
    let only_source = |folder: &Path, want: &str| {
        for name in ["imu.csv", "baro.csv", "events.csv"] {
            let text = std::fs::read_to_string(folder.join(name)).unwrap();
            let mut lines = text.lines();
            assert!(lines.next().unwrap().ends_with(",source"), "{name} header");
            assert!(lines.all(|l| l.ends_with(&format!(",{want}"))), "{name}: a row not from {want}");
        }
    };
    only_source(folder, "emmc");
    let plot = r.b.flight_plot().expect("plot data");
    assert_eq!(plot.id, shown.plot_id);
    assert!(plot.charts.iter().all(|c| c.lines.iter().all(|l| !l.x.is_empty() && l.x.len() == l.y.len())));
    assert!(!plot.events.is_empty());
    assert_eq!(plot.charts[0].title, "Baro altitude above the pad");
    // The Map tab's track: the log's GNSS fixes, in order, at the FAR pad, climbing.
    assert!(plot.track.len() > 10, "{} fixes", plot.track.len());
    assert!(plot.track.windows(2).all(|w| w[0].t < w[1].t));
    assert!(plot.track.iter().all(|p| (p.lat - 35.3466).abs() < 1e-6 && (p.lon + 117.8085).abs() < 1e-6));
    let top = plot.track.iter().map(|p| p.alt).fold(f64::MIN, f64::max);
    assert!(top > plot.track[0].alt + 100.0, "climbs: {} to {top}", plot.track[0].alt);

    // Flight 1 has no config record: plotted, but with the warning.
    r.send(Command::FlightDownload { session: 1 });
    assert!(r.wait(30.0, |v| v.flights.shown.as_ref().is_some_and(|s| s.plot_id != shown.plot_id)));
    assert!(r.b.view().flights.shown.unwrap().warnings[0].0.contains("assumed"));

    // The same flight from the SD NAND (the simulated board has one card) is
    // saved in its own folder, its rows marked sdnand.
    r.send(Command::FlightCard { card: 1 });
    assert!(r.wait(10.0, |v| v.flights.summary.starts_with("SD NAND") && v.flights.entries.len() == 2));
    r.send(Command::FlightDownload { session: 2 });
    assert!(r.wait(30.0, |v| v.flights.shown.as_ref().is_some_and(|s| s.folder.contains("SD NAND"))));
    only_source(Path::new(&r.b.view().flights.shown.unwrap().folder), "sdnand");
}

#[test]
fn config_save_survives_reboot() {
    let r = Rig::new();
    assert!(r.wait(10.0, |v| v.config.can_write));
    r.send(Command::ConfigEdit { key: "radio_sf".into(), text: "10".into() });
    r.send(Command::ConfigEdit { key: "hb_flight_ms".into(), text: "500".into() }); // SF10/500 kHz: 216 ms a frame
    r.send(Command::ConfigEdit { key: "imu_accel_fs_g".into(), text: "8".into() });
    r.send(Command::ConfigEdit { key: "radio_freq_hz".into(), text: "903.5".into() });
    assert!(r.wait(5.0, |_| r.field("radio_sf").differs));
    r.send(Command::ConfigSave);
    assert!(r.wait(10.0, |v| v.config.banner.starts_with("Saved.")), "{}", r.b.view().config.banner);
    assert!(!r.field("radio_sf").differs, "the board now runs what was sent");
    assert_eq!(r.field("radio_freq_hz").board.as_deref(), Some("903.500 MHz"));
    // A power cycle: a new board reading the same flash file.
    let b = FakeBoard::new(Some(r.dir.path().join("flash.bin")), monotonic());
    assert_eq!(b.active["imu_accel_fs_g"], 8);
    assert_eq!(b.active["radio_sf"], 10);
    assert_eq!(b.active["radio_freq_hz"], 903_500_000);
}

#[test]
fn bad_value_is_refused_here() {
    let r = Rig::new();
    assert!(r.wait(10.0, |v| v.config.can_write));
    // An SF12 telemetry frame takes far longer than 100 ms on air.
    r.send(Command::ConfigEdit { key: "radio_sf".into(), text: "12".into() });
    r.send(Command::ConfigEdit { key: "hb_flight_ms".into(), text: "100".into() });
    assert!(r.wait(5.0, |v| !v.config.can_write));
    assert!(r.b.view().config.issues.iter().any(|i| i.starts_with("Telemetry interval")), "{:?}", r.b.view().config.issues);
    // A window that sends Apply anyway (stale, or skipped the greyed button)
    // gets a notice; nothing reaches the board.
    r.send(Command::ConfigApply);
    assert!(r.wait(5.0, |v| v.notices.iter().any(|n| n.text.contains("Not sent"))));
    r.send(Command::DismissNotice);
    assert!(r.wait(5.0, |v| v.notices.is_empty()));
    assert!(r.field("radio_sf").board.as_deref() != Some("SF12"), "the board never got it");
    assert!(r.field("radio_sf").differs);
}

#[test]
fn wipe_needs_the_word() {
    let r = Rig::new();
    assert!(r.wait(10.0, |v| v.flights.entries.len() == 2 && v.flights.can_wipe));
    r.send(Command::FlightWipe { confirm: "wipe".into() });
    assert!(r.wait(5.0, |v| v.notices.iter().any(|n| n.text.contains("type WIPE"))));
    r.send(Command::DismissNotice);
    assert_eq!(r.b.view().flights.entries.len(), 2, "nothing wiped");
    assert!(r.b.view().flights.wipe_warning.contains("NOT been downloaded"));
    r.send(Command::FlightWipe { confirm: "WIPE".into() });
    assert!(r.wait(10.0, |v| v.flights.entries.is_empty()), "{}", r.b.view().flights.summary);
}

/// Turning a sensor off and on leaves a gap in its chart: the first point after
/// it comes back is preceded by a break, not joined to the last one before.
#[test]
fn a_sensor_turned_back_on_resumes_after_a_gap() {
    use star_fc::protocol::{STREAM_ALL, STREAM_IMU};
    let r = Rig::new();
    let accel = || -> Vec<serde_json::Value> {
        let live = r.sink.live.lock().unwrap();
        live.iter().flat_map(|v| v["points"].as_array().cloned().unwrap_or_default()).filter(|p| p["plot"] == PLOT_ACCEL).collect()
    };
    let wait_for = |n: usize| {
        let end = Instant::now() + Duration::from_secs(10);
        while accel().len() < n && Instant::now() < end {
            std::thread::sleep(Duration::from_millis(20));
        }
        assert!(accel().len() >= n, "accel points");
    };
    wait_for(3);
    assert!(accel().iter().all(|p| p["y"].as_array().unwrap().iter().all(|y| y.is_f64())), "no break while it streams");
    r.send(Command::SetStream { rate: 10, mask: STREAM_ALL & !STREAM_IMU });
    std::thread::sleep(Duration::from_millis(600));
    // Its reading boxes fade (the last values stay); the others do not.
    let stale = |label: &str| -> Option<bool> {
        let live = r.sink.live.lock().unwrap();
        let rs = live.last()?["readings"].as_array()?.clone();
        rs.iter().find(|x| x["label"] == label)?["stale"].as_bool()
    };
    assert_eq!(stale("Accel (IMU)"), Some(true));
    assert_eq!(stale("Environment"), Some(false));
    let before = accel().len();
    r.send(Command::SetStream { rate: 10, mask: STREAM_ALL });
    wait_for(before + 3);
    let pts = accel();
    let breaks: Vec<usize> = (0..pts.len()).filter(|&i| pts[i]["y"].as_array().unwrap().iter().all(|y| y.is_null())).collect();
    assert_eq!(breaks.len(), 1, "one break, where IMU came back");

    let i = breaks[0];
    assert!(i >= before && i > 0, "the break is after what came before the gap");
    let t = |j: usize| pts[j]["t"].as_f64().unwrap();
    assert!(t(i - 1) < t(i) && t(i) < t(i + 1), "the break sits inside the gap");
}

#[test]
fn either_station_alone_hears_arms_and_tracks() {
    for port in [SIM_MONOPOLE, SIM_YAGI] {
        let r = Rig::on(port);
        let name = if port == SIM_YAGI { "yagi" } else { "monopole" };
        assert!(r.wait(8.0, |v| v.ground.stations.len() == 1 && !v.ground.merged.is_empty()), "{port}: {:?}", r.b.view().ground.merged);
        assert!(r.b.view().ground.can_arm, "{port}: {}", r.b.view().ground.arm_via);
        assert_eq!(r.b.view().ground.arm_via, format!("Arm and Abort go out on the {name} station"));
        r.send(Command::GroundArm);
        assert!(r.wait(15.0, |v| v.ground.command.starts_with("Armed")), "{port}: {}", r.b.view().ground.command);
        assert!(r.wait(20.0, |_| r.b.ground_track().points.iter().any(|p| p.alt > 610.0 + 500.0)), "{port}: track");
        let g = r.b.view().ground;
        assert!(g.stations[0].arms && g.stations[0].name == name);
    }
}

#[test]
fn two_stations_heard_as_one_and_the_yagi_arms() {
    let r = Rig::on(SIM_MONOPOLE);
    let v = r.b.view();
    assert!(v.link.station, "a Heltec: the window hides the Flights tab");
    assert_eq!(v.ground.arm_via, "Arm and Abort go out on the monopole station", "alone, it arms");

    r.send(Command::StationConnect { port: SIM_YAGI.into() });
    assert!(r.wait(5.0, |v| v.ground.second.ready && v.ground.can_arm), "{:?}", r.b.view().ground.second);
    assert!(r.b.view().ground.second.text.ends_with("heltec yagi"), "{}", r.b.view().ground.second.text);
    assert_eq!(r.b.view().ground.arm_via, "Arm and Abort go out on the yagi station");
    assert!(r.b.view().ground.second.mismatch.is_empty(), "both on the defaults");

    // Two on the same antenna (two monopoles, 2026-12-05): the first-connected
    // station sends, and the line names it by its board ID.
    r.send(Command::StationAntenna { second: true, antenna: 0 });
    assert!(
        r.wait(5.0, |v| v.ground.can_arm && v.ground.arm_via.starts_with("Arm and Abort go out on the first-connected monopole station (")),
        "{}",
        r.b.view().ground.arm_via
    );
    r.send(Command::StationAntenna { second: false, antenna: 1 });
    // Its link line names the antenna it is now, not the one its INFO named at connect.
    assert!(r.wait(5.0, |v| v.link.text.ends_with("heltec yagi")), "{}", r.b.view().link.text);
    r.send(Command::StationAntenna { second: true, antenna: 1 });
    assert!(
        r.wait(5.0, |v| v.ground.can_arm && v.ground.arm_via.starts_with("Arm and Abort go out on the first-connected yagi station (")),
        "{}",
        r.b.view().ground.arm_via
    );
    r.send(Command::StationAntenna { second: false, antenna: 0 });
    assert!(r.wait(5.0, |v| v.ground.can_arm), "{}", r.b.view().ground.arm_via);
    assert!(r.wait(5.0, |v| v.ground.second.text.ends_with("heltec yagi") && v.link.text.ends_with("heltec monopole")));
    assert_eq!(r.b.view().ground.arm_via, "Arm and Abort go out on the yagi station");
    assert!(r.wait(8.0, |v| v.ground.stations.len() == 2 && !v.ground.merged.is_empty()));

    // The monopole is the first link; Arm goes out on the second.
    r.send(Command::GroundArm);
    assert!(r.wait(15.0, |v| v.ground.command.starts_with("Armed")), "{}", r.b.view().ground.command);
    // 5 s on the pad, then it flies: the map's track grows and climbs.
    assert!(r.wait(20.0, |_| r.b.ground_track().points.iter().any(|p| p.alt > 610.0 + 500.0)), "{} fixes", r.b.ground_track().points.len());
    let track = r.b.ground_track();
    assert!(track.points.windows(2).all(|w| w[0].t <= w[1].t));

    let g = r.b.view().ground;
    let (mono, yagi) = (&g.stations[0], &g.stations[1]);
    assert_eq!((mono.name.as_str(), yagi.name.as_str()), ("monopole", "yagi"));
    assert!(yagi.arms && !mono.arms);
    let heard = |s: &str| s.parse::<u64>().unwrap();
    let unique: u64 = g.merged.split(' ').next().unwrap().parse().unwrap();
    assert!(unique > heard(&yagi.heard) && unique > heard(&mono.heard), "the merge fills each station's gaps: {}", g.merged);
    assert!(unique < heard(&yagi.heard) + heard(&mono.heard), "a frame both heard counts once");
    // A folded run of telemetry names every station that heard it ("yagi, monopole").
    let heard_by = |name: &str| g.log.iter().any(|l| l.station.split(", ").any(|s| s == name));
    assert!(heard_by("monopole") && heard_by("yagi"));
    // The monopole hears the yagi's own Arm pairs (the yagi's numbering, not
    // the rocket's): logged as ours, and not counted as lost rocket frames.
    assert!(
        g.log.iter().any(|l| l.station == "monopole" && l.kind == "Arm (ours)"),
        "{:?}",
        g.log.iter().map(|l| &l.kind).collect::<Vec<_>>()
    );
    let lost_pct: f64 = g.merged.split('(').nth(1).unwrap().split(' ').next().unwrap().parse().unwrap();
    assert!(lost_pct < 15.0, "the Arm frames must not count as rocket frames lost: {}", g.merged);
    // Each frame is handled once, whichever station heard it first: the rows'
    // sequence ranges (a run of telemetry is one row) never overlap.
    let mut ranges: Vec<(u16, u16)> =
        g.log.iter().filter(|l| l.count > 0 && !l.kind.ends_with("(ours)")).map(|l| (l.seq, l.seq_last)).collect();
    ranges.sort();
    assert!(ranges.windows(2).all(|w| w[0].1 < w[1].0), "{ranges:?}");
    assert!(g.log.iter().any(|l| l.kind == "Telemetry" && l.count > 1), "telemetry runs are folded");

    // Every copy is on disk; played back, the merge comes out the same.
    let log_name = g.log_file.split(',').next().unwrap().to_string();
    let path = r.dir.path().join("flights").join(&log_name);
    r.send(Command::Disconnect);
    assert!(r.wait(5.0, |v| !v.link.open));
    let lines = std::fs::read_to_string(&path).unwrap().lines().count() as u64;
    let copies = heard(&yagi.heard) + heard(&mono.heard);
    assert!(lines >= copies, "{lines} lines, {copies} copies counted");
    r.send(Command::GroundReplay { path: path.clone() });
    r.send(Command::GroundReplaySpeed { speed: 64.0 });
    assert!(r.wait(10.0, |v| v.ground.replay.as_ref().is_some_and(|t| t.ends_with("(done)"))), "{:?}", r.b.view().ground.replay);
    let replayed = r.b.view().ground;
    let unique_again: u64 = replayed.merged.split(' ').next().unwrap().parse().unwrap();
    assert!(unique_again >= unique, "{} vs {}", replayed.merged, g.merged);
    assert!(!replayed.can_arm && replayed.stations.iter().all(|s| s.port == "replay"));
    let v = r.b.view();
    assert_eq!((v.mode.mode, tab_list(&v)), (Mode::Ground, vec!["rocket", "map", "flights"]), "a replay has the Rocket tab");
    assert!(r.b.ground_track().points.len() >= track.points.len());
}

fn tab_list(v: &View) -> Vec<&str> {
    v.mode.tabs.iter().map(String::as_str).collect()
}

#[test]
fn each_mode_shows_only_its_own_tabs() {
    let r = Rig::new();
    let v = r.b.view();
    assert_eq!(v.mode.mode, Mode::Bench);
    assert_eq!(tab_list(&v), ["status", "live", "config", "flights", "map"]);
    assert!(v.mode.self_test && !v.mode.can_replay && v.mode.map_track == "flight" && !v.live.radio);
    assert!(v.status.note.is_none() && !v.status.self_test.is_empty());
    r.send(Command::Disconnect);
    assert!(r.wait(5.0, |v| v.mode.mode == Mode::None));
    let v = r.b.view();
    assert_eq!(tab_list(&v), ["status", "flights", "map"], "offline: the downloaded flights and the replay");
    assert!(v.mode.can_replay && !v.mode.self_test);
    drop(r);

    let r = Rig::on(SIM_YAGI);
    let v = r.b.view();
    assert_eq!(v.mode.mode, Mode::Ground);
    assert_eq!(tab_list(&v), ["rocket", "map", "config"], "one Rocket tab: state, Arm, telemetry, GPS, stations");
    assert!(!v.mode.self_test && v.mode.map_track == "ground" && v.live.radio);
    assert!(!v.mode.can_replay && v.mode.replay_note.starts_with("Disconnect the board"));
    // Config: the radio and the rocket's IMU ranges.
    let keys: Vec<String> = v.config.groups.iter().flat_map(|g| g.fields.iter().map(|f| f.key.clone())).collect();
    for k in ["radio_sf", "radio_tx_dbm", "imu_accel_fs_g", "imu_gyro_fs_dps"] {
        assert!(keys.iter().any(|x| x == k), "{k} missing: {keys:?}");
    }
    for k in ["gnss_rate_ms", "hb_idle_ms", "baro_osr", "highg_odr_hz", "imu_odr_hz"] {
        assert!(!keys.iter().any(|x| x == k), "{k} shown on a ground station: {keys:?}");
    }
    assert!(r.field("radio_tx_dbm").help.contains("-9 dBm"));
    // Status: no empty self-test list, no rows that never change on a Heltec.
    assert!(v.status.self_test.is_empty());
    let names: Vec<String> = v.status.raw.iter().map(|r| r.name.clone()).collect();
    assert!(!names.iter().any(|n| n == "State" || n == "Stream rate"), "{names:?}");
    assert!(names.iter().any(|n| n == "Front end"), "{names:?}");
    // A Heltec's ID is its MAC; each simulated board has its own.
    let id = v.status.board.iter().find(|r| r.name == "Board ID (MAC)").unwrap().value.clone();
    assert_eq!(id, "d4:05:92:5a:10:01");
    assert!(r.wait(5.0, |v| v.ground.stations.first().is_some_and(|s| s.id == "d4:05:92:5a:10:01")));
    // A self-test sent anyway is refused here, with a reason.
    r.send(Command::SelfTest);
    assert!(r.wait(5.0, |v| !v.notices.is_empty()));
    assert_eq!(r.b.view().notices[0].title, "Self-test not run");
    r.send(Command::DismissNotice);
    assert!(r.wait(5.0, |v| v.notices.is_empty()));
}

#[test]
fn on_the_ground_the_state_and_stages_are_the_rockets() {
    let r = Rig::on(SIM_YAGI);
    let current = |v: &View| v.stages.iter().find(|s| s.status == "current").map(|s| s.name);
    assert!(r.wait(5.0, |v| v.state.as_ref().is_some_and(|s| s.0 == "Rocket IDLE")), "{:?}", r.b.view().state);
    assert_eq!(current(&r.b.view()), Some("Idle"));
    assert!(r.b.view().live.note.as_deref().is_some_and(|n| n.starts_with("Telemetry starts when the rocket is armed")));
    r.send(Command::GroundArm);
    assert!(r.wait(15.0, |v| v.ground.command.starts_with("Armed")), "{}", r.b.view().ground.command);
    // 5 s on the pad, then it lifts off: the stages follow the rocket, while
    // the station itself (its own state row) still says IDLE.
    assert!(r.wait(15.0, |v| current(v) == Some("Launched")), "{:?}", current(&r.b.view()));
    assert_eq!(r.b.view().state.map(|s| s.0), Some("Rocket LAUNCHED".into()));
    // The rocket's own launch detection comes down with the telemetry.
    assert!(
        r.wait(5.0, |v| v.ground.detected.first().is_some_and(|d| d.starts_with("Launch, heard at "))),
        "{:?}",
        r.b.view().ground.detected
    );
    assert!(r.b.view().ground.log.iter().any(|l| l.kind == "Event" && l.summary.starts_with("Launch detected by the rocket")));
    assert!(r.wait(5.0, |v| v.live.show_graphs && v.live.note.is_none()), "{:?}", r.b.view().live.note);
    // The Live readings come from the telemetry: GNSS filled, no temperatures.
    let batch = r.sink.live.lock().unwrap().last().cloned().unwrap();
    let readings = batch["readings"].as_array().unwrap();
    let labels: Vec<&str> = readings.iter().map(|x| x["label"].as_str().unwrap()).collect();
    assert!(!labels.iter().any(|l| l.contains("temperature")), "no temperature is sent over the radio: {labels:?}");
    let env = readings.iter().find(|x| x["label"] == "Environment").unwrap();
    let env_names: Vec<&str> = env["values"].as_array().unwrap().iter().map(|v| v[0].as_str().unwrap()).collect();
    assert_eq!(env_names, ["pressure"], "over the radio: pressure only, no chip temperatures");
    let gnss_alt = readings.iter().find(|x| x["label"] == "GNSS altitude MSL").unwrap();
    assert_ne!(gnss_alt["values"][0][1], "—", "the telemetry's GNSS fills the Live tab");
    let gnss_points =
        r.sink.live.lock().unwrap().iter().flat_map(|b| b["points"].as_array().unwrap().clone()).filter(|p| p["plot"] == 4).count();
    assert!(gnss_points > 0, "the GNSS altitude plot draws");
}
