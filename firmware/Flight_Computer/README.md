# Flight_Computer

The software that runs on the rocket's flight computer (an STM32H723 chip).
So far: the list of radio functions, a pretend radio, and tests for them.

## Overview

The rocket gets commands from the ground over a radio (a LoRa radio chip
called the SX1262). The rest of the code never talks to that chip directly.
It only uses the three functions listed in `src/radio/radio.h`:

- `radio_probe()` checks that the radio chip is there and answering.
- `radio_receive()` checks whether a message has arrived, without waiting.
- `radio_send()` transmits heartbeats and self-test reports to the ground station. Success requires SX1262 TxDone within a bounded timeout. No ground-station ACK is required.

Because everything goes through these three functions, we can later swap in a
pretend radio and test the code on a laptop with no hardware.

What exists now: `src/radio/radio.h`, a pretend radio, and 14 tests for it.
CI runs the tests on every PR that touches `firmware/` (`.github/workflows/firmware-ci.yml`).
The real radio driver and the message format come in later PRs.

## LEDs

LED1 (PB9) is yellow. LED2 (PE0) is green. There is no third lamp.

Agreed with Inez on 2026-11-13: armed is a fast green blink with yellow off, not solid green. Solid green already means a self-test FAIL, and it stays solid after arming so a failed chip is still obvious. A warning blinks green with the yellow heartbeat. The first Arm frame is a yellow double-blink until the second frame. Idle is one yellow flash about every 10 seconds. Un-arm returns to that Idle flash.

## Architecture

```text
 flight code (arming safety, state machine, ...)     <- later PRs
        |
        |  only uses these three functions
        v
  radio_probe()  radio_send()  radio_receive()       <- src/radio/radio.h
        |
        +--> real radio driver (talks to the chip)   <- later PR
        +--> pretend radio (for laptop tests)        <- tests/radio/test_radio_seam/
```

## Directory structure

```text
Flight_Computer/
├── README.md
├── firmware.ioc              # STM32CubeMX project: pins, clocks, peripherals
├── .mxproject                # CubeMX bookkeeping (generated)
├── Core/                     # CubeMX only: main.c, stm32h7xx_*, freertos.c (generated)
├── Drivers/  Middlewares/    # ST HAL, FreeRTOS and the USB device library (vendored by CubeMX)
├── USB_DEVICE/               # CubeMX only: the USB serial (CDC) device; user code in usbd_cdc_if.c
├── src/                      # every hand-written file
│   ├── board/                # talks to the STM32: board_*, bring-up, sleep, eMMC adapter, USB link
│   ├── chips/                # chip drivers: IMU, high-g, baro, UBX, SD SPI, SX1262, eMMC card
│   ├── radio/                # radio link: frame, ARM gate, Link, radio.h, radio task
│   └── app/                  # portable logic and tasks: cores, flight state, Idle, self-test,
│                             #   eMMC log, records, USB frames, gui_map (+ IDLE.md, SELF_TEST.md,
│                             #   DEVICE_CHECKS.md)
├── tests/                    # every host test
│   ├── radio/                # PlatformIO (Unity) suites: pio test -e native
│   │   └── test_radio_seam/  #   e.g. 14 tests for what radio.h promises, with a pretend radio
│   ├── chips/ app/ emmc/ idle/ self_test/   # CMake suites
│   ├── e2e/                  # end-to-end: the simulated flight and Idle
│   └── fakes/                # pretend chips for the tests, never built into the rocket
└── platformio.ini            # env:flight (the board) and env:native (laptop tests)
```

CubeMX writes `Core/` next to `firmware.ioc` on every Generate Code, so the
two must stay in the same folder. Hand-written code never goes in `Core/`: it
lives in `src/`, which CubeMX doesn't touch.

Written in C++ (C++11). Everything lives in `namespace radio_link`.

## Quick start

```bash
cd firmware/Flight_Computer
pio test -e native
```

You should see 14 tests pass. If `pio` is missing, install PlatformIO with
`pipx install platformio`.

## Documentation

- [`STM32-UPLOAD-REQUIREMENTS.md`](STM32-UPLOAD-REQUIREMENTS.md): **read first**
  before building or flashing. Tools to install, ST-Link wiring, upload commands
  and the rules for the CubeMX project.

- [`src/app/gui_map.c`](src/app/gui_map.c): the one table that gives each firmware
  value its name in the bench GUI (`Test-GUI/FlightComputer-GUI`, protocol in its
  `PROTOCOL.md`). Add a row there and the GUI shows it.
- [`src/radio/radio.h`](src/radio/radio.h): the radio functions. The comment above each
  one says what it promises.
- [`tests/radio/test_radio_seam/test_main.cpp`](tests/radio/test_radio_seam/test_main.cpp):
  the tests. They run against the pretend radio, and the promises they check
  are the ones the real radio driver must also keep.

## Radio link status

What exists, and what has been tested where.

| Piece | File | Tested |
|-------|------|--------|
| Frame format and CRC-16 | `src/radio/frame.*` | host tests (`test_frame`) |
| ARM safety gate | `src/radio/arm_gate.*` | host tests (`test_arm_gate`) |
| Receive, decode, ARM gate glue | `src/radio/link.*` | host tests with the fake radio (`test_link`) |
| SX1262 receive path (4 SPI exchanges) | `src/chips/sx1262.*` | host tests against a pretend chip (`test_sx1262_receive`) |

Run all of them on a laptop: `cd firmware/Flight_Computer && pio test -e native`

### On two boards (2026-11-08)

Board A flight firmware (role transmitter), board B the same firmware with config
`role` = receiver (`src/app/ground_task.c`), a laptop on B's USB. Frames and the
ground's Arm/Un-arm are in `Test-GUI/FlightComputer-GUI/PROTOCOL.md` section 8.

| Check | Result |
|---|---|
| Idle Heartbeat + Status (7 ADC counts, each chip's read-back) A to B | 18 of 18 frames, 0 CRC errors, RSSI -2..-26 dBm at the bench |
| Arm by radio from B | A ARMED in 1-3 tries (a 33 ms sniff misses a preamble now and then) |
| Recording while armed | eMMC mounted, 60 chunks / ~25 s, 0 records dropped |
| Power off, back on, read back over USB | 2 sessions, 2816 of 2816 blocks valid (magic, epoch, position, CRC-32) |

Bugs found and fixed on the way: the SX1262 asleep between sniffs was never
woken before a command (`board_spi_wake`), so most Idle sends failed; the
second Arm frame was always lost to the sniff's header wait (the radio now
listens continuously while an Arm is pending); the eMMC's polled EXT_CSD read
was starved at Arm and the disk went FAULT (no task switch during that read).

### Not done yet

Nothing here has run on a real radio or on the STM32.

- Chip start-up: `radio_probe()`, frequency, LoRa settings, TCXO, DC-DC, RF switch. Two requirements for it: LoRa CRC on (otherwise `crc_errors()` never counts anything), and `start_rx_continuous()` after start-up and after every send.
- Stack: with the buffers in `Link` and `Sx1262`, `Link::poll` uses 32 bytes and `Sx1262::receive` 48 (arm-none-eabi-g++ -O2 `-fstack-usage`); the two objects hold about 0.8 KB between them, so allocate them statically, once per radio task.
- The real `SpiBus` (STM32 HAL SPI plus the BUSY pin) and the pin map.
- A function that defines `radio_probe` / `radio_receive` / `radio_send` on top of `Sx1262`.
- A board build environment for the STM32H723.
- The send path (`radio_send`) on the real chip.
- Hardware bring-up: first packet over the air.
- Decisions for the lead: frequency (915 MHz fits the Wio module; 137 MHz does not), the real ARM key, the confirm window, the target id, whether ARM needs a real secret.
- Decision for the lead: what happens when the ground station reboots. Its sequence counter restarts, and every ARM is rejected as stale until the rocket reboots (pinned by `test_ground_reboot_rejects_arm_until_rocket_reboots`). Options: the ground saves its counter and keeps counting, or ARM carries a session number that resets the rocket's window.

### Known limits of the message format

- ARM protects against accidents and noise, not an attacker: there is no secret, so a recorded ARM pair can be replayed once the rocket reboots.
- There is no acknowledgement; the ground cannot tell whether ARM arrived.
- The sequence number is forgotten on reboot.
- The key, window and target id in `arm_gate.h` are placeholders.

## Self-test integration

[Inez confirmed the radio requirements in #137](https://github.com/calstar/STAR/issues/137#issuecomment-6486161496). Heartbeats run at 1–2 Hz during self-test and roughly once every ten seconds in Idle. Messages carry a type, sequence number and checksum; Ryan still owns their exact byte layout. `ErrTimeout` and `NotImplemented` distinguish an expired transmission from an absent driver. A no-op or queued packet must never return `Ok` from `radio_send()`.

The portable C coordinator lives in [`src/app/`](src/app/SELF_TEST.md). A C++ adapter must translate its status snapshot into the agreed packet and map radio outcomes to the C callback contract. If a transmission exceeds the callback budget, a separate driver service must own it while the callback polls bounded state. The current header supplies no implementation, timeout value, packet encoder or such service.

## Health monitoring and startup report

See [src/app/HEALTH-RADIO.md](src/app/HEALTH-RADIO.md): the health task (analog inputs to the log, task check-ins, IWDG1 through Idle sleep) and the SelfTest frame sent at start-up.
