#!/usr/bin/env python3
"""Capture and decode the SD NAND's SPI bus with a Saleae (Logic 2).

  python3 sdnand_saleae.py capture [seconds] [out_prefix]   record now, decode
  python3 sdnand_saleae.py decode out/boot_spi.csv          decode an export

Wiring: the NAND_SPI/UART TC2030 test points (schematic p.1). Channel 0
NAND_CLK, 1 NAND_CS, 2 NAND_MOSI, 3 NAND_MISO, and Saleae GND to a board
ground (P1 pin 3, 5 or 9): that footprint has no GND pin. Logic 2 must be
open with Settings > Automation > scripting socket server on (port 10430).
Never put an SWD probe on these test points (it loads NAND_CLK).

The decode lists each SD command the MCU sent (CMD0, CMD8, ACMD41, ...)
with the card's R1 reply, and the data-speed traffic as a count.
"""

import csv
import os
import sys

CLK, CS, MOSI, MISO = 0, 1, 2, 3
RATES = (100_000_000, 50_000_000, 25_000_000)  # 8 MHz SCK needs >= 4x
NAMES = {0: "CMD0 GO_IDLE", 8: "CMD8 IF_COND", 9: "CMD9 CSD", 10: "CMD10 CID",
         12: "CMD12 STOP", 13: "CMD13 STATUS", 16: "CMD16 BLOCKLEN",
         17: "CMD17 READ", 18: "CMD18 READ_MULTI", 24: "CMD24 WRITE",
         25: "CMD25 WRITE_MULTI", 41: "ACMD41 OP_COND", 55: "CMD55 APP",
         58: "CMD58 OCR", 59: "CMD59 CRC"}


def capture(seconds=10.0, prefix="out/capture"):
    from saleae import automation

    os.makedirs(os.path.dirname(os.path.abspath(prefix)), exist_ok=True)
    with automation.Manager.connect(port=10430) as manager:
        last = None
        for rate in RATES:
            try:
                dev = automation.LogicDeviceConfiguration(
                    enabled_digital_channels=[CLK, CS, MOSI, MISO],
                    digital_sample_rate=rate)
                cfg = automation.CaptureConfiguration(
                    capture_mode=automation.TimedCaptureMode(duration_seconds=seconds))
                cap = manager.start_capture(device_configuration=dev,
                                            capture_configuration=cfg)
                break
            except Exception as e:  # rate not offered by this Logic model
                last = e
        else:
            raise SystemExit(f"Saleae capture failed: {last}")
        print(f"Saleae: capturing {seconds:.0f} s at {rate / 1e6:.0f} MS/s",
              flush=True)
        with cap:
            cap.wait()
            spi = cap.add_analyzer("SPI", label="NAND", settings={
                "MISO": MISO, "Clock": CLK, "Enable": CS, "MOSI": MOSI,
                "Bits per Transfer": "8 Bits per Transfer (Standard)",
                "Clock State": "Clock is Low when inactive (CPOL = 0)",
                "Clock Phase": "Data is Valid on Clock Leading Edge (CPHA = 0)",
                "Enable Line": "Enable line is Active Low (Standard)",
                "Significant Bit": "Most Significant Bit First (Standard)",
            })
            table = os.path.abspath(prefix + "_spi.csv")
            cap.export_data_table(filepath=table, analyzers=[
                automation.DataTableExportConfiguration(
                    spi, automation.RadixType.HEXADECIMAL)])
            cap.save_capture(filepath=os.path.abspath(prefix + ".sal"))
    print(f"Saleae: saved {prefix}.sal and {table}")
    decode(table)


def _byte(s):
    s = (s or "").strip()
    return int(s, 16) if s.lower().startswith("0x") else (int(s) if s else None)


def decode(table):
    rows = list(csv.DictReader(open(table, newline="")))
    if not rows:
        print("decode: no SPI traffic captured (check the clips and GND)")
        return
    key = {k.lower(): k for k in rows[0]}
    t_k, ty_k = key.get("start_time"), key.get("type")
    mosi_k, miso_k = key.get("mosi"), key.get("miso")
    # Group bytes into CS-low transactions.
    tx, cur = [], None
    for r in rows:
        ty = (r.get(ty_k) or "").lower()
        if ty == "enable":
            cur = {"t": float(r[t_k]), "mosi": [], "miso": []}
        elif ty == "disable":
            if cur:
                tx.append(cur)
            cur = None
        elif ty == "result" and cur is not None:
            cur["mosi"].append(_byte(r.get(mosi_k)))
            cur["miso"].append(_byte(r.get(miso_k)))
    if cur:
        tx.append(cur)
    print(f"decode: {len(tx)} CS-low transactions")
    shown, quiet = 0, 0
    for t in tx:
        m, s = t["mosi"], t["miso"]
        i = next((k for k, b in enumerate(m)
                  if b is not None and b & 0xC0 == 0x40 and k + 5 < len(m)), None)
        if i is None:
            quiet += 1
            continue
        cmd = m[i] & 0x3F
        arg = int.from_bytes(bytes(x or 0 for x in m[i + 1:i + 5]), "big")
        r1 = next((x for x in s[i + 6:] if x is not None and not x & 0x80), None)
        if cmd in (17, 18, 24, 25, 13) and shown > 40:
            quiet += 1
            continue
        shown += 1
        print(f"  {t['t']:9.4f} s  {NAMES.get(cmd, f'CMD{cmd}'):18s} arg {arg:#010x}  "
              f"R1 {'none (MISO high)' if r1 is None else f'{r1:#04x}'}")
    if quiet:
        print(f"  ... plus {quiet} other transactions (data blocks, polls)")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "decode":
        decode(a[1])
    else:
        capture(float(a[1]) if len(a) > 1 else 10.0,
                a[2] if len(a) > 2 else "out/capture")
