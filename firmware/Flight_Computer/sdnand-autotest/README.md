# SD NAND auto-test

Bench tests for the backup flight log on the SD NAND (U10, Zetta
ZDSD01GLGEAG, SPI4), run from a Mac over the board's USB-C port. No ST-Link
needed. Protocol: `Test-GUI/FlightComputer-GUI/PROTOCOL.md`.

## What the firmware does now (`src/board/nand_stm32.c`)

1. **Mount at power-up.** The SD NAND writer mounts the card at power-up
   (read-only, never formats; 3 tries), so it is ready in Idle before Arm.
   Before, it mounted at the first chunk after Arm, and a slow or failed
   first start-up cost the flight: on 2026-12-22 the first start-up after a
   wipe failed, the retry came after the 5-chunk queue had filled, and only
   the first 1.97 s of a 10 s recording were kept (11 548 records dropped).
   A card with no log volume is formatted at the first chunk after Arm.
2. **Finish a block the card has started.** Once the 0xFE data token has
   arrived, the rest of the block gets a fresh second. The writer is low
   priority; at boot it was paused 572 ms after 61 of 515 bytes (Saleae), the
   read timed out, and the half-sent block stayed queued in the card.
3. **Drain before every start-up and CSD retry.** 520 bytes of 0xFF with CS
   low clock out anything the card was still sending. Without it, CMD0's and
   CMD8's "replies" were the old block's bytes (0x00, 0x10, 0x53 ...), every
   restart failed, and the log went to FAULT. A reset of the MCU does not
   reset the card, so this carried over into the next boot.
4. **Read budget 1 s** (was 100 ms): reads only run at mount and for USB
   read-back.

Bench results (bench image, arms 5 s after boot): before the fixes the
power-up mount failed in 2 of 3 runs (one FAULT, nothing recorded); with all
of them, 4 runs in a row mounted on the first start-up 3.1 s after boot, 21
chunks, 0 records dropped. The flight image mounted on the first start-up at
every power-up.

`self_test_nand` is the **boot** result (the live self-test does not probe
the SD NAND). A TIMEOUT there while the log reads fine means the board booted
with something loading the bus (see the warning at the end).

## Commands

```
python3 sdnand_autotest.py status              card state and diagnostics
python3 sdnand_autotest.py watch 30            timeline, twice a second
python3 sdnand_autotest.py dump a.bin          every SD NAND log block + SHA-256
python3 sdnand_autotest.py compare a.bin b.bin byte-for-byte
python3 sdnand_autotest.py cardtest 3          write/read 32 scratch blocks (no flight data)
python3 sdnand_autotest.py selftest 3          SELF_TEST, then check the log still reads
python3 sdnand_autotest.py wipe --yes          erase the SD NAND log (never the eMMC)
python3 sdnand_autotest.py record [--saleae]   bench recording run, see below
```

Every command that touches a log first selects the SD NAND and checks its
capacity (249 856 blocks), so it cannot act on the eMMC by mistake.

**record** builds the bench image with its 10 s recording test on
(`-DBENCH_GPS_ONLY=0`: arms 5 s after boot, records 10 s, back to Self-test;
no code in the firmware drives a pyro output) and the normal flight image.
It flashes the bench image over USB, prints the timeline, downloads the SD
NAND, then flashes the flight image back so the next power-up does not
record. It adds one session to each card. Images land in `out/`.

**Power-loss check:** `dump before.bin`, cut all power (USB and battery),
power up, `dump after.bin`, `compare before.bin after.bin`.

## Saleae

Clip the Logic to the NAND_SPI/UART TC2030 test points (schematic p.1):
channel 0 NAND_CLK, 1 NAND_CS, 2 NAND_MOSI, 3 NAND_MISO, and **Saleae GND
to a board ground** (P1 pin 3, 5 or 9; the test-point footprint has no GND).
In Logic 2: Settings > Automation > enable the scripting socket server
(port 10430). `pip install logic2-automation`.

`record --saleae` captures from the bench image's boot through Arm and
prints every SD command with the card's R1 reply. `sdnand_saleae.py capture
10` records whatever happens in the next 10 s.

**Never put an SWD probe on the TC2030 test points.** They are bus test
points, not debug ports: a TC2030 SWD cable puts the probe's VTref on
NAND_CLK and SWDIO/nRESET on CS/MOSI, and the card stops answering (CMD0
R1 0xFF, 2026-12-22). Debug through P1, the 10-pin header.
