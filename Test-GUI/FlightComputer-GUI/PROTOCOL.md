# Flight computer USB protocol (v1)

What the STM32 firmware must implement for the bench GUI. The reference
implementation is `src/protocol.rs`; `src/fake_board.rs` is a working
board-side example, and their unit tests pin both. **On the board so far**
(`src/board/usb_link.c`): HELLO, GET_STATUS, SET_STREAM, SELF_TEST, VALUE, SAMPLE,
CONFIG_GET/SET/SAVE/REVERT, LOG_INFO/SESSIONS/READ/ABORT/WIPE/TEST, and on a receiver
RADIO_ARM/UNARM/RX (§8); REBOOT answers NOT_IMPLEMENTED. Proposed 2026-11-06; change it here and in
`protocol.rs` together.

## 1. Transport

- USB full-speed **CDC-ACM** on USB_OTG_HS in its FS device role (`firmware.ioc`).
  A CDC device needs no driver on macOS or Windows 10/11; it shows up as
  `/dev/cu.usbmodem…` or `COMn`. The line-coding baud rate means nothing and is ignored.
- Binary only, both ways. No printf on this port (debug text goes in `TEXT` frames).

## 2. Framing

```
decoded:  type u8 | seq u8 | payload (0..~600 B) | crc16 u16 LE
on wire:  COBS(decoded) 0x00
```

- CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF), over type, seq and payload. It's the
  radio link's CRC (`src/frame.h`, `crc16("123456789") == 0x29B1`).
- COBS removes every 0x00 from the frame, so 0x00 always marks a frame boundary,
  and a host that opens the port mid-frame resyncs at the next 0x00.
- A frame that fails COBS, length or CRC is dropped silently (no NAK). The
  host times out and retries.
- All integers are little-endian, and all structs are packed.

## 3. Requests and replies

The host numbers requests `seq` 1..255. The board answers with the same `seq`.
The board sends its own messages (`VALUE` rows, `SAMPLE`, `TEXT`) with
`seq` 0.

| type | name | payload (host → board) | board answers |
|---|---|---|---|
| 0x01 | HELLO | — | INFO |
| 0x02 | GET_STATUS | — | every VALUE row (seq 0), then ACK |
| 0x03 | SET_STREAM | `u16 rate_hz, u8 mask` (bit 0 IMU, 1 high-g, 2 baro, 3 GNSS) | ACK |
| 0x04 | SELF_TEST | — | IDLE only: checks the chips again now (`board_chips.h`), then every VALUE row (seq 0), then ACK. WRONG_STATE (detail = state) otherwise |
| 0x10 | CONFIG_GET | `u8 slot` (0 active/RAM, 1 saved/flash, 2 firmware defaults) | CONFIG, or ACK FLASH_ERROR if slot 1 is empty |
| 0x11 | CONFIG_SET | config blob (§5) | ACK. Validated and applied to RAM, **not** saved |
| 0x12 | CONFIG_SAVE | — | ACK. Writes the RAM config to flash |
| 0x13 | CONFIG_REVERT | — | ACK. Reloads RAM from flash (or defaults) |
| 0x20 | LOG_INFO | — | LOG_INFO_REPLY |
| 0x21 | LOG_SESSIONS | `u16 start` | SESSIONS |
| 0x22 | LOG_READ | `u32 first_block, u32 count` | `count` × LOG_BLOCK, then ACK |
| 0x23 | LOG_ABORT | — | ACK (and the running LOG_READ ends with ACK OK, detail 1) |
| 0x24 | LOG_WIPE | `u32 0x45504957` ("WIPE") | ACK |
| 0x25 | LOG_TEST | `u32 seed` | LOG_TEST_REPLY. SELF_TEST/IDLE only (else WRONG_STATE) |
| 0x26 | LOG_SELECT | `u8 card` (0 eMMC, 1 SD NAND) | ACK. The LOG_* commands after it use that card; the board starts on the eMMC. BAD_VALUE for another number. SELF_TEST/IDLE only |
| 0x30 | REBOOT | `u32 0x544F4F42` ("BOOT") | ACK, then reset |
| 0x31 | ENTER_DFU | `u32 0x21554644` ("DFU!") | ACK, then the board drops off USB and its ROM bootloader enumerates as USB DFU (0483:df11) for a firmware update (`pio run -e usb -t upload`). SELF_TEST/IDLE only (else WRONG_STATE) |
| 0x40 | RADIO_ARM | — | receiver only: sends the Arm pair (§8); ACK OK or RADIO_ERROR |
| 0x41 | RADIO_UNARM | — | receiver only: sends Un-arm twice (§8); ACK OK or RADIO_ERROR |
| 0x50 | STATION_SET | `u8 antenna` (0 monopole, 1 yagi) | Heltec ground station only (§8.1): ACK, saved. BAD_VALUE for another number. The flight computer answers NOT_IMPLEMENTED |

| type | name (board → host) | payload |
|---|---|---|
| 0x7F | ACK | `u8 for_type, u8 result, u16 detail` |
| 0x81 | INFO | `u8 protocol_version (1), u8 config_version, u16 config_size, u32 uptime_ms, u8 uid[12], char fw_git[16], u32 build_unix` |
| 0x83 | VALUE | one row of the board's value table, see below; every row at 1 Hz |
| 0x90 | CONFIG | `u8 slot, blob` |
| 0xA0 | LOG_INFO_REPLY | `u8 disk_state, u32 epoch, u32 data_start_lba, u32 capacity_blocks, u32 blocks_used, u32 sessions` |
| 0xA1 | SESSIONS | `u16 total, u8 n, n × {u32 session, u32 first_block, u32 blocks, u32 duration_ms, u32 utc_start}`, n ≤ 24 |
| 0xA2 | LOG_BLOCK | `u32 block_index, u8 raw[512]` |
| 0xA3 | LOG_TEST_REPLY | `u8 status (emmc_status_t), u32 lba, u16 blocks, u16 bad_blocks, u16 first_bad (0xFFFF none), u32 elapsed_ms` |
| 0xB0 | SAMPLE | `u8 record_type, record bytes` (`src/app/records.h` structs as-is) |
| 0xB1 | TEXT | UTF-8 debug line |
| 0xB2 | RADIO_RX | receiver only: `u8 type, u16 seq, i16 rssi_x2, i16 snr_x4, u8 len, payload`, every radio frame heard (§8) |

**ACK results:** 0 OK · 1 BAD_FRAME (wrong payload size) · 2 UNKNOWN_TYPE ·
3 BAD_VALUE (detail = config field id, or the bad number) · 4 WRONG_STATE (detail =
flight state) · 5 BUSY · 6 FLASH_ERROR · 7 STORAGE_ERROR · 8 NOT_IMPLEMENTED ·
9 BAD_MAGIC · 10 RADIO_ERROR (detail = the radio's send result).

**VALUE** (`u8 index, u8 count, u8 type, u32 value`, then three NUL-ended
strings: `name`, `unit`, `labels`). One row of the firmware's value table,
`src/app/gui_map.c`, which is the one place a firmware value gets its GUI
name. The GUI shows the rows it is sent, in order, so a row added, renamed or
removed there needs no GUI change. Types: 0 u8, 1 u16, 2 u32, 3 i8, 4 i16,
5 i32 (`value` holds it sign-extended). `labels` is a comma list naming an
enum's values from 0 (`"UNKNOWN,OK,WARN"`), empty for a plain number. Rows
named `self_test_*` go in the self-test list; each holds the chip's last live
check (Idle report or SELF_TEST), or its boot result if it was never checked
live. The GUI reads three names itself:
`state` (flight_state_t), `flags` and `stream_rate_hz`. Flags: bit 0 on USB
power (TPS2121 `SW_ST`), bit 1 RAM config differs from flash, bit 2 streaming,
bit 3 flash held no valid config (running defaults).

**The board converts and judges its own analog readings.** It knows its divider
resistors, ADC reference, sense circuit and battery; the app knows none of them
and shows what its VALUE rows say, unchanged. No raw ADC counts go over USB.

- `battery_mv`: battery voltage in mV, after the divider and ADC reference are
  accounted for. 0 when `battery_state` is NOT_MEASURED.
- `battery_state`: 0 NOT_MEASURED (no reading yet, or the battery cannot be read
  in this power state) · 1 OK · 2 LOW · 3 CRITICAL. The thresholds are the
  firmware's, set for the battery the board is built for.
- `pyro_state[ch]`: 0 NOT_MEASURED · 1 OPEN · 2 CONTINUITY · 3 SHORT, from the
  board's own continuity thresholds for the e-match it is built for.
- `pyro_mohm[ch]`: the measured bridge resistance in mΩ; `0xFFFF` when it is above
  what the sense circuit can measure (an open channel). Shown next to the verdict
  so a marginal e-match is visible, never used by the app to decide anything.

## 4. When the board talks: the DTR gate

The board sends **nothing unsolicited** (no VALUE rows, no SAMPLE) unless all of these hold:

1. USB is *configured* (enumerated by a host), **and**
2. the bus is not *suspended*. A host stops sending SOF packets within 3 ms
   when the cable is pulled or the laptop sleeps, and the USB core raises a
   suspend interrupt. With no VBUS-sense pin (PA9 is unused), this is how the
   board detects that the cable is gone, **and**
3. the host holds **DTR** (CDC `SET_CONTROL_LINE_STATE`, bit 0). DTR is set when a
   program opens the port and cleared when it closes it. pyserial sets it on
   macOS and Windows; the app also sets it explicitly.

`SAMPLE`s also need `rate_hz > 0` from SET_STREAM. Do not use `SW_ST`
for this: it reports which supply powers the board, and on a battery it reads
"battery" even with a laptop plugged in.

Streaming is the lowest-priority work on the board. Each SAMPLE is the newest
copy of each sensor (`sensors_core_t.*_latest`), sent at `rate_hz` (≤ 200). If
the CDC IN endpoint is busy, the board **drops** the sample. It never waits, and
it never delays a sensor task or the log writer.

## 5. Config blob (version 3, 56 B)

Header `u8 version (3), u8 reserved, u16 size (56)`, then the fields below in
order, then `u32 CRC-32` (IEEE, the same function as `emmc_log_crc32`) over
everything before it. Values are in physical units; the firmware maps them to
register codes. The GUI's allowed sets (and their datasheet citations) are
`src/config.rs` `fields()`.

| id | field | type | allowed | default |
|---|---|---|---|---|
| 1 | radio_freq_hz | u32 | 902 000 000 … 928 000 000, and the whole signal (± bw/2) inside it | 915 000 000 |
| 2 | radio_sf | u8 | 7 … 12 | 9 |
| 3 | radio_bw_hz | u32 | 125000, 250000, 500000 | 500000 |
| 4 | radio_cr | u8 | 5 … 8 (= 4/5 … 4/8) | 5 |
| 5 | radio_tx_dbm | i8 | −9 … 22 | 22 |
| 6 | radio_preamble | u16 | 6 … 1024 | 8 |
| 7 | radio_sync_word | u16 | 0x1424, 0x3444 | 0x1424 |
| 8 | hb_self_test_ms | u16 | 100 … 60000 (saved; nothing sends in self-test yet) | 1000 |
| 9 | hb_idle_ms | u16 | 1000 … 60000 | 10000 |
| 10 | hb_flight_ms | u16 | 50 … 60000: telemetry period once armed (`telemetry_task.c`), and one telemetry frame (51 B) on air for at most 80 % of it at the configured SF/BW/CR/preamble (refused as field 10) | 200 |
| 11 | gnss_rate_ms | u16 | 100, 125, 200, 250, 500, 1000 | 100 |
| 12 | gnss_dyn_model | u8 | 0, 2 … 8 (CFG-NAVSPG-DYNMODEL) | 8 (airborne <4g) |
| 13 | gnss_constellations | u8 | bits: 0 GPS, 1 SBAS, 2 Galileo, 3 BeiDou, 4 QZSS, 5 GLONASS. Only 0x1F (the module's default) until the firmware sends CFG-SIGNAL | 0x1F |
| 14 | imu_odr_hz | u16 | 26, 52, 104, 208, 416, 833, 1666, 3332, 6667 (above 833 read from the chip's FIFO in bursts; see `fc_config.c`) | 6667 |
| 15 | imu_accel_fs_g | u8 | 2, 4, 8, 16 | 16 |
| 16 | imu_gyro_fs_dps | u16 | 125, 250, 500, 1000, 2000, 4000 | 4000 |
| 17 | highg_odr_hz | u16 | 50, 100, 400 (no 1000 Hz normal mode) | 400 |
| 18 | baro_osr | u16 | 256, 512, 1024, 2048, 4096 | 4096 |
| 19 | role | u8 | 0 transmitter (flight computer), 1 receiver (ground station); read at boot | 0 |
| 20 | det_launch_mg | u16 | 1200 … 15999, and below the accel range (`imu_accel_fs_g` × 1000, refused as field 20) | 2500 |
| 21 | det_launch_ms | u16 | 10 … 2000 | 100 |
| 22 | det_launch_alt_m | u16 | 5 … 1000 | 30 |
| 23 | det_apogee_min_ms | u16 | 0 … 60000 (after launch) | 3000 |
| 24 | det_apogee_drop_m | u8 | 1 … 100 | 10 |
| 25 | det_apogee_hold_ms | u16 | 50 … 5000 | 500 |
| 26 | det_landing_band_m | u8 | 1 … 50 (±) | 3 |
| 27 | det_landing_still_s | u8 | 1 … 120 | 5 |

Fields 20–27 set launch/apogee/landing detection (`src/app/flight_detect.h`, §7
event). It is recorded only: nothing acts on it. They are read at each Arm.

**Version 2** (43 B: header, fields 1–19, CRC) is still read by the firmware, from
USB, from a flash record or from a ground station's NVS, and by the app, from a
board, a flight log's REC_CONFIG or a settings file. Its detection fields take their
defaults, so a board updated with settings saved keeps them.

The allowed values are what the firmware can run (`src/app/fc_config.c`
`fc_config_check`), narrower than the chips in places: SF 7–12 and 125/250/500 kHz
are what its time-on-air covers, Idle sleeps in whole seconds. The defaults are what
the firmware ran with constants before settings existed: CTRL1_XL 0x74 and CTRL2_G
0x71, 400 Hz high-g, 10 Hz airborne-4g GNSS, the MS5611 10 ms step, +22 dBm with an
8-symbol preamble. `tests/usb_frame.rs` holds `config.rs` to the firmware's checks
and defaults. **The radio defaults are still placeholders**: no one has picked the
frequency, SF or power.

**When each setting takes effect on the board:** the radio at once (it reruns its
start-up, which drops the link for a moment), the Idle interval from the next
heartbeat, the IMU, high-g, barometer and GPS the next time they start (at Arm; they
are off in SELF_TEST and IDLE, the only states that accept settings), detection at
each Arm. Not done yet:
the REC_CONFIG log record below.

### Amateur (ham) operation

The radio link runs under a US amateur licence in the 33 cm band (902–928 MHz,
47 CFR 97.301), not as an unlicensed ISM device. So any fixed frequency is
allowed at full power (the SX1262 tops out at +22 dBm), and **the whole signal
stays in the band**: `radio_freq_hz ± radio_bw_hz / 2` must be inside
902–928 MHz. CONFIG_SET refuses it otherwise (BAD_VALUE, detail = 1).

### Rules the board enforces (the GUI's checks are only a convenience)

- **CONFIG_SET checks every field** against the table and refuses with
  BAD_VALUE (detail = id) on the first bad one. It also refuses a wrong version,
  size or CRC (BAD_FRAME). The board never stores a value it would refuse.
- **CONFIG_SET, CONFIG_SAVE, CONFIG_REVERT and LOG_WIPE refuse outside SELF_TEST/IDLE**
  (WRONG_STATE). Nothing about the rocket changes once it is armed.
- **Applying.** The board reconfigures the chips from the new values: the SX1262
  through SetModulationParams/SetPacketParams/SetTxParams, the sensors through their
  CTRL registers, and the GNSS through UBX-CFG-VALSET to the **RAM layer only**. It
  never writes the GPS module's own flash or BBR; the board pushes its config on
  every boot. Sensor periods (`SENSORS_IMU_PERIOD_US` etc.) become runtime values
  derived from the ODRs.
- **Storage:** the last 128 KB sector of internal flash (`0x08060000`, sector 3 of
  the H723VE's four). Each save appends a new record at the next free 32-byte
  flash word: `u32 magic "FCCF", u32 sequence, blob`, padded to whole flash words.
  At boot the board takes the valid record with the highest sequence. When the
  sector is full it is erased and the current config is written first. The
  sector is erased only in IDLE, because erasing stalls the CPU. A torn write or
  a blank sector falls back to defaults and sets bit 3 of the `flags` row. The linker
  script's FLASH length becomes 384K.
- **The config goes in every flight log.** On ARMED, right after
  SESSION_START, the board appends record **0x16 REC_CONFIG** carrying the active
  blob (56 B; 43 B before version 3). Without it a downloaded flight cannot know its accel and gyro LSB
  sizes, so the GUI falls back to the defaults and labels the flight that way.

## 6. eMMC log access (the Flights tab)

The eMMC format is `src/app/emmc_log.h`. Over USB the board only finds and
sends raw blocks. **The GUI checks every block itself** (magic, epoch, position,
CRC-32), so a board-side bug cannot vouch for its own data.

- **Mounting from IDLE.** `EMMC-ARCHITECTURE.md` §3 keeps the card untouched before
  ARMED. The first LOG_INFO, LOG_SESSIONS or LOG_READ in IDLE brings the card up
  and mounts it, as Arm would. The card is still started at most once per power-up
  (no repeated CMD0/CMD1: datasheet p.28). Reads never write anything. A failed
  start returns STORAGE_ERROR, and the disk state goes to FAULT as on Arm.
- **LOG_INFO** `blocks_used` = `emmc_log_t.head - data_start`. `head` is an LBA, not
  a count.
- **LOG_SESSIONS.** A session number never decreases along the log, so the board
  finds each session's first block by binary search on the block header's
  `session` field: ~23 reads per session for 4 GB, without reading the data.
  `duration_ms` = last record's `t_ms` − first record's `t_ms`, from the first
  and last block. `utc_start` = Unix seconds of the first GNSS fix in the session
  (from NAV-PVT's date and time), 0 if there was none. Sessions are listed
  oldest first, `SESSIONS_PER_FRAME` = 24 per page.
- **LOG_READ** streams `LOG_BLOCK` frames as fast as the CDC endpoint takes them.
  USB flow control does the pacing, so no host acks are needed. A finished read ends
  with `ACK OK detail 0`, an aborted one with `ACK OK detail 1`. One read runs at a
  time (otherwise BUSY). Blocks past the end of the log are not sent. Reads run in
  the log writer's task, between chunk writes, never while recording.
- **LOG_WIPE** writes a new superblock with a higher epoch (`format()` in
  `emmc_log.c`). Old blocks become invalid; nothing is erased. IDLE only.
  The next flight is session 1. Chunks still queued from the last Un-arm are
  written first (as for every read: `emmc_log_open`).
- **LOG_TEST** (`emmc_log_check`) is the hardware check of the storage path:
  one 32-block multi-block write of a seeded pattern to LBAs
  `data_start - 32 .. data_start - 1` (the unused gap between the superblock and
  the log), one multi-block read back, compare. It uses the same DMA chunk
  buffer and transfer size as the log, never touches a flight, and is refused
  while recording or with chunks queued (status 3). The GUI's **Test card**
  button runs it and prints the result under the flight list.
- **Hardware procedure** (Flights tab, board in IDLE): 1) Test card: expect
  "passed, 32 blocks". 2) Arm, wait ~30 s, Un-arm. 3) Refresh: a new flight with
  a plausible length. 4) Download: no "blocks failed their check" warning, and
  imu/baro CSVs with steady t_us. 5) Power-cycle, Refresh: the same flight list
  (the log survived). 6) Optional: Arm, cut power while armed, power up, Refresh:
  that flight is listed up to ~1 s before the cut; a later Arm makes the next
  number and old flights still download clean.

At USB full speed (12 Mbit/s, ~0.8–1 MB/s of payload in practice), a 10-minute
flight at ~50 kB/s (~30 MB) downloads in about 30–40 s.

## 7. Record types in SAMPLE and in the log

`src/app/records.h`: 0x10 IMU (18 B), 0x11 high-g (7 B), 0x12 baro (12 B), 0x13 GNSS
(49 B), 0x14 health (25 B), 0x15 event (14 B), plus the proposed 0x16 config (§5).

0x15 event is what the board's detector (`src/app/flight_detect.c`) thinks
happened. It is recorded only: the board changes no state and fires nothing on
it. `u32 t_us` (when it decided), `u32 at_us` (when it thinks it happened:
launch, the first sample of the thrust run; apogee, the peak; landing, when the
altitude settled), `i32 alt_cm` (barometric altitude above the pad at `at_us`),
`u8 kind` (1 launch, 2 apogee, 3 landing), `u8 why` (bit 0 accelerometer, bit 1
barometer). At most one of each per arming, in that order. A download writes
them to `events.csv` as text and to `flight_events.csv` as columns. The log's own records are 0x01–0x04 (`emmc_log.h`). One
decoder (`src/records.rs`) serves both the live plots and downloaded flights.

## 8. The receiver (ground station) and the radio frames

A board whose config `role` is 1 boots as the ground station (`src/app/ground_task.c`):
its radio listens all the time and nothing else runs (no Idle, sensors, GPS, eMMC,
telemetry); it never arms itself. Every radio frame it hears goes to the laptop as
RADIO_RX. The radio frames (`src/radio/frame.h`, CRC-16 as in §2, payloads
little-endian, layouts in `src/app/status_report.h`):

| type | name | from | payload |
|---|---|---|---|
| 0x01 | Heartbeat | rocket, Idle, ~10 s | `u8 state, u16 battery_mv (0 on USB), u32 uptime_s` |
| 0x03 | Status | rocket, right after each heartbeat | `u8 state, u32 uptime_ms, u32 heartbeat_count, u16 adc[7]` (raw: VBAT, EXT_SENSE_1, PYRO_1/2_CONT, EXT_SENSE_2, ALT_CURR, CURR), `u16 battery_mv, u8 flags (bit 0 on USB), u8 live_mask, {u8 result, u8 value} x8` (self-test order; value: IMU/high-g WHO_AM_I, baro PROM CRC, radio start-up step, eMMC CMD13 state), `u16 radio_device_errors` (45 B) |
| 0x21 | Telemetry | rocket, armed, every `hb_flight_ms` | `u8 state \| detected << 5` (state in bits 0–4; bits 5/6/7 = launch/apogee/landing detected this arming, logged only), `u32 uptime_ms, u8 fresh \| fix_type << 4` (fresh bits = IMU, high-g, baro, GNSS new), `i16 accel[3], i16 gyro[3]` (ISM330DHCX raw), `i8 highg[3]` (raw), `u24 pressure_pa`, `i32 lat_e7, lon_e7`, `i24 hmsl_dm`, `i16 vel_n, vel_e, vel_d` (0.1 m/s), `u8 hacc, vacc` (0.5 m, 255 = or worse), `u8 sats` (44 B; `status_report.h`). Replaces 0x20, the unpacked 57 B v1, which the app still reads |
| 0x10 | Arm | ground | `u32 key, u32 ~key, u8 target` (`arm_gate.h`) |
| 0x11 | UnArm | ground | — |

**Arming.** The rocket's gate needs two Arm frames with consecutive sequence numbers
within 2 s. In Idle the rocket listens 33 ms a second, so the ground sends each with a
~1065 ms preamble: floor(1065 ms / symbol time) symbols at the configured SF and
bandwidth (`lora_wake_preamble`: 260 at SF9/125 kHz, 4160 at SF7/500 kHz), long
enough to span the sleep, short enough for the chip's 2 x 33 + 1000 ms header
wait (SX1262 DS 13.1.7), and the rocket listens
continuously while the first is pending. There is no radio ACK: the ground knows the
rocket armed from its Telemetry (state ARMED), and disarmed from its Heartbeat (IDLE,
sent on entering Idle). A sniff misses a preamble now and then, and an armed rocket is
deaf while it sends Telemetry, so **send again until the rocket's own frames show the
new state** (bench, 2026-11-08: Arm took 1-3 tries, Un-arm 1-3).

### 8.1 The Heltec ground station

The field station is two Heltec WiFi LoRa 32 V4 boards (ESP32-S3 + SX1262), one on a
yagi and one on a monopole, each on its own USB port (`firmware/Ground_Station`). Each
speaks this protocol as a receiver: the same framing, INFO, CONFIG_* (the config blob of
§5; `role` must be 1, BAD_VALUE detail 19 otherwise), RADIO_RX for every frame that
decodes (a frame that fails is only counted: `frames_bad`, `crc_errors`), and VALUE rows
once a second and on GET_STATUS. It runs the flight computer's own `usb_frame.c`, `fc_config.c`,
`frame.cpp` and `sx1262_setup.cpp`, so its radio settings, its checks and the frames it
decodes cannot drift from the rocket's.

- **Which antenna.** INFO's `fw_git` reads `heltec yagi` or `heltec monopole` (16 B field), and
  the `antenna` VALUE row says the same (0 monopole, 1 yagi). STATION_SET changes it;
  holding the board's PRG button 3 s toggles it. Kept in NVS.
- **Arming.** Either station sends RADIO_ARM and RADIO_UNARM. The app picks which: the
  yagi when both are connected, the only one otherwise; when both say the same antenna
  (two monopoles), the one the app connected to first, named by board ID. They go out at the SX1262's lowest power (-9 dBm at the chip; about
  +4 dBm out of a V4.3, -9 dBm out of a V4.2), whatever `radio_tx_dbm` says, because the
  other station sits beside it.
- **Not there:** the LOG_* commands, LOG_SELECT, ENTER_DFU and the self-test answer
  NOT_IMPLEMENTED (SET_STREAM is accepted; nothing streams); the GUI hides the tabs that
  need them. Firmware goes on over USB-C with `pio run -e heltec_v4 -t upload`.
- **VALUE rows:** role, state (IDLE), flags, antenna, front_end (the RF front end found at
  boot: GC1109 on a V4.2 board, KCT8103L on a V4.3; it is what tells the two apart), uptime,
  battery (0 when no cell is fitted), frames_heard, frames_bad, crc_errors, last_rssi,
  last_snr, radio_setups, radio_setup, radio_device_errors, radio_sends,
  radio_send_errors, stream_rate_hz.
- **Board ID:** INFO's uid is the ESP32's MAC (6 bytes, as esptool prints it), then zeros.

The GUI merges the two stations' RADIO_RX by the radio frame's sequence number, so a
frame either antenna heard counts once. A station also hears the other one's Arm and
Un-arm (types 0x10, 0x11) and forwards them like any frame, numbered with the *sending
station's* sequence, not the rocket's. They never enter the merge or its loss count (they
would read as hundreds of rocket frames lost); the frame log shows them as "Arm (ours)".
