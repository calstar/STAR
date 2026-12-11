# Ground station: Heltec WiFi LoRa 32 V4

The field receiver for the flight computer's radio. There are two identical boards, each
on its own USB port of the laptop running FlightComputer-GUI:

| station | antenna | what it does |
|---|---|---|
| **yagi** | directional, pointed at the rocket | receives, and sends Arm / Un-arm |
| **monopole** | omni, next to the yagi | receives: coverage when the yagi is off-target |

The GUI merges what both hear by the radio frame's sequence number. Either board works
alone, Arm included. With both connected, the GUI sends Arm and Un-arm through the yagi only.

Each board speaks the flight computer's USB protocol as a receiver
(`Test-GUI/FlightComputer-GUI/PROTOCOL.md` §8.1). It also compiles the flight
computer's frame, config and SX1262 code from `../Flight_Computer/src`, not a copy.
Settings, checks and modulation therefore cannot drift between the rocket and the ground.

## Build, flash, test

```bash
pio run -e heltec_v4 -t upload      # build and flash over the board's USB-C
cmake -S tests -B build && cmake --build build && ctest --test-dir build   # laptop tests
```

CI runs both (`.github/workflows/firmware-ci.yml`: the image goes through the
reproducibility gate, and the core is tested with sanitizers).

## Layout

| file | what |
|---|---|
| `src/ground_core.*` | all the logic, with no Arduino in it: USB commands, config, value rows, arming. `tests/test_core.cpp` drives it on a laptop with a fake radio and host |
| `src/main.cpp` | the board: SPI, the SX1262's pins, the RF front end, NVS, battery, button, LED |
| `src/heltec_v4.h` | pin map |
| `scripts/shared_sources.py` | compiles the flight computer's sources into this image (the same list as `tests/CMakeLists.txt`) |

## Using it

- **Which station a board is:** a setting, not something the board can sense. Nothing on
  the board knows what is screwed into its antenna port. A new board starts as the
  monopole. Hold PRG for 3 s to toggle. The LED then blinks once
  for the monopole and twice for the yagi. The app can also set it (STATION_SET). The
  choice is kept in flash and reported in INFO (`heltec yagi`) and in the `antenna`
  value row.
- **Radio settings:** the Config tab, as for the flight computer. The board refuses any
  role but RECEIVER. The rocket and both stations must use the same frequency, SF,
  bandwidth, CR and sync word.
- **LED:** flashes for every frame heard.
- **Arm power:** constant at the SX1262's lowest setting, -9 dBm (`kArmPowerDbm`).
  That is about +4 dBm at the antenna on a V4.3 and about -9 dBm on a V4.2. The rocket
  is a few hundred feet away when armed, and full power into a yagi would put about
  +10 dBm into the other station's front end next to it.

## Hardware assumptions to check on the bench

The pin map and front-end control come from Heltec's V4 schematic and Meshtastic's
`heltec_v4` variant. **Neither has been run on our boards yet.**

- **Front end:** V4.2 boards carry a GC1109 and V4.3 boards a KCT8103L. `fem_start()`
  powers the front end (GPIO7), reads GPIO2 (CSD) and takes HIGH as a KCT8103L. On the
  KCT8103L, CTX (GPIO5) is driven LOW for receive through the LNA and HIGH while
  sending. On the GC1109, CPS (GPIO46) stays LOW (PA bypass), so arming never uses its
  PA. **Check:** on boot, which part is detected, and that a V4.3 hears a fixed nearby
  source noticeably stronger with CTX LOW than with it HIGH (the LNA is in circuit).
- **TCXO and RF switch:** DIO3 drives a 1.8 V TCXO and DIO2 the RF switch, as on the
  flight computer's Wio module (`sx1262_setup.cpp`).
- **Battery:** ADC1 behind GPIO37's enable, scaled 4.9 × 1.045. It reads 0 when no cell
  is fitted.

## Station identification

The link is on the 33 cm amateur band. 47 CFR 97.119 asks a station to send its
callsign at the end of a communication and at least every 10 minutes during one. No
frame carries one yet: not the yagi's Arm / Un-arm, and not the rocket's telemetry.
Settle this before either transmits in the field.
