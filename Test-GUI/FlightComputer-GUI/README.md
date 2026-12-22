# FlightComputer-GUI

A desktop app (macOS and Windows; Linux works too) for the STM32 flight computer
on the bench over USB: read its health, plot its sensors live, change its
settings without reflashing, and download recorded flights off the eMMC as
files. Rust with [Tauri](https://tauri.app): the logic is Rust, the window is a
web page drawn by the OS's own webview (WebView2 on Windows, WebKit on macOS),
so the installer is a few MB and needs no runtime.

**The firmware side does not exist yet.** The app talks to a built-in
simulated flight computer until the board implements [PROTOCOL.md](PROTOCOL.md).

## Quick start

Install Rust (<https://rustup.rs>) and Node 20+ once, then:

```bash
cd Test-GUI/FlightComputer-GUI
npm ci
npm run tauri dev -- -- --sim   # the window, live-reloading, on the simulated board
npm run tauri build             # an installer in target/release/bundle/
```

Build the app with `npm run tauri build` (or `npx tauri build --no-bundle`
for just the executable), not `cargo build`: only the Tauri CLI embeds the
window's files, and a plain cargo build opens a window pointing at the dev
server, which says "can't reach this page".

On Linux the webview needs `libwebkit2gtk-4.1-dev` (see the CI workflow for
the full list). `--sim` connects to the simulated board at start; without it,
pick the board's port and press Connect. `--sim-flash FILE` keeps the simulated
board's "flash" in a file of your choice (default: the temp folder), so saved
settings survive restarts.

Plug the board in with USB. It shows up with no driver as `/dev/cu.usbmodem…` on
a Mac or `COMn` on Windows, and the port list puts ST's USB IDs first.

## The tabs

The app works in one of two modes, from what it is connected to, and shows only that
mode's tabs. The mode is named in the top bar, so a tab is never mistaken for a broken one.

- **Bench: flight computer over USB.** The flight computer itself:
  Status, Live, Config, Flights, Map.
- **Ground station: rocket over radio.** A Heltec ground station: Rocket, Map, Config. Everything about the rocket was heard over the
  radio. A radio log being replayed is this mode too (Rocket, Map, Flights).
- With nothing connected: Status, Flights (open a downloaded flight, replay a radio log), Map.

| Tab | Mode | What it does |
|---|---|---|
| **Status** | bench | Health first, one line per subsystem (battery, GNSS, storage, radio, sensors), worded from the board's value table (firmware `src/app/gui_map.c`). Below, folded: every value row as sent (flags in words, ADC counts with volts; a row added in the firmware appears with no app change) and the board's firmware, ID, uptime and USB frame counts. The self-test per chip beside it. |
| **Live** | bench | The board sends its newest sample of each sensor at 1–200 Hz (default 50); plots of accel, gyro, high-g, baro altitude and GNSS altitude, last 30 s. Hovering one plot shows every plot's values at that instant. A debug view: the full-rate data goes to the eMMC. |
| **Rocket** | ground | The rocket as heard: its state and flight stages, **Arm / Abort** (each asks for a second click within 5 s, then is sent again until a frame the rocket sends afterwards shows the new state; there is no radio ACK). Abort works until launch is detected, is never blocked by an Arm still retrying (it replaces it), and ends the log and returns the rocket to Idle, last heard and signal; its telemetry plots (once armed) beside the GPS card (position, course, tilt, bearing and range from the ground station); then the two stations, its last Status report (each chip's value read back vs expected, every ADC count with volts) and the frames heard, a run of telemetry folded into one row. PROTOCOL.md section 8. |
| **Config** | both | Every setting, with the board's value shown only where it differs from the new one: LoRa (frequency, SF, bandwidth, coding rate, power, preamble, sync word, heartbeat intervals), GNSS, IMU, high-g, baro. *Apply* runs it, *Save to flash* makes the board boot with it. The radio link card leads with three verdicts (does telemetry fit, can Abort get through, range); time on air and duty under *Details*. On a ground station only the radio settings and the rocket's IMU ranges (they scale its telemetry) are shown. Import/export as JSON. |
| **Flights** | bench | The eMMC as a file list: one row per flight (Arm to Abort) with start time (UTC, if GPS had a fix), length and size. *Download* saves a folder per flight under `Documents/STAR Flights/` with the raw blocks, CSVs per sensor and an events file, then plots it. *Wipe card* needs you to type WIPE. |
| **Map** | both | The rocket's GPS track on an offline map: on the bench the flight open on the Flights tab, on the ground the one heard over the radio (live or replayed). The newest fix's coordinates and height sit beside its dot (in 3D, at its height); the ground station's set position and the FAR launch site are pinned. **2D** is the path on the ground; **3D** tilts the view, raises the pack's terrain and draws the path at its altitude with a curtain to the ground. *Follow* keeps the rocket in view while it moves; *Fit* frames the whole flight. Without a map pack the track is drawn on a grid. See [Map packs](#map-packs). |

A recording (from Arm to *Stop*) shows in the top bar, from every tab. It is written as it
goes to `Documents/STAR Flights/Flight data <date time>.csv` (UTC) and flushed to disk at
least every half second, so a crash, a closed window or a forgotten button loses at most
that much. Hover the bar for the file. *Stop* closes it; *Save a copy* writes it elsewhere
too. If the folder cannot be written, the bar turns red, a notice says why, and the
recording goes on in memory: press *Stop*, then *Save a copy*.

### Two ground stations

The field station is two Heltec WiFi LoRa 32 V4 boards, a yagi and a monopole, each on its
own USB port (`firmware/Ground_Station`, PROTOCOL.md 8.1). Connect one as usual. On the
Rocket tab's **Ground stations** card, pick the other's port and press *Connect*. Then:

- **One stream.** Every frame either station hears goes through one merge, keyed by the
  radio frame's sequence number and content. The first copy is the rocket's; a second copy
  only counts toward that station's share. The card shows, per station, frames heard,
  share of what the rocket sent, frames no other station heard, and signal. It also shows
  how many frames every station lost. Each station hears the other's Arm and Abort; those
  are logged as "Arm (ours)" and kept out of the merge and its loss count.
- **Either one alone works**, Arm and Abort included: one station, on either antenna, receives,
  tracks and arms by itself. If the first station drops out, the second carries on: the
  Rocket tab stays and Abort goes out through it.
- **With both, the yagi arms.** Arm and Abort go out on the station set as the yagi.
  With both set the same (two monopoles, as flown), the first-connected station arms.
- **Which is which** is each board's own setting, kept in its flash: nothing on the board
  can tell what is screwed into its antenna port. A new board says monopole. *Set yagi* /
  *Set monopole* changes it (STATION_SET), as holding the board's PRG button for 3 s does
  (the LED then blinks once for monopole, twice for yagi). The app learns it from the
  board's INFO (`heltec yagi`) and its `antenna` row. If both boards say the same, the
  first-connected station arms, and the card tags it *arms*.
- **Same radio settings.** The card lists any radio field (frequency, SF, bandwidth, CR,
  sync word) that differs between the stations. One button gives the second station the
  first one's settings and saves them. The Config tab edits the first station.
- **Radio log.** Every copy, duplicates included, is written as it arrives to
  `Documents/STAR Flights/Radio <date time>.jsonl`. *Replay a radio log…* (Flights, or the
  Rocket tab's stations card) plays one back through the Rocket tab at 1x, 4x or 16x and
  runs the same merge again. It needs no board connected: live frames and the log's would mix.
The port list offers a simulated pair (*Simulated ground station (yagi)* and *(monopole)*).
They share one rocket that sends a heartbeat and a Status report every 10 s, flies a few
seconds after it is armed, and they lose 10 % and 30 % of its frames; each hears the
other's Arm. `--sim-flight` opens the app on that pair with the rocket armed.

### Map packs

The Map tab works offline. Its tiles come from a *map pack*, a folder made before the trip
on a machine with internet:

```bash
pip install pmtiles
python3 scripts/make_map_pack.py --name FAR --center 35.3466,-117.8085 --radius-km 15
```

That writes `Documents/STAR Flights/Maps/FAR/`, where the app looks (set `STAR_FC_MAPS`
to look elsewhere). The folder holds:

- `basemap.pmtiles`: roads, water, land use and buildings, cut from the Protomaps daily
  build of OpenStreetMap, to zoom 15.
- `terrain.pmtiles`: elevation from the AWS Terrain Tiles, to zoom 12 (about 30 m).
- `pack.json`: the pack's name, bounds and attribution.

Only the tiles inside the box are fetched, by HTTP range requests. A 6 km radius is about
3 MB and takes 10 s; 15 km is a few times that. Copy the folder to any other laptop's
`Maps` folder and it works there too. The packs are listed again each time the Map tab is
opened, so one added while the app is open shows up.

Place names are left off: drawing text needs font files from the web. The terrain and the
GPS heights are both above sea level, so in 3D the path starts on the ground at the pad.
Without terrain the ground is flat, and the path is drawn from its first fix's height.

## How it works

```text
 window (ui/, TypeScript)    renders the View; sends Commands. Decides nothing.
        │  Tauri IPC: invoke("send" | "view" | "flight_plot" | "pick"), events "view" + "live"
 src-tauri/                  joins the two; native file dialogs
        │
 backend (src/backend/)      controller thread: every rule and every sentence on screen;
        │                    publishes a View when it changes, live samples in batches
   link::Client              requests numbered by seq, replies matched, 1.5 s timeouts;
        │                    each reply comes back tagged with the Purpose it was sent for
   link thread               owns the port; COBS frames + CRC-16 (protocol.rs)
        │
   ┌────┴─────────────────┐
 SerialTransport        SimTransport ── fake_board::FakeBoard (protocol-faithful stand-in)
 (serialport, DTR on)
```

**Front and back.** The backend owns everything that matters: whether Apply or
Save may be sent (connected, board IDLE, every check passing), what a reply
means, parsing what was typed (a frequency in MHz, a whole number of ms), the
WIPE confirmation, every status sentence and colour. The window shows what the
`View` says and sends `Command`s; a stale or skipped window cannot get around a
rule, because a command that is not allowed comes back as a notice, not a frame
to the board. The window keeps only screen state: the open tab, the highlighted
flight row, Live paused, the text in the wipe dialog.

- **Settings live on the board**, not in the app. The board keeps them in its
  internal flash, checks every value itself, and refuses any change once armed.
  See PROTOCOL.md §5.
- **The board streams only while a program has the port open** (USB DTR) and
  the bus isn't suspended, so it spends nothing on USB in flight. PROTOCOL.md §4.
- **Downloads are checked here, not on the board.** Every 512 B block's magic,
  epoch, position and CRC-32 are verified by `src/emmc.rs`, a second
  implementation of the `emmc_log.h` reader. A test checks it against disk
  images written by the firmware's own `emmc_log.c`.
- **Units come from the config the data was recorded with.** Accel and gyro
  LSB sizes depend on the configured range. A downloaded flight is scaled with
  the config recorded in it (record 0x16). If there is none it falls back to
  the defaults and says so.
- **No callbacks.** A request carries a `Purpose` value; its reply comes back
  from `Client::poll()` as `Event::Reply(purpose, result)` and the part of the
  controller that asked handles it with plain `&mut self`.
- **Plots are decimated, files are not.** A downloaded flight's lines are cut
  to 8000 points each (the min and max of each slice, so spikes survive)
  before they go to the window. The CSVs hold every sample.

## Files

```text
PROTOCOL.md          the contract the firmware implements
src/protocol.rs      framing, message types, payload structs
src/config.rs        config fields, allowed values with datasheet sources, blob layout
src/lora.rs          time on air, sensitivity estimate
src/records.rs       records.h structs -> units (one decoder for live and logs)
src/emmc.rs          eMMC log block checks, sessions, CSV export
src/fake_board.rs    simulated board
src/fake_station.rs  simulated Heltec ground stations (yagi, monopole) and the rocket they share
src/maps.rs          offline map packs: list them, read their PMTiles archives by byte range
src/transport.rs     serial port / simulator, port listing
src/link.rs          link thread + request/reply client
src/backend/         controller thread, Command, View; status, live, config, flights, ground,
                     stations (two-station merge, radio log, replay)
src-tauri/           the Tauri app: main.rs (entry point, --sim, --sim-flight, --sim-flash), config, icons (made from icons/source.png with `npx tauri icon`)
ui/                  the window: main.ts (layout), plots.ts (uPlot), map.ts (MapLibre, 3D path), track.ts, api.ts, types.ts, style.css
scripts/make_map_pack.py   builds a map pack for the Map tab (run with internet, before the trip)
tests/backend.rs     the whole app minus the window, against the simulator
tests/firmware_writer.rs + tests/c/write_image.c   decoder vs the firmware's emmc_log.c
e2e/app.spec.ts      the window in Chromium against the real backend (Playwright)
examples/serve.rs    the backend over a WebSocket, for e2e/
```

## Tests

```bash
cargo test        # Rust: needs no webview
npm run e2e       # the window in Chromium (npx playwright install chromium, once)
```

Where the machine has no IPv6, run the harness on 127.0.0.1
(`cargo run --example serve -- --port 5179 --host 127.0.0.1`).

Unit tests sit next to the code they check (CRC check value, COBS vectors,
payload sizes against PROTOCOL.md, config ranges, LoRa time on air against
published values, ISA altitude, block rejection, plot decimation, the simulated
board's DTR gate and armed refusals). `tests/backend.rs` drives the backend the
way the window does, against the simulated board: connect, live stream scaled
with the board's config, download a flight to disk, save a config and read it
back from the board's flash after a power cycle, Apply refused with a bad value
even when sent anyway, wipe refused without the word, and two simulated ground
stations merged into one stream with Arm going out on the yagi, logged and
replayed.

`e2e/app.spec.ts` (Playwright) loads the real window in Chromium, connected to
the real backend over a WebSocket (`examples/serve.rs`, a fresh simulated board
per page), and presses its buttons by name: the same flows, plus Apply greying
out and a number being typed key by key not getting overwritten.

`tests/firmware_writer.rs` compiles `firmware/Flight_Computer/src/app/emmc_log.c`
with the machine's C compiler, writes a disk image with the real writer, and
decodes it here. Without a compiler it is skipped, unless
`FC_REQUIRE_FIRMWARE_TEST=1`, which CI sets on Linux and macOS.

CI (`.github/workflows/flight-computer-gui-ci.yml`) runs fmt, clippy, the
TypeScript check and the Rust tests on Ubuntu, macOS and Windows, the browser
tests on Ubuntu, and keeps each OS's installer (`.exe` setup, `.dmg`, `.deb`)
for 14 days.

## Packaging

`npm run tauri build` makes the installer for the OS it runs on. They are not
signed: Windows SmartScreen asks once ("More info" → "Run anyway"), and macOS
needs right-click → Open the first time. Signing needs an Apple Developer ID
and a Windows code-signing certificate.
