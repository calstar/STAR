#include "ground_core.h"

#include <string.h>

#include "arm_gate.h"
#include "frame.h"

namespace ground {

using radio_link::FrameStatus;
using radio_link::FrameType;
using radio_link::LoraConfig;
using radio_link::RadioStatus;

namespace {

constexpr uint32_t kRebootMagic = 0x544F4F42UL;  // "BOOT"
constexpr uint8_t kStateIdle = 1;                // flight_state_t FLIGHT_IDLE
constexpr uint32_t kValuesEveryMs = 1000;

// Value table types (gui_map.h GUI_U8 ...).
enum : uint8_t { kU8, kU16, kU32, kI8, kI16, kI32 };

#define FLIGHT "SELF_TEST,IDLE,ARMED,LAUNCHED,RECOVERY"
#define SETUP                                                              \
    "OK,STANDBY,REGULATOR,TCXO,CALIBRATE,RF_SWITCH,PACKET_TYPE,FREQUENCY," \
    "IMAGE_CAL,PA_CONFIG,TX_PARAMS,BUFFER_BASE,MODULATION,PACKET_PARAMS,"  \
    "IRQ_MAP,TX_CLAMP,SYNC_WORD,DEVICE_ERRORS,START_RX"

void put_u32(uint8_t* p, uint32_t v) {
    for (int i = 0; i < 4; ++i) {
        p[i] = static_cast<uint8_t>(v >> (8 * i));
    }
}

uint32_t get_u32(const uint8_t* p) {
    return static_cast<uint32_t>(p[0]) | static_cast<uint32_t>(p[1]) << 8 |
           static_cast<uint32_t>(p[2]) << 16 |
           static_cast<uint32_t>(p[3]) << 24;
}

int16_t round_div(int16_t x, int16_t d) {
    return static_cast<int16_t>(x >= 0 ? (x + d / 2) / d : -((-x + d / 2) / d));
}

bool same_radio(const LoraConfig& a, const LoraConfig& b) {
    return a.freq_hz == b.freq_hz && a.sf == b.sf && a.bw == b.bw &&
           a.cr == b.cr && a.preamble == b.preamble &&
           a.power_dbm == b.power_dbm && a.sync_word == b.sync_word;
}

}  // namespace

LoraConfig lora_from(const fc_config_t& c) {
    LoraConfig l = radio_link::kDefaultLora;
    l.freq_hz = c.radio_freq_hz;
    l.sf = c.radio_sf;
    l.bw = c.radio_bw_hz == 500000u   ? 0x06
           : c.radio_bw_hz == 250000u ? 0x05
                                      : 0x04;      // Table 13-48
    l.cr = static_cast<uint8_t>(c.radio_cr - 4u);  // 5..8 -> 1..4
    l.preamble = c.radio_preamble;
    l.sync_word = c.radio_sync_word;
    l.power_dbm = kArmPowerDbm;
    return l;
}

// Frame numbers reserved per flash write: 32 commands.
constexpr uint16_t kSeqBlock = 64;

void Core::begin(const fc_config_t* saved, Antenna antenna,
                 uint16_t seq_start) {
    tx_seq_ = seq_start;
    seq_saved_ = seq_start;
    has_saved_ = saved != nullptr && fc_config_check(saved) == 0 &&
                 saved->role == FC_ROLE_RECEIVER;
    if (has_saved_) {
        saved_ = *saved;
        active_ = *saved;
    } else {
        active_ = fc_config_defaults();
        active_.role = FC_ROLE_RECEIVER;
    }
    antenna_ = antenna;
    apply();
    next_values_ = host_.now_ms();
}

void Core::apply() {
    n_.radio_setups++;
    setup_ = radio_.configure(lora_from(active_));
}

uint8_t Core::flags() const {
    uint8_t f = 0;
    if (host_.battery_mv() == 0) {
        f |= 0x01;  // on USB power
    }
    if (!has_saved_ || !fc_config_equal(&active_, &saved_)) {
        f |= 0x02;  // RAM config differs from flash
    }
    if (!has_saved_) {
        f |= 0x08;  // running defaults
    }
    return f;
}

void Core::send(uint8_t type, uint8_t seq, const uint8_t* p, uint16_t n) {
    const size_t len = usb_frame_encode(type, seq, p, n, out_);
    if (len > 0) {
        host_.write(out_, len);
    }
}

void Core::ack(uint8_t for_type, uint8_t seq, uint8_t result, uint16_t detail) {
    const uint8_t p[4] = {for_type, result, static_cast<uint8_t>(detail),
                          static_cast<uint8_t>(detail >> 8)};
    send(kAck, seq, p, sizeof p);
}

void Core::send_info(uint8_t seq) {
    // protocol 1, config version and size, uptime, UID, fw_git, build 0.
    // fw_git names the board and its antenna: the app tells the two
    // stations apart by it, before any VALUE row arrives.
    uint8_t p[40] = {1, FC_CONFIG_VERSION, FC_CONFIG_SIZE, 0};
    put_u32(p + 4, host_.now_ms());
    host_.unique_id(p + 8);
    // fw_git is 16 bytes (p[20..35]); a longer name would run into build.
    static constexpr char kYagi[] = "heltec yagi";
    static constexpr char kMonopole[] = "heltec monopole";
    static_assert(sizeof kYagi <= 17 && sizeof kMonopole <= 17,
                  "INFO fw_git holds 16 bytes");
    const char* name = antenna_ == Antenna::Yagi ? kYagi : kMonopole;
    memcpy(p + 20, name, strlen(name));
    send(kInfo, seq, p, sizeof p);
}

void Core::send_values() {
    struct Row {
        uint8_t type;
        uint32_t value;
        const char *name, *unit, *labels;
    };
    const Row rows[] = {
        {kU8, FC_ROLE_RECEIVER, "role", "", "TRANSMITTER,RECEIVER"},
        {kU8, kStateIdle, "state", "", FLIGHT},
        {kU8, flags(), "flags", "", ""},
        {kU8, static_cast<uint8_t>(antenna_), "antenna", "", "MONOPOLE,YAGI"},
        {kU8, host_.front_end(), "front_end", "",
         "UNKNOWN,GC1109 (V4.2),KCT8103L (V4.3)"},
        {kU32, host_.now_ms(), "uptime", "ms", ""},
        {kU16, host_.battery_mv(), "battery", "mV", ""},
        {kU32, n_.frames_heard, "frames_heard", "", ""},
        {kU32, n_.frames_bad, "frames_bad", "", ""},
        {kU32, n_.crc_errors, "crc_errors", "", ""},
        {kI16,
         static_cast<uint32_t>(
             static_cast<int32_t>(round_div(n_.last_rssi_x2, 2))),
         "last_rssi", "dBm", ""},
        {kI16,
         static_cast<uint32_t>(
             static_cast<int32_t>(round_div(n_.last_snr_x4, 4))),
         "last_snr", "dB", ""},
        {kU32, n_.radio_setups, "radio_setups", "", ""},
        {kU8, static_cast<uint8_t>(setup_), "radio_setup", "", SETUP},
        {kU16, radio_.device_errors(), "radio_device_errors", "", ""},
        {kU32, n_.sends_ok, "radio_sends", "", ""},
        {kU32, n_.send_errors, "radio_send_errors", "", ""},
        {kU32, tx_seq_, "radio_tx_seq", "", ""},
        {kU32, seq_save_errors_, "radio_seq_save_errors", "", ""},
        {kU16, 0, "stream_rate_hz", "Hz", ""},
    };
    const uint8_t count = sizeof rows / sizeof rows[0];
    uint8_t p[256];
    for (uint8_t i = 0; i < count; ++i) {
        const Row& r = rows[i];
        const uint16_t n = usb_frame_value(p, sizeof p, i, count, r.type,
                                           r.value, r.name, r.unit, r.labels);
        send(kValue, 0, p, n);
    }
}

void Core::send_config(uint8_t slot, uint8_t seq, const fc_config_t& c) {
    uint8_t p[1 + FC_CONFIG_SIZE] = {slot};
    fc_config_pack(&c, p + 1);
    send(kConfig, seq, p, sizeof p);
}

void Core::handle_config(uint8_t type, uint8_t seq, const uint8_t* p,
                         size_t len) {
    fc_config_t c;
    switch (type) {
        case kConfigGet:
            if (len != 1 || p[0] > 2) {
                ack(type, seq, kBadFrame, 0);
            } else if (p[0] == 1 && !has_saved_) {
                ack(type, seq, kFlashError, 0);
            } else {
                if (p[0] == 2) {
                    c = fc_config_defaults();
                    c.role = FC_ROLE_RECEIVER;
                } else {
                    c = p[0] == 0 ? active_ : saved_;
                }
                send_config(p[0], seq, c);
            }
            break;
        case kConfigSet: {
            uint8_t bad;
            if (!fc_config_unpack(p, len, &c)) {
                ack(type, seq, kBadFrame, 0);
            } else if ((bad = fc_config_check(&c)) != 0) {
                ack(type, seq, kBadValue, bad);
            } else if (c.role != FC_ROLE_RECEIVER) {
                ack(type, seq, kBadValue, 19);  // a ground station receives
            } else {
                const bool radio =
                    !same_radio(lora_from(c), lora_from(active_));
                active_ = c;
                if (radio) {
                    apply();
                }
                ack(type, seq, kOk, 0);
            }
            break;
        }
        case kConfigSave:
            if (host_.save_config(active_)) {
                saved_ = active_;
                has_saved_ = true;
                ack(type, seq, kOk, 0);
            } else {
                ack(type, seq, kFlashError, 0);
            }
            break;
        default:  // kConfigRevert
            if (has_saved_) {
                active_ = saved_;
            } else {
                active_ = fc_config_defaults();
                active_.role = FC_ROLE_RECEIVER;
            }
            apply();
            ack(type, seq, kOk, 0);
            break;
    }
}

// The rocket's radio_task_ground_command, from the ground: the Arm pair (two
// consecutive sequence numbers, the second right after the first) or Un-arm
// twice, each with a preamble long enough to span a sniffing rocket's sleep.
void Core::ground_command(uint8_t type, uint8_t seq) {
    if (setup_ != radio_link::SetupStep::Ok) {
        ack(type, seq, kRadioError, 0xFF);
        return;
    }
    const bool arm = type == kRadioArm;
    uint8_t p[radio_link::kArmLen];
    radio_link::put_u32(p, radio_link::kArmKey);
    radio_link::put_u32(p + 4, ~radio_link::kArmKey);
    p[8] = radio_link::kTargetId;
    const uint16_t preamble =
        radio_link::lora_wake_preamble(lora_from(active_));
    // Reserve the pair's numbers in flash before they go on the air. If the
    // flash fails the command still goes (an Un-arm must); a reboot may then
    // reuse a number, and the rocket refuses that Arm: the safe direction.
    if (static_cast<int16_t>(static_cast<uint16_t>(seq_saved_ - tx_seq_)) < 2) {
        const uint16_t next = static_cast<uint16_t>(tx_seq_ + kSeqBlock);
        if (host_.save_seq(next)) {
            seq_saved_ = next;
        } else {
            seq_save_errors_++;
        }
    }
    for (int i = 0; i < 2; ++i) {
        uint8_t buf[radio_link::kFrameMaxLen];
        size_t n = 0;
        const FrameStatus fs = radio_link::encode_frame(
            arm ? FrameType::Arm : FrameType::UnArm, tx_seq_, p,
            arm ? radio_link::kArmLen : radio_link::kUnArmLen, buf, sizeof buf,
            n);
        if (fs != FrameStatus::Ok) {
            ack(type, seq, kRadioError, 0x100 + static_cast<uint8_t>(fs));
            return;
        }
        tx_seq_++;
        const RadioStatus rs =
            radio_.send(buf, static_cast<uint8_t>(n), preamble);
        if (rs != RadioStatus::Ok) {
            n_.send_errors++;
            ack(type, seq, kRadioError, static_cast<uint16_t>(rs));
            return;
        }
        n_.sends_ok++;
    }
    ack(type, seq, kOk, 0);
}

// SCAN: each channel in turn, the radio restarted there (configure(): from
// reset, the same path as a config change) and listened to for the dwell,
// its live RSSI read as fast as the SPI allows. A quiet channel has a low
// max; a busy one a high max (others' packets come and go) or packets.
void Core::scan(uint8_t seq, const uint8_t* p, size_t len) {
    if (len != 11) {
        ack(kScan, seq, kBadFrame, 0);
        return;
    }
    const uint32_t first = get_u32(p), step = get_u32(p + 4);
    const uint8_t count = p[8];
    const uint16_t dwell = static_cast<uint16_t>(p[9] | p[10] << 8);
    const uint64_t last = first + static_cast<uint64_t>(step) * (count - 1);
    if (count == 0 || count > kScanMaxChannels) {
        ack(kScan, seq, kBadValue, 0);
        return;
    }
    if (dwell < kScanMinDwellMs || dwell > kScanMaxDwellMs) {
        ack(kScan, seq, kBadValue, 1);
        return;
    }
    if (first < kScanLowHz || last > kScanHighHz) {
        ack(kScan, seq, kBadValue, 2);
        return;
    }
    radio_link::LoraConfig cfg = lora_from(active_);
    uint16_t failed = 0;
    for (uint8_t i = 0; i < count; ++i) {
        host_.pause();
        cfg.freq_hz = static_cast<uint32_t>(first + step * i);
        uint8_t r[16];
        put_u32(r, cfg.freq_hz);
        int32_t sum = 0;
        int16_t lo = 0, hi = 0;
        uint16_t samples = 0, packets = 0;
        if (radio_.configure(cfg) == radio_link::SetupStep::Ok) {
            const uint32_t t0 = host_.now_ms();
            Radio::Heard h{};
            while (static_cast<uint32_t>(host_.now_ms() - t0) < dwell &&
                   samples < 0xFFFF) {
                if (!radio_.listen(h)) {
                    break;
                }
                lo = samples == 0 || h.rssi_x2 < lo ? h.rssi_x2 : lo;
                hi = samples == 0 || h.rssi_x2 > hi ? h.rssi_x2 : hi;
                sum += h.rssi_x2;
                samples++;
            }
            packets = h.packets;
        }
        if (samples == 0) {
            failed++;
        }
        const int16_t mean =
            samples ? static_cast<int16_t>(sum / static_cast<int32_t>(samples))
                    : 0;
        const int16_t v[3] = {lo, mean, hi};
        for (int k = 0; k < 3; ++k) {
            r[4 + 2 * k] = static_cast<uint8_t>(v[k]);
            r[5 + 2 * k] =
                static_cast<uint8_t>(static_cast<uint16_t>(v[k]) >> 8);
        }
        r[10] = static_cast<uint8_t>(samples);
        r[11] = static_cast<uint8_t>(samples >> 8);
        r[12] = static_cast<uint8_t>(packets);
        r[13] = static_cast<uint8_t>(packets >> 8);
        send(kScanPoint, seq, r, 14);
    }
    // Back on the config's own channel, as begin() and apply() leave it.
    n_.radio_setups++;
    setup_ = radio_.configure(lora_from(active_));
    if (setup_ != radio_link::SetupStep::Ok) {
        ack(kScan, seq, kRadioError, 0x200 + static_cast<uint8_t>(setup_));
    } else if (failed) {
        ack(kScan, seq, kRadioError, failed);
    } else {
        ack(kScan, seq, kOk, count);
    }
}

void Core::handle(const uint8_t* f, size_t len) {
    const uint8_t type = f[0], seq = f[1];
    const uint8_t* p = f + 2;
    switch (type) {
        case kHello:
            send_info(seq);
            break;
        case kGetStatus:
            send_values();
            ack(type, seq, kOk, 0);
            break;
        case kSetStream:  // no sensors here: accepted, nothing streams
            ack(type, seq, len == 3 ? kOk : kBadFrame, 0);
            break;
        case kConfigGet:
        case kConfigSet:
        case kConfigSave:
        case kConfigRevert:
            handle_config(type, seq, p, len);
            break;
        case kReboot:
            if (len != 4) {
                ack(type, seq, kBadFrame, 0);
            } else if (get_u32(p) != kRebootMagic) {
                ack(type, seq, kBadMagic, 0);
            } else {
                ack(type, seq, kOk, 0);
                host_.reboot();
            }
            break;
        case kRadioArm:
        case kRadioUnarm:
            ground_command(type, seq);
            break;
        case kScan:
            scan(seq, p, len);
            break;
        case kStationSet:
            if (len != 1) {
                ack(type, seq, kBadFrame, 0);
            } else if (p[0] > 1) {
                ack(type, seq, kBadValue, p[0]);
            } else if (!host_.save_antenna(static_cast<Antenna>(p[0]))) {
                ack(type, seq, kFlashError, 0);
            } else {
                antenna_ = static_cast<Antenna>(p[0]);
                ack(type, seq, kOk, 0);
            }
            break;
        default:  // eMMC log, self-test, streaming, DFU: a flight computer's
            ack(type, seq, kNotImplemented, 0);
            break;
    }
}

void Core::on_usb(const uint8_t* bytes, size_t len) {
    for (size_t i = 0; i < len; ++i) {
        const uint8_t c = bytes[i];
        if (c != 0) {
            if (in_len_ < sizeof in_) {
                in_[in_len_++] = c;
            } else {
                in_overflow_ = true;
            }
            continue;
        }
        const int n = in_overflow_ ? -1 : usb_frame_decode(in_, in_len_);
        if (n >= 0) {  // a bad frame is dropped silently; the host retries
            handle(in_, static_cast<size_t>(n));
        }
        in_len_ = 0;
        in_overflow_ = false;
    }
}

void Core::on_packet(const uint8_t* bytes, uint8_t len, int16_t rssi_x2,
                     int16_t snr_x4) {
    radio_link::Frame f;
    n_.last_rssi_x2 = rssi_x2;
    n_.last_snr_x4 = snr_x4;
    if (radio_link::decode_frame(bytes, len, f) != FrameStatus::Ok) {
        n_.frames_bad++;
        return;
    }
    n_.frames_heard++;
    // type u8, seq u16, rssi_x2 i16, snr_x4 i16, len u8, payload
    uint8_t p[8 + radio_link::kFrameMaxPayload];
    p[0] = static_cast<uint8_t>(f.type);
    radio_link::put_u16(p + 1, f.seq);
    radio_link::put_u16(p + 3, static_cast<uint16_t>(rssi_x2));
    radio_link::put_u16(p + 5, static_cast<uint16_t>(snr_x4));
    p[7] = f.payload_len;
    memcpy(p + 8, f.payload, f.payload_len);
    send(kRadioRx, 0, p, static_cast<uint16_t>(8u + f.payload_len));
}

void Core::on_crc_error() {
    n_.crc_errors++;
}

void Core::tick() {
    const uint32_t now = host_.now_ms();
    if (static_cast<int32_t>(now - next_values_) >= 0) {
        send_values();
        next_values_ = now + kValuesEveryMs;
    }
}

}  // namespace ground
