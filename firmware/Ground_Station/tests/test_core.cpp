// The ground station's core against a fake radio and board: what the GUI
// sends over USB, what the radio hears, what goes on the air.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <vector>

#include "arm_gate.h"
#include "frame.h"
#include "ground_core.h"
#include "status_report.h"

using namespace ground;
using radio_link::FrameType;
using radio_link::LoraConfig;
using radio_link::RadioStatus;
using radio_link::SetupStep;

#define CHECK(c)                                                           \
    do {                                                                   \
        if (!(c)) {                                                        \
            fprintf(stderr, "%s:%d: CHECK(%s)\n", __FILE__, __LINE__, #c); \
            exit(1);                                                       \
        }                                                                  \
    } while (0)

struct Sent {
    std::vector<uint8_t> bytes;
    uint16_t preamble;
};

struct FakeRadio : Radio {
    std::vector<LoraConfig> configs;
    std::vector<Sent> sent;
    RadioStatus result = RadioStatus::Ok;
    SetupStep configure(const LoraConfig& cfg) override {
        configs.push_back(cfg);
        return SetupStep::Ok;
    }
    RadioStatus send(const uint8_t* b, uint8_t n, uint16_t preamble) override {
        sent.push_back({std::vector<uint8_t>(b, b + n), preamble});
        return result;
    }
    uint16_t device_errors() override {
        return 0;
    }
    // SCAN: each read takes 1 ms of *clock*; loud_hz is a busy channel.
    uint32_t* clock = nullptr;
    uint32_t loud_hz = 0;
    int listens = 0;
    bool listen(Heard& out) override {
        listens++;
        if (clock) {
            ++*clock;
        }
        const bool loud = configs.back().freq_hz == loud_hz;
        // The busy one: quiet floor with a packet every 4th read.
        out.rssi_x2 = loud && listens % 4 == 0 ? -120 : -230;
        out.packets = loud ? 2 : 0;
        return true;
    }
};

struct FakeHost : Host {
    std::vector<uint8_t> out;
    uint32_t now = 1000;
    int config_saves = 0, antenna_saves = 0, reboots = 0;
    fc_config_t saved{};
    Antenna antenna = Antenna::Monopole;
    void write(const uint8_t* b, size_t n) override {
        out.insert(out.end(), b, b + n);
    }
    uint32_t now_ms() override {
        return now;
    }
    bool save_config(const fc_config_t& c) override {
        saved = c;
        return ++config_saves > 0;
    }
    bool save_antenna(Antenna a) override {
        antenna = a;
        return ++antenna_saves > 0;
    }
    uint16_t seq_saved = 0;
    int seq_saves = 0;
    bool save_seq(uint16_t next) override {
        seq_saved = next;
        seq_saves++;
        return true;
    }
    uint8_t front_end() override {
        return kFemKct8103l;
    }
    uint16_t battery_mv() override {
        return 0;
    }
    void reboot() override {
        reboots++;
    }
    void unique_id(uint8_t o[12]) override {
        memset(o, 0xAB, 12);
    }
};

// One USB frame the board sent: type, seq, payload.
struct Out {
    uint8_t type, seq;
    std::vector<uint8_t> p;
};

static std::vector<Out> drain(FakeHost& h) {
    std::vector<Out> frames;
    std::vector<uint8_t> cur;
    for (uint8_t c : h.out) {
        if (c != 0) {
            cur.push_back(c);
            continue;
        }
        const int n = usb_frame_decode(cur.data(), cur.size());
        CHECK(n >= 0);
        frames.push_back(
            {cur[0], cur[1],
             std::vector<uint8_t>(cur.begin() + 2, cur.begin() + 2 + n)});
        cur.clear();
    }
    h.out.clear();
    return frames;
}

static void request(Core& core, uint8_t type, uint8_t seq,
                    const uint8_t* p = nullptr, uint16_t n = 0) {
    uint8_t wire[USB_FRAME_WIRE_MAX];
    static const uint8_t none[1] = {0};  // usb_frame_encode memcpys from p
    const size_t len = usb_frame_encode(type, seq, p ? p : none, n, wire);
    CHECK(len > 0);
    core.on_usb(wire, len);
}

// The ACK for (type, seq): result and detail.
static void expect_ack(const std::vector<Out>& f, uint8_t type, uint8_t seq,
                       uint8_t result, uint16_t detail) {
    for (const Out& o : f) {
        if (o.type == kAck && o.seq == seq && o.p[0] == type) {
            CHECK(o.p[1] == result);
            CHECK((o.p[2] | o.p[3] << 8) == detail);
            return;
        }
    }
    CHECK(!"no ACK");
}

static std::vector<uint8_t> blob(const fc_config_t& c) {
    std::vector<uint8_t> b(FC_CONFIG_SIZE);
    fc_config_pack(&c, b.data());
    return b;
}

static void test_starts_on_defaults_at_arm_power() {
    FakeRadio r;
    FakeHost h;
    Core core(r, h);
    core.begin(nullptr, Antenna::Monopole);
    CHECK(r.configs.size() == 1);
    const LoraConfig& l = r.configs[0];
    CHECK(l.freq_hz == 915000000u && l.sf == 9 && l.bw == 0x06 && l.cr == 1);
    CHECK(l.preamble == 8 && l.sync_word == 0x1424);
    CHECK(l.power_dbm == kArmPowerDbm && kArmPowerDbm == -9);

    // Saved settings are run; ones the checks refuse are not: defaults instead.
    fc_config_t saved = fc_config_defaults();
    saved.radio_sf = 8;
    FakeRadio r2;
    Core core2(r2, h);
    core2.begin(&saved, Antenna::Monopole);
    CHECK(r2.configs[0].sf == 8);
    saved.radio_sf = 5;
    FakeRadio r3;
    Core core3(r3, h);
    core3.begin(&saved, Antenna::Monopole);
    CHECK(r3.configs[0].sf == 9);
}

static void test_hello_names_the_station() {
    FakeRadio r;
    FakeHost h;
    Core core(r, h);
    core.begin(nullptr, Antenna::Yagi);
    request(core, kHello, 7);
    auto f = drain(h);
    CHECK(f.size() == 1 && f[0].type == kInfo && f[0].seq == 7 &&
          f[0].p.size() == 40);
    CHECK(f[0].p[0] == 1 && f[0].p[1] == FC_CONFIG_VERSION &&
          f[0].p[2] == FC_CONFIG_SIZE);
    CHECK(f[0].p[8] == 0xAB && f[0].p[19] == 0xAB);
    CHECK(memcmp(f[0].p.data() + 20, "heltec yagi\0\0\0\0\0", 16) == 0);
    // The longer name too, and build_unix (p[36..39]) left at 0.
    Core mono(r, h);
    mono.begin(nullptr, Antenna::Monopole);
    request(mono, kHello, 8);
    f = drain(h);
    CHECK(memcmp(f[0].p.data() + 20, "heltec monopole\0", 16) == 0);
    CHECK(f[0].p[36] == 0 && f[0].p[37] == 0 && f[0].p[38] == 0 &&
          f[0].p[39] == 0);
}

static void test_heard_frames_go_to_usb_as_radio_rx() {
    FakeRadio r;
    FakeHost h;
    Core core(r, h);
    core.begin(nullptr, Antenna::Monopole);
    telemetry_t t{};
    t.state = 2;
    t.uptime_ms = 4321;
    t.lat_e7 = 374000000;
    uint8_t tel[TELEMETRY_LEN];
    telemetry_pack(&t, tel);
    uint8_t air[radio_link::kFrameMaxLen];
    size_t n = 0;
    CHECK(radio_link::encode_frame(FrameType::Telemetry, 0xBEEF, tel,
                                   sizeof tel, air, sizeof air,
                                   n) == radio_link::FrameStatus::Ok);
    core.on_packet(air, (uint8_t)n, -181, -22);  // -90.5 dBm, -5.5 dB
    auto f = drain(h);
    CHECK(f.size() == 1 && f[0].type == kRadioRx && f[0].seq == 0);
    const std::vector<uint8_t>& p = f[0].p;
    CHECK(p.size() == 8 + TELEMETRY_LEN);
    CHECK(p[0] == 0x21 && p[1] == 0xEF && p[2] == 0xBE);
    CHECK((int16_t)(p[3] | p[4] << 8) == -181 &&
          (int16_t)(p[5] | p[6] << 8) == -22);
    CHECK(p[7] == TELEMETRY_LEN &&
          memcmp(p.data() + 8, tel, TELEMETRY_LEN) == 0);
    CHECK(core.counters().frames_heard == 1);

    // One flipped bit: frame.h's CRC fails, nothing goes to the laptop.
    air[6] ^= 0x10;
    core.on_packet(air, (uint8_t)n, -181, -22);
    CHECK(drain(h).empty() && core.counters().frames_bad == 1);
    core.on_crc_error();
    CHECK(core.counters().crc_errors == 1);
}

static void test_config_is_checked_applied_and_saved() {
    FakeRadio r;
    FakeHost h;
    Core core(r, h);
    core.begin(nullptr, Antenna::Monopole);

    // Too slow for 10 Hz telemetry: the flight computer's own rule, field 10.
    fc_config_t slow = fc_config_defaults();
    slow.radio_sf = 9;
    slow.radio_bw_hz = 125000;
    auto b = blob(slow);
    request(core, kConfigSet, 1, b.data(), (uint16_t)b.size());
    expect_ack(drain(h), kConfigSet, 1, kBadValue, 10);
    CHECK(r.configs.size() == 1);

    // A new frequency: the radio starts again with it, still at arm power.
    fc_config_t c = fc_config_defaults();
    c.radio_freq_hz = 903500000;
    b = blob(c);
    request(core, kConfigSet, 3, b.data(), (uint16_t)b.size());
    expect_ack(drain(h), kConfigSet, 3, kOk, 0);
    CHECK(r.configs.size() == 2 && r.configs[1].freq_hz == 903500000u);
    CHECK(r.configs[1].power_dbm == kArmPowerDbm);

    // A field the radio does not use: no restart.
    c.imu_accel_fs_g = 8;
    b = blob(c);
    request(core, kConfigSet, 4, b.data(), (uint16_t)b.size());
    expect_ack(drain(h), kConfigSet, 4, kOk, 0);
    CHECK(r.configs.size() == 2);

    // Nothing saved yet: slot 1 is empty.
    const uint8_t slot1 = 1;
    request(core, kConfigGet, 5, &slot1, 1);
    expect_ack(drain(h), kConfigGet, 5, kFlashError, 0);
    request(core, kConfigSave, 6);
    expect_ack(drain(h), kConfigSave, 6, kOk, 0);
    CHECK(h.config_saves == 1 && h.saved.radio_freq_hz == 903500000u);
    request(core, kConfigGet, 7, &slot1, 1);
    auto f = drain(h);
    CHECK(f.size() == 1 && f[0].type == kConfig && f[0].p[0] == 1);
    fc_config_t back;
    CHECK(fc_config_unpack(f[0].p.data() + 1, FC_CONFIG_SIZE, &back));
    CHECK(fc_config_equal(&back, &c));
}

static void test_arms_with_the_wake_preamble() {
    FakeRadio r;
    FakeHost h;
    // Either station arms: a monopole on its own must be able to.
    Core mono(r, h);
    mono.begin(nullptr, Antenna::Monopole);
    request(mono, kRadioArm, 9);
    expect_ack(drain(h), kRadioArm, 9, kOk, 0);
    CHECK(r.sent.size() == 2);
    r.sent.clear();

    Core yagi(r, h);
    yagi.begin(nullptr, Antenna::Yagi);
    request(yagi, kRadioArm, 10);
    expect_ack(drain(h), kRadioArm, 10, kOk, 0);
    CHECK(r.sent.size() == 2);
    radio_link::Frame a, b;
    CHECK(radio_link::decode_frame(r.sent[0].bytes.data(),
                                   r.sent[0].bytes.size(),
                                   a) == radio_link::FrameStatus::Ok);
    CHECK(radio_link::decode_frame(r.sent[1].bytes.data(),
                                   r.sent[1].bytes.size(),
                                   b) == radio_link::FrameStatus::Ok);
    CHECK(a.type == FrameType::Arm && b.type == FrameType::Arm);
    CHECK(b.seq == (uint16_t)(a.seq + 1));  // the rocket's gate wants a pair
    CHECK(radio_link::get_u32(a.payload) == radio_link::kArmKey);
    CHECK(radio_link::get_u32(a.payload + 4) == ~radio_link::kArmKey);
    CHECK(a.payload[8] == radio_link::kTargetId);
    // ~1065 ms at SF9/500 kHz (the default): 1040 symbols of 1.024 ms.
    CHECK(r.sent[0].preamble == 1040 && r.sent[1].preamble == 1040);

    // Abort: the same pair, key and preamble. The rocket's own gate takes it.
    request(yagi, kRadioAbort, 11);
    expect_ack(drain(h), kRadioAbort, 11, kOk, 0);
    CHECK(r.sent.size() == 4);
    CHECK(r.sent[2].preamble == 1040 && r.sent[3].preamble == 1040);
    radio_link::ArmGate gate(radio_link::kTargetId);
    using radio_link::ArmAction;
    const ArmAction want[] = {ArmAction::Pending, ArmAction::Arm,
                              ArmAction::Pending, ArmAction::Abort};
    for (int i = 0; i < 4; ++i) {
        CHECK(radio_link::decode_frame(r.sent[i].bytes.data(),
                                       r.sent[i].bytes.size(),
                                       a) == radio_link::FrameStatus::Ok);
        CHECK(gate.on_frame(a, 1100u * i) == want[i]);
    }
    // The retired un-arm request is not an alias.
    request(yagi, 0x41, 13);
    expect_ack(drain(h), 0x41, 13, kNotImplemented, 0);
    CHECK(r.sent.size() == 4);

    // The radio fails: RADIO_ERROR with its status, and no second packet.
    r.result = RadioStatus::ErrTimeout;
    request(yagi, kRadioArm, 12);
    expect_ack(drain(h), kRadioArm, 12, kRadioError,
               (uint16_t)RadioStatus::ErrTimeout);
    CHECK(r.sent.size() == 5 && yagi.counters().send_errors == 1);
}

static void test_station_set_is_saved_and_named() {
    FakeRadio r;
    FakeHost h;
    Core core(r, h);
    core.begin(nullptr, Antenna::Monopole);
    const uint8_t bad = 2, yagi = 1;
    request(core, kStationSet, 1, &bad, 1);
    expect_ack(drain(h), kStationSet, 1, kBadValue, 2);
    request(core, kStationSet, 2, &yagi, 1);
    expect_ack(drain(h), kStationSet, 2, kOk, 0);
    CHECK(h.antenna == Antenna::Yagi && core.antenna() == Antenna::Yagi);
    request(core, kHello, 3);
    auto f = drain(h);
    CHECK(memcmp(f[0].p.data() + 20, "heltec yagi", 11) == 0);
}

static void test_value_table_once_a_second() {
    FakeRadio r;
    FakeHost h;
    Core core(r, h);
    core.begin(nullptr, Antenna::Yagi);
    core.tick();
    auto f = drain(h);
    CHECK(f.size() == 19);
    // Row 0, "state": IDLE, so the app lets the config be edited.
    CHECK(f[0].type == kValue && f[0].p[0] == 0 && f[0].p[1] == 19 &&
          f[0].p[3] == 1);
    CHECK(strcmp((const char*)f[0].p.data() + 7, "state") == 0);
    CHECK(strcmp((const char*)f[2].p.data() + 7, "antenna") == 0 &&
          f[2].p[3] == 1);
    // Row 3, "front_end": the board's revision, as the host detected it.
    CHECK(strcmp((const char*)f[3].p.data() + 7, "front_end") == 0 &&
          f[3].p[3] == kFemKct8103l);
    // Flags: on USB, RAM differs from flash, running defaults.
    CHECK(f[1].p[3] == (0x01 | 0x02 | 0x08));
    h.now += 999;
    core.tick();
    CHECK(drain(h).empty());
    h.now += 1;
    core.tick();
    CHECK(drain(h).size() == 19);
}

static void test_flight_computer_only_requests_are_refused() {
    FakeRadio r;
    FakeHost h;
    Core core(r, h);
    core.begin(nullptr, Antenna::Yagi);
    request(core, 0x20, 1);  // LOG_INFO
    expect_ack(drain(h), 0x20, 1, kNotImplemented, 0);
    const uint8_t boot[4] = {'B', 'O', 'O', 'T'};
    request(core, kReboot, 2, boot, 4);
    expect_ack(drain(h), kReboot, 2, kOk, 0);
    CHECK(h.reboots == 1);
    // A frame cut in half, then a whole one: the half is dropped.
    uint8_t wire[USB_FRAME_WIRE_MAX];
    const uint8_t none[1] = {0};
    size_t n = usb_frame_encode(kHello, 3, none, 0, wire);
    core.on_usb(wire, 2);
    uint8_t zero = 0;
    core.on_usb(&zero, 1);
    core.on_usb(wire, n);
    auto f = drain(h);
    CHECK(f.size() == 1 && f[0].type == kInfo && f[0].seq == 3);
}

static uint16_t frame_seq(const Sent& s) {
    radio_link::Frame f;
    CHECK(radio_link::decode_frame(s.bytes.data(), s.bytes.size(), f) ==
          radio_link::FrameStatus::Ok);
    return f.seq;
}

// The rocket's arm gate refuses an Arm whose sequence number is not newer
// than the last it heard, and remembers that until it reboots. A station
// that restarted its count at 0 on every boot could not arm a rocket that
// had heard it before (bench 2026-12-05). The station saves a block of
// numbers ahead in flash and starts a boot at the end of the saved block.
static void test_a_reboot_never_reuses_a_sequence_number() {
    FakeRadio r;
    FakeHost h;
    uint16_t last = 0;
    bool any = false;
    for (int boot = 0; boot < 3; ++boot) {
        Core c(r, h);
        c.begin(nullptr, Antenna::Monopole, h.seq_saved);
        for (int i = 0; i < 40; ++i) {
            request(c, i % 2 ? kRadioAbort : kRadioArm, (uint8_t)(i + 1));
            (void)drain(h);
            for (const Sent& s : r.sent) {
                const uint16_t q = frame_seq(s);
                CHECK(!any || (int16_t)(uint16_t)(q - last) > 0);
                // Saved before it went on the air.
                CHECK((int16_t)(uint16_t)(h.seq_saved - q) > 0);
                last = q;
                any = true;
            }
            r.sent.clear();
        }
    }
    // 240 frames: a flash write per block, not per frame.
    CHECK(h.seq_saves >= 3 && h.seq_saves <= 3 + 240 / 32);
}

static int16_t i16_at(const std::vector<uint8_t>& p, size_t i) {
    return static_cast<int16_t>(p[i] | p[i + 1] << 8);
}

static std::vector<uint8_t> scan_args(uint32_t first, uint32_t step, uint8_t n,
                                      uint16_t dwell) {
    std::vector<uint8_t> a(11);
    for (int i = 0; i < 4; ++i) {
        a[i] = static_cast<uint8_t>(first >> (8 * i));
        a[4 + i] = static_cast<uint8_t>(step >> (8 * i));
    }
    a[8] = n;
    a[9] = static_cast<uint8_t>(dwell);
    a[10] = static_cast<uint8_t>(dwell >> 8);
    return a;
}

static void test_scan_reports_each_channel_and_returns_to_its_own() {
    FakeRadio r;
    FakeHost h;
    r.clock = &h.now;
    r.loud_hz = 915000000;
    Core core(r, h);
    core.begin(nullptr, Antenna::Monopole);
    drain(h);
    const auto a = scan_args(914500000, 500000, 3, 20);
    request(core, kScan, 9, a.data(), 11);
    const auto f = drain(h);
    std::vector<Out> pts;
    for (const Out& o : f) {
        if (o.type == kScanPoint) {
            pts.push_back(o);
        }
    }
    CHECK(pts.size() == 3);
    for (int i = 0; i < 3; ++i) {
        CHECK(pts[i].seq == 9 && pts[i].p.size() == 14);
        CHECK(radio_link::get_u32(pts[i].p.data()) == 914500000u + 500000u * i);
        const uint16_t samples = pts[i].p[10] | pts[i].p[11] << 8;
        CHECK(samples == 20); /* the dwell, one read per fake ms */
    }
    // The busy channel stands out by its max and its packets, not its floor.
    CHECK(i16_at(pts[0].p, 8) == -230 && i16_at(pts[2].p, 8) == -230);
    CHECK(i16_at(pts[1].p, 4) == -230 && i16_at(pts[1].p, 8) == -120);
    CHECK(i16_at(pts[1].p, 6) > -230 && i16_at(pts[1].p, 6) < -120);
    CHECK((pts[1].p[12] | pts[1].p[13] << 8) == 2 && pts[0].p[12] == 0);
    expect_ack(f, kScan, 9, kOk, 3);
    // Each channel a fresh configure, then the config's own channel again.
    CHECK(r.configs.size() == 1 + 3 + 1);
    CHECK(r.configs[1].freq_hz == 914500000u && r.configs[3].sf == 9);
    CHECK(r.configs.back().freq_hz == 915000000u);
    CHECK(core.setup_step() == SetupStep::Ok);
}

static void test_scan_refuses_what_it_cannot_do() {
    FakeRadio r;
    FakeHost h;
    r.clock = &h.now;
    Core core(r, h);
    core.begin(nullptr, Antenna::Monopole);
    drain(h);
    auto a = scan_args(915000000, 500000, 0, 20);
    request(core, kScan, 1, a.data(), 11);
    expect_ack(drain(h), kScan, 1, kBadValue, 0);
    a = scan_args(915000000, 500000, 65, 20);
    request(core, kScan, 2, a.data(), 11);
    expect_ack(drain(h), kScan, 2, kBadValue, 0);
    a = scan_args(915000000, 500000, 2, 5);
    request(core, kScan, 3, a.data(), 11);
    expect_ack(drain(h), kScan, 3, kBadValue, 1);
    a = scan_args(901000000, 500000, 2, 20); /* below the band */
    request(core, kScan, 4, a.data(), 11);
    expect_ack(drain(h), kScan, 4, kBadValue, 2);
    a = scan_args(927500000, 500000, 2, 20); /* 928.0 is the edge: ok */
    request(core, kScan, 5, a.data(), 11);
    expect_ack(drain(h), kScan, 5, kOk, 2);
    a = scan_args(927500000, 500000, 3, 20); /* 928.5: past it */
    request(core, kScan, 6, a.data(), 11);
    expect_ack(drain(h), kScan, 6, kBadValue, 2);
    request(core, kScan, 7, a.data(), 10);
    expect_ack(drain(h), kScan, 7, kBadFrame, 0);
    CHECK(r.configs.size() == 1 + 2 + 1); /* only the good one ran */
}

int main() {
    test_scan_reports_each_channel_and_returns_to_its_own();
    test_scan_refuses_what_it_cannot_do();
    test_starts_on_defaults_at_arm_power();
    test_hello_names_the_station();
    test_heard_frames_go_to_usb_as_radio_rx();
    test_config_is_checked_applied_and_saved();
    test_arms_with_the_wake_preamble();
    test_station_set_is_saved_and_named();
    test_value_table_once_a_second();
    test_flight_computer_only_requests_are_refused();
    test_a_reboot_never_reuses_a_sequence_number();
    printf("test_core: ok\n");
    return 0;
}
