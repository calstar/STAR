#!/usr/bin/env python3
"""SD NAND (U10) bench tests over the board's USB port. See README.md.

  python3 sdnand_autotest.py status                 card state and diagnostics
  python3 sdnand_autotest.py watch [seconds]        timeline, twice a second
  python3 sdnand_autotest.py dump OUT.bin           every log block + SHA-256
  python3 sdnand_autotest.py compare A.bin B.bin    byte-for-byte
  python3 sdnand_autotest.py cardtest [n]           LOG_TEST n times (scratch gap)
  python3 sdnand_autotest.py selftest [n]           SELF_TEST n times
  python3 sdnand_autotest.py wipe --yes             erase the SD NAND log only
  python3 sdnand_autotest.py record [--saleae]      bench recording run (below)

`record` builds two images from this checkout: the bench build with its 10 s
recording test on (arms 5 s after boot, records 10 s; no code in the firmware
drives a pyro output) and the normal flight build. It flashes the bench build,
watches the recording, downloads the SD NAND, then flashes the flight build
back so the board does not record again at its next power-up. --saleae also
captures the SPI bus from the bench build's boot through arming (Logic 2 with
its automation server on, port 10430).

Needs pyserial (PlatformIO's Python has it); --saleae also needs
logic2-automation. Protocol: Test-GUI/FlightComputer-GUI/PROTOCOL.md.
"""

import glob
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import threading
import time

import serial

HERE = os.path.dirname(os.path.abspath(__file__))
FW = os.path.dirname(HERE)  # firmware/Flight_Computer
NAND_BLOCKS = 249856  # ZDSD01GLGEAG capacity: how the SD NAND is told apart
WIPE_MAGIC = 0x45504957  # "WIPE"
ACKS = ("OK BAD_FRAME UNKNOWN_TYPE BAD_VALUE WRONG_STATE BUSY FLASH_ERROR "
        "STORAGE_ERROR NOT_IMPLEMENTED BAD_MAGIC RADIO_ERROR").split()


# ---- framing: COBS(type seq payload crc16) 0x00 --------------------------

def crc16(b):
    c = 0xFFFF
    for x in b:
        c ^= x << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c


def cobs_enc(d):
    out, blk = bytearray(), bytearray()
    for x in d:
        if x == 0:
            out += bytes([len(blk) + 1]) + blk
            blk = bytearray()
        else:
            blk.append(x)
            if len(blk) == 254:
                out += b"\xff" + blk
                blk = bytearray()
    return bytes(out + bytes([len(blk) + 1]) + blk)


def cobs_dec(e):
    out, i = bytearray(), 0
    while i < len(e):
        n = e[i]
        if n == 0 or i + n > len(e):
            return None
        out += e[i + 1:i + n]
        i += n
        if n < 0xFF and i < len(e):
            out.append(0)
    return bytes(out)


class Board:
    def __init__(self, port=None):
        self.port = port or find_port()
        self.s = serial.Serial(self.port, 115200, timeout=0.05)
        self.s.dtr = True  # the board talks only while DTR is set
        time.sleep(0.3)
        self.s.reset_input_buffer()
        self.buf = bytearray()
        self.seq = 0

    def close(self):
        self.s.close()

    def _frames(self, until):
        while time.time() < until:
            self.buf += self.s.read(4096)
            while b"\x00" in self.buf:
                raw, _, rest = bytes(self.buf).partition(b"\x00")
                self.buf = bytearray(rest)
                d = cobs_dec(raw) if raw else None
                if d and len(d) >= 4 and crc16(d[:-2]) == struct.unpack("<H", d[-2:])[0]:
                    yield d[0], d[1], d[2:-2]

    def request(self, t, payload=b"", timeout=2.0, want=None):
        """(replies for this seq, VALUE rows seen meanwhile)."""
        self.seq = self.seq % 255 + 1
        d = bytes([t, self.seq]) + payload
        self.s.write(cobs_enc(d + struct.pack("<H", crc16(d))) + b"\x00")
        got, values = [], []
        for ft, fseq, p in self._frames(time.time() + timeout):
            if ft == 0x83:
                values.append(p)
            elif fseq == self.seq and ft != 0xB1:
                got.append((ft, p))
                if ft == 0x7F or (want is not None and ft == want):
                    break
        return got, values

    def ack(self, t, payload=b"", timeout=2.0):
        for ft, p in self.request(t, payload, timeout)[0]:
            if ft == 0x7F:
                return p[1], struct.unpack("<H", p[2:4])[0]
        return None, None

    def info(self):
        for ft, p in self.request(0x01, want=0x81)[0]:
            if ft == 0x81:
                up = struct.unpack("<I", p[4:8])[0]
                git = p[20:36].split(b"\x00")[0].decode()
                return {"fw": git, "uptime_s": up / 1000}
        return {}

    def values(self, request=0x02, timeout=3.0):
        """All VALUE rows as {name: (number, shown)}."""
        rows = {}
        for p in self.request(request, timeout=timeout)[1]:
            _, _, ty, v = struct.unpack("<BBBI", p[:7])
            name, unit, labels = (p[7:].split(b"\x00") + [b""] * 3)[:3]
            if ty in (3, 4, 5):
                v = struct.unpack("<i", struct.pack("<I", v))[0]
            lab = labels.decode().split(",") if labels else []
            rows[name.decode()] = (v, lab[v] if lab and 0 <= v < len(lab) else str(v))
        return rows

    def select(self, card):
        r, _ = self.ack(0x26, bytes([card]))
        if r != 0:
            sys.exit(f"LOG_SELECT {card} failed ({r})")

    def log_info(self, timeout=10.0):
        got, _ = self.request(0x20, timeout=timeout, want=0xA0)
        for ft, p in got:
            if ft == 0xA0:
                k = ("disk", "epoch", "data_start", "capacity", "used", "sessions")
                return dict(zip(k, struct.unpack("<BIIIII", p[:21])))
            return {"error": ACKS[p[1]] if p[1] < len(ACKS) else p[1]}
        return {"error": "no reply"}

    def nand(self):
        """Select the SD NAND and prove it is the SD NAND (capacity)."""
        self.select(1)
        i = self.log_info()
        if i.get("capacity") != NAND_BLOCKS:
            self.select(0)
            sys.exit(f"the selected card is not the SD NAND: {i}")
        return i

    def sessions(self):
        got, _ = self.request(0x21, struct.pack("<H", 0), timeout=10.0, want=0xA1)
        for ft, p in got:
            if ft == 0xA1:
                n = p[2]
                k = ("session", "first_block", "blocks", "duration_ms", "utc")
                return [dict(zip(k, struct.unpack("<IIIII", p[3 + 20 * i:23 + 20 * i])))
                        for i in range(n)]
        return []

    def read_blocks(self, count):
        data = {}
        got, _ = self.request(0x22, struct.pack("<II", 0, count),
                              timeout=10.0 + count * 0.01)
        for ft, p in got:
            if ft == 0xA2:
                data[struct.unpack("<I", p[:4])[0]] = p[4:516]
        if sorted(data) != list(range(count)):
            sys.exit(f"LOG_READ returned {len(data)}/{count} blocks")
        return b"".join(data[k] for k in range(count))


def find_port():
    ports = sorted(glob.glob("/dev/cu.usbmodem*")) or sorted(glob.glob("/dev/ttyACM*"))
    if not ports:
        sys.exit("no flight computer on USB")
    return ports[0]


def wait_for_port(port, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if os.path.exists(port):
            return True
        time.sleep(0.2)
    return False


# ---- commands --------------------------------------------------------------

NAND_ROWS = ("nand", "nand_blocks_used", "nand_chunks_written", "nand_dropped",
             "nand_write_errors", "nand_starts", "nand_start_diag",
             "nand_io_diag", "nand_csd_retries", "nand_data_fails",
             "self_test_nand", "prof_nand_us")


def cmd_status(b):
    print(b.info())
    v = b.values()
    for k in ("state",) + NAND_ROWS:
        if k in v:
            n, shown = v[k]
            print(f"  {k:22s} {shown}" + (f"  ({n:#010x})" if "diag" in k else ""))
    i = b.nand()
    print("  SD NAND log:", i)
    b.select(0)


def watch(b, seconds, stop_after_uptime=None, out=sys.stdout):
    """Timeline rows; returns them as dicts."""
    rows = []
    print("   t(s) state      nand       chunks dropped starts start_diag  "
          "io_diag    emmc_drop  nand_us/s", file=out)
    end = time.time() + seconds
    while time.time() < end:
        v = b.values(timeout=1.5)
        if "uptime" not in v:
            continue
        r = {k: v[k][0] for k in v}
        r["state_name"], r["nand_name"] = v["state"][1], v["nand"][1]
        rows.append(r)
        print(f"{r['uptime'] / 1000:7.1f} {r['state_name']:10s} {r['nand_name']:10s} "
              f"{r['nand_chunks_written']:6d} {r['nand_dropped']:7d} {r['nand_starts']:6d} "
              f"{r['nand_start_diag']:#010x} {r['nand_io_diag']:#010x} {r['emmc_dropped']:9d} {r['prof_nand_us']:10d}",
              file=out, flush=True)
        if stop_after_uptime and r["uptime"] > stop_after_uptime:
            break
        time.sleep(0.4)
    return rows


def cmd_dump(b, path):
    i = b.nand()
    blob = b.read_blocks(i["used"]) if i["used"] else b""
    for s in b.sessions():
        print("  session", s)
    b.select(0)
    with open(path, "wb") as f:
        f.write(blob)
    digest = hashlib.sha256(blob).hexdigest()
    print(f"{i['used']} blocks, {len(blob)} bytes, sha256 {digest} -> {path}")
    return digest


def cmd_compare(a, c):
    x, y = open(a, "rb").read(), open(c, "rb").read()
    if x == y:
        print(f"IDENTICAL: {len(x)} bytes")
        return True
    diff = next((i for i in range(min(len(x), len(y))) if x[i] != y[i]), None)
    print(f"DIFFERENT: {len(x)} vs {len(y)} bytes, first difference at byte "
          f"{diff} (block {diff // 512 if diff is not None else '-'})")
    return False


def cmd_cardtest(b, n):
    b.nand()
    for k in range(n):
        got, _ = b.request(0x25, struct.pack("<I", 0x5EED0000 + k), timeout=15.0, want=0xA3)
        for ft, p in got:
            if ft == 0xA3:
                st, lba, blocks, bad, first, ms = struct.unpack("<BIHHHI", p[:15])
                print(f"LOG_TEST {k + 1}: status {st}, {blocks} blocks, {bad} bad, "
                      f"{ms} ms ({blocks * 512 / 1024 / (ms / 1000):.0f} kB/s write+read)")
            else:
                print("LOG_TEST", ACKS[p[1]])
    b.select(0)


def cmd_selftest(b, n):
    for k in range(n):
        v = b.values(request=0x04, timeout=8.0)
        print(f"SELF_TEST {k + 1}: nand {v.get('self_test_nand', ('', '?'))[1]}, "
              f"emmc {v.get('self_test_emmc', ('', '?'))[1]}")
    i = b.nand()
    print("  SD NAND log after:", i)
    b.select(0)


def cmd_wipe(b):
    before = b.nand()
    print("SD NAND before:", before)
    r, d = b.ack(0x24, struct.pack("<I", WIPE_MAGIC), timeout=60.0)
    print("WIPE:", ACKS[r] if r is not None else "no reply", d)
    print("SD NAND after:", b.log_info())
    b.select(0)
    print("eMMC (untouched):", b.log_info())


# ---- record: bench recording run -------------------------------------------

def build(env, flags=""):
    e = dict(os.environ)
    if flags:
        e["PLATFORMIO_BUILD_FLAGS"] = flags
    subprocess.run(["pio", "run", "-e", env], cwd=FW, env=e, check=True,
                   stdout=subprocess.DEVNULL)
    # PlatformIO clears the other envs' folders: copy the image out now.
    dst = os.path.join(HERE, "out", f"{env}{'-rec' if flags else ''}.bin")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy(os.path.join(FW, ".pio", "build", env, "firmware.bin"), dst)
    return dst


def flash(image, port):
    subprocess.run([sys.executable, os.path.join(FW, "scripts", "usb_upload.py"),
                    image, port], check=True, stdout=subprocess.DEVNULL)
    time.sleep(1.0)
    if not wait_for_port(port):
        sys.exit("the board did not come back on USB after flashing")


def cmd_record(saleae):
    port = find_port()
    out = os.path.join(HERE, "out")
    print("building the bench recording image and the flight image ...")
    bench = build("bench", "-DBENCH_GPS_ONLY=0")
    flight = build("usb")
    cap = None
    if saleae:
        import sdnand_saleae
        cap = threading.Thread(target=sdnand_saleae.capture,
                               args=(22.0, os.path.join(out, "boot")))
        cap.start()
        time.sleep(2.0)  # Logic 2 needs a moment before the boot starts
    print("flashing the bench build: arms 5 s after boot for 10 s ...")
    rows, digest = [], None
    try:
        flash(bench, port)
        b = Board(port)
        rows = watch(b, 40, stop_after_uptime=24000)
        if cap:
            cap.join()
        v = b.values()
        if v.get("nand", (0, ""))[1] in ("MOUNTED", "FULL"):
            digest = cmd_dump(b, os.path.join(out, "nand_after_record.bin"))
        else:
            print(f"SD NAND is {v.get('nand', ('', '?'))[1]}: nothing to download")
        b.close()
    finally:
        # Always: the bench image records again at every power-up.
        print("flashing the flight build back ...")
        flash(flight, port)
    time.sleep(6.0)
    b = Board(port)
    v = b.values()
    print(f"flight build up: state {v['state'][1]}, nand {v['nand'][1]}, "
          f"starts {v['nand_starts'][0]}")
    b.close()
    summarize(rows, digest)


def summarize(rows, digest):
    arm = next((r for r in rows if r["state_name"] == "ARMED"), None)
    mounted = next((r for r in rows if r["nand_name"] == "MOUNTED"), None)
    last = rows[-1] if rows else {}
    print("\nSUMMARY")
    if mounted:
        print(f"  SD NAND mounted by   {mounted['uptime'] / 1000:.1f} s after boot")
    if arm:
        print(f"  armed at             {arm['uptime'] / 1000:.1f} s after boot")
        print(f"  mounted before arm   {bool(mounted and mounted['uptime'] <= arm['uptime'])}")
    print(f"  chunks written       {last.get('nand_chunks_written')}")
    print(f"  records dropped      {last.get('nand_dropped')} (eMMC {last.get('emmc_dropped')})")
    print(f"  start-ups            {last.get('nand_starts')}")
    print(f"  SD NAND sha256       {digest}")


def main():
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        return
    c = a[0]
    if c == "compare":
        sys.exit(0 if cmd_compare(a[1], a[2]) else 1)
    if c == "record":
        cmd_record("--saleae" in a)
        return
    b = Board()
    try:
        if c == "status":
            cmd_status(b)
        elif c == "watch":
            watch(b, float(a[1]) if len(a) > 1 else 30)
        elif c == "dump":
            cmd_dump(b, a[1])
        elif c == "cardtest":
            cmd_cardtest(b, int(a[1]) if len(a) > 1 else 3)
        elif c == "selftest":
            cmd_selftest(b, int(a[1]) if len(a) > 1 else 3)
        elif c == "wipe":
            if "--yes" not in a:
                sys.exit("wipe erases every SD NAND session: add --yes")
            cmd_wipe(b)
        else:
            sys.exit(f"unknown command {c}")
    finally:
        b.close()


if __name__ == "__main__":
    main()
