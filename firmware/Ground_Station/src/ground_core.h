// The ground station's logic, with no Arduino in it: the USB protocol the
// FlightComputer-GUI speaks (Test-GUI/FlightComputer-GUI/PROTOCOL.md), the
// radio settings, and what the radio hears. main.cpp joins it to the Heltec
// WiFi LoRa 32 V4; tests/test_core.cpp drives it on a laptop.
//
// The board is a receiver: it never arms itself and sends nothing but Arm and
// Abort, when the app asks. Either station can send them; with both
// connected the app asks only the yagi (it is the one pointed at the rocket).
// Every frame and setting
// format is the flight computer's own code (firmware/Flight_Computer/src):
// usb_frame.c, fc_config.c, frame.cpp, arm_gate.h, sx1262_setup.cpp.
#ifndef GROUND_CORE_H
#define GROUND_CORE_H

#include <stddef.h>
#include <stdint.h>

#include "fc_config.h"
#include "radio.h"
#include "sx1262_setup.h"
#include "usb_frame.h"

namespace ground {

enum class Antenna : uint8_t { Monopole = 0, Yagi = 1 };

// Host::front_end(): which part sits between the SX1262 and the antenna,
// which is what tells a V4.2 board from a V4.3 one.
enum FrontEnd : uint8_t { kFemUnknown = 0, kFemGc1109 = 1, kFemKct8103l = 2 };

// Arm and Abort go out at the SX1262's lowest setting, whatever the config
// says. Out of the antenna port that is about +4 dBm on a V4.3 (its KCT8103L
// front end adds ~13 dB at low drive; Meshtastic's kct8103l_tx_gain table)
// and about -9 dBm on a V4.2 (main.cpp puts its GC1109 in TX bypass). The
// rocket is a few hundred feet away when it is armed (~-70 dBm arriving,
// ~45 dB above SF7/500 kHz sensitivity), and the other station sits next
// to this one: at full power (+28 dBm) its LNA and SX1262 would see around
// +10 dBm, their damage level; at +4 dBm, around -20 dBm. A constant, not a
// setting, so it cannot be raised by mistake.
constexpr int8_t kArmPowerDbm = -9;

// The radio, as the core uses it. On the board: Sx1262Setup + Sx1262.
class Radio {
public:
    // Full start-up at these settings; leaves the chip in continuous RX.
    virtual radio_link::SetupStep configure(
        const radio_link::LoraConfig& cfg) = 0;
    // One packet; preamble in symbols for it alone (0: the configured one).
    // Back in continuous RX afterwards.
    virtual radio_link::RadioStatus send(const uint8_t* bytes, uint8_t len,
                                         uint16_t preamble) = 0;
    virtual uint16_t device_errors() = 0;
    // For SCAN: what the chip hears right now (GetRssiInst, in the configured
    // bandwidth), and the LoRa packets it has counted since configure()
    // (decoded or header-failed: anyone's, on our sync word).
    struct Heard {
        int16_t rssi_x2;
        uint16_t packets;
    };
    virtual bool listen(Heard& out) = 0;

protected:
    ~Radio() {
    }
};

// The rest of the board.
class Host {
public:
    virtual void write(const uint8_t* bytes, size_t len) = 0;  // USB CDC
    virtual uint32_t now_ms() = 0;
    virtual bool save_config(const fc_config_t& c) = 0;  // NVS
    virtual bool save_antenna(Antenna a) = 0;            // NVS
    // The first radio sequence number a later boot may use (NVS).
    virtual bool save_seq(uint16_t next) = 0;
    virtual uint16_t battery_mv() = 0;  // 0: not measured
    virtual void reboot() = 0;
    virtual void unique_id(uint8_t out[12]) = 0;  // chip MAC, padded
    // The RF front end detected at boot (FrontEnd); the board's revision.
    virtual uint8_t front_end() {
        return 0;
    }
    // Between SCAN channels: let the rest of the board run (watchdogs, USB).
    virtual void pause() {
    }

protected:
    ~Host() {
    }
};

// USB message types (PROTOCOL.md section 3), and the one this board adds.
enum Msg : uint8_t {
    kHello = 0x01,
    kGetStatus = 0x02,
    kSetStream = 0x03,
    kConfigGet = 0x10,
    kConfigSet = 0x11,
    kConfigSave = 0x12,
    kConfigRevert = 0x13,
    kReboot = 0x30,
    kRadioArm = 0x40,
    kRadioAbort = 0x42,  // 0x41 was the un-arm: retired
    // Ground station only: u8 antenna (0 monopole, 1 yagi), saved at once.
    kStationSet = 0x50,
    // Ground station only: find a quiet channel. u32 first Hz, u32 step Hz,
    // u8 channels (1..kScanMaxChannels), u16 dwell ms (kScanMinDwellMs..
    // kScanMaxDwellMs). One SCAN_POINT per channel, then the ACK (detail:
    // channels). Blocks the station meanwhile: nothing is heard or sent,
    // so never while the rocket is armed. The radio ends on the config's
    // own frequency again.
    kScan = 0x51,
    kAck = 0x7F,
    kInfo = 0x81,
    kValue = 0x83,
    kConfig = 0x90,
    kRadioRx = 0xB2,
    // u32 Hz, i16 min, mean, max RSSI (dBm x 2), u16 samples, u16 LoRa
    // packets counted there (ours or anyone's on the same sync word).
    kScanPoint = 0xB3,
};

enum AckResult : uint8_t {
    kOk = 0,
    kBadFrame = 1,
    kBadValue = 3,
    kWrongState = 4,
    kFlashError = 6,
    kNotImplemented = 8,
    kBadMagic = 9,
    kRadioError = 10,
};

constexpr uint8_t kScanMaxChannels = 64;
constexpr uint16_t kScanMinDwellMs = 10;
constexpr uint16_t kScanMaxDwellMs = 5000;
// The band a scan may cover (US 902-928 MHz), centre frequencies.
constexpr uint32_t kScanLowHz = 902000000;
constexpr uint32_t kScanHighHz = 928000000;

// The radio settings a config runs: the flight computer's fields, at the arm
// power above.
radio_link::LoraConfig lora_from(const fc_config_t& c);

struct Counters {
    uint32_t frames_heard;  // decoded, forwarded as RADIO_RX
    uint32_t frames_bad;    // passed the radio's CRC, failed frame.h's
    uint32_t crc_errors;    // the radio's own CRC or header check failed
    uint32_t sends_ok;      // Arm/Abort packets sent (TxDone)
    uint32_t send_errors;
    uint32_t radio_setups;
    int16_t last_rssi_x2;
    int16_t last_snr_x4;
};

class Core {
public:
    Core(Radio& radio, Host& host) : radio_(radio), host_(host) {
    }

    // saved: the config in NVS, or nullptr (defaults). Starts the radio.
    // seq_start: what save_seq last saved (0 on a fresh station).
    void begin(const fc_config_t* saved, Antenna antenna,
               uint16_t seq_start = 0);
    // Bytes from USB, any amount; frames are handled as their 0x00 arrives.
    void on_usb(const uint8_t* bytes, size_t len);
    // A packet the radio received (its CRC passed), with its signal quality.
    void on_packet(const uint8_t* bytes, uint8_t len, int16_t rssi_x2,
                   int16_t snr_x4);
    // A packet the radio threw away (LoRa CRC or header error).
    void on_crc_error();
    // Call often: the value table goes out once a second.
    void tick();

    const fc_config_t& active() const {
        return active_;
    }
    Antenna antenna() const {
        return antenna_;
    }
    const Counters& counters() const {
        return n_;
    }
    radio_link::SetupStep setup_step() const {
        return setup_;
    }

private:
    void handle(const uint8_t* f, size_t len);
    void handle_config(uint8_t type, uint8_t seq, const uint8_t* p, size_t len);
    void ground_command(uint8_t type, uint8_t seq);
    void scan(uint8_t seq, const uint8_t* p, size_t len);
    void send(uint8_t type, uint8_t seq, const uint8_t* p, uint16_t n);
    void ack(uint8_t for_type, uint8_t seq, uint8_t result, uint16_t detail);
    void send_info(uint8_t seq);
    void send_values();
    void send_config(uint8_t slot, uint8_t seq, const fc_config_t& c);
    void apply();
    uint8_t flags() const;

    Radio& radio_;
    Host& host_;
    fc_config_t active_{};
    fc_config_t saved_{};
    bool has_saved_ = false;
    Antenna antenna_ = Antenna::Monopole;
    radio_link::SetupStep setup_ = radio_link::SetupStep::StartRx;
    Counters n_{};
    // Radio frame numbers. The rocket refuses a command not newer than the last
    // it heard, until it reboots, so no boot reuses one: numbers up to
    // seq_saved_ are reserved in flash (kSeqBlock at a time) before use.
    uint16_t tx_seq_ = 0;
    uint16_t seq_saved_ = 0;
    uint32_t seq_save_errors_ = 0;
    uint32_t next_values_ = 0;
    uint8_t in_[USB_FRAME_MAX];
    size_t in_len_ = 0;
    bool in_overflow_ = false;
    uint8_t out_[USB_FRAME_WIRE_MAX];
};

}  // namespace ground

#endif  // GROUND_CORE_H
