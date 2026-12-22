// The ground station on a Heltec WiFi LoRa 32 V4: one board per antenna, yagi
// or monopole (the app sends Arm through the yagi when it has both). Everything
// the station decides is in ground_core.cpp; this file is the board: SPI and
// the SX1262's pins, the front end, flash (NVS), USB and the PRG button.
//
// PRG held 3 s switches the station between monopole and yagi and saves it;
// the LED then blinks once (monopole) or twice (yagi). The app can do the
// same (STATION_SET). The LED also flashes for every frame heard.
#include <Arduino.h>
#include <Preferences.h>
#include <SPI.h>

#include "ground_core.h"
#include "heltec_v4.h"
#include "sx1262.h"
#include "sx1262_setup.h"

using radio_link::LoraConfig;
using radio_link::RadioStatus;
using radio_link::SetupStep;

namespace {

constexpr uint32_t kBusyTimeoutMs = 20;  // > calibrate 3.5 ms + TCXO 5 ms
constexpr uint32_t kButtonHoldMs = 3000;
constexpr uint32_t kLedFlashMs = 30;
constexpr char kNvsSpace[] = "ground";

enum class Fem : uint8_t { Gc1109, Kct8103l };
Fem fem = Fem::Kct8103l;

// Meshtastic's LoRaFEMInterface::init(): power the front end, then read CSD
// before driving it to tell the two parts apart.
void fem_start() {
    pinMode(kPinFemPower, OUTPUT);
    digitalWrite(kPinFemPower, HIGH);
    delay(1);
    pinMode(kPinFemCsd, INPUT);
    delay(1);
    fem = digitalRead(kPinFemCsd) == HIGH ? Fem::Kct8103l : Fem::Gc1109;
    pinMode(kPinFemCsd, OUTPUT);
    digitalWrite(kPinFemCsd, HIGH);
    if (fem == Fem::Kct8103l) {
        pinMode(kPinKct8103lCtx, OUTPUT);
        digitalWrite(kPinKct8103lCtx, LOW);  // receive through the LNA
    } else {
        // Bypass, always: this station transmits only Arm/Abort, at the
        // lowest power (ground_core.h kArmPowerDbm); RX ignores CPS.
        pinMode(kPinGc1109Cps, OUTPUT);
        digitalWrite(kPinGc1109Cps, LOW);
    }
}

class HeltecSpi : public radio_link::SpiBus {
public:
    bool wait_busy() override {
        const uint32_t t0 = millis();
        while (digitalRead(kPinLoraBusy) == HIGH) {
            if (millis() - t0 > kBusyTimeoutMs) {
                return false;
            }
        }
        return true;
    }
    void transfer(const uint8_t* tx, uint8_t* rx, uint16_t len) override {
        SPI.beginTransaction(SPISettings(8000000, MSBFIRST, SPI_MODE0));
        digitalWrite(kPinLoraNss, LOW);
        SPI.transferBytes(tx, rx, len);
        digitalWrite(kPinLoraNss, HIGH);
        SPI.endTransaction();
    }
};

// The driver's RF_SW hook drives the front end: on a KCT8103L, CTX picks
// TX/LNA (its CPS follows DIO2); a GC1109 follows DIO2 alone.
class HeltecControl : public radio_link::RadioControl {
public:
    void set_rx_switch(bool receive) override {
        if (fem == Fem::Kct8103l) {
            digitalWrite(kPinKct8103lCtx, receive ? LOW : HIGH);
        }
    }
    void delay_ms(uint32_t ms) override {
        delay(ms);
    }
};

HeltecSpi bus;
HeltecControl control;
radio_link::Sx1262Setup setup_chip(bus, control, radio_link::kDefaultLora);
radio_link::Sx1262 receiver(bus);

class HeltecRadio : public ground::Radio {
public:
    // From reset, as the flight computer's radio_task restart() does: NRESET
    // low >= 100 us, then BUSY falls in STDBY_RC (SX1262 DS 8.1, 8.2.2).
    SetupStep configure(const LoraConfig& cfg) override {
        digitalWrite(kPinLoraReset, LOW);
        delay(1);
        digitalWrite(kPinLoraReset, HIGH);
        (void)bus.wait_busy();
        setup_chip.set_config(cfg);
        return setup_chip.configure();
    }
    RadioStatus send(const uint8_t* b, uint8_t n, uint16_t preamble) override {
        return setup_chip.send(b, n, preamble);
    }
    uint16_t device_errors() override {
        return setup_chip.device_errors();
    }
    bool listen(Heard& out) override {
        radio_link::Sx1262::ChipStats s{};
        if (!receiver.chip_stats(s)) {
            return false;
        }
        out.rssi_x2 = s.rssi_inst_x2;
        out.packets = static_cast<uint16_t>(s.received + s.header);
        return true;
    }
};

class HeltecHost : public ground::Host {
public:
    void write(const uint8_t* b, size_t n) override {
        if (Serial) {  // a program has the port open: nobody reads otherwise
            Serial.write(b, n);
        }
    }
    uint32_t now_ms() override {
        return millis();
    }
    bool save_config(const fc_config_t& c) override {
        uint8_t blob[FC_CONFIG_SIZE];
        fc_config_pack(&c, blob);
        Preferences p;
        p.begin(kNvsSpace, false);
        const bool ok = p.putBytes("config", blob, sizeof blob) == sizeof blob;
        p.end();
        return ok;
    }
    bool save_antenna(ground::Antenna a) override {
        Preferences p;
        p.begin(kNvsSpace, false);
        const bool ok = p.putUChar("antenna", static_cast<uint8_t>(a)) == 1;
        p.end();
        return ok;
    }
    bool save_seq(uint16_t next) override {
        Preferences p;
        p.begin(kNvsSpace, false);
        const bool ok = p.putUShort("seq", next) == 2;
        p.end();
        return ok;
    }
    // 0 when no pack is fitted: the divider then reads near 0 V.
    uint16_t battery_mv() override {
        digitalWrite(kPinBatteryAdcEnable, HIGH);
        const float mv =
            analogReadMilliVolts(kPinBatteryAdc) * kBatteryMultiplier;
        digitalWrite(kPinBatteryAdcEnable, LOW);
        return mv < 2500.0f ? 0 : static_cast<uint16_t>(mv);
    }
    void reboot() override {
        Serial.flush();
        delay(50);
        ESP.restart();
    }
    uint8_t front_end() override {
        return fem == Fem::Kct8103l ? ground::kFemKct8103l : ground::kFemGc1109;
    }
    void pause() override {
        delay(1);
    }
    void unique_id(uint8_t out[12]) override {
        const uint64_t mac = ESP.getEfuseMac();
        memset(out, 0, 12);
        memcpy(out, &mac, 6);
    }
};

HeltecRadio radio;
HeltecHost host;
ground::Core core(radio, host);
uint32_t led_off_at = 0, pressed_at = 0;
bool handled_press = false;

void blink(int times) {
    for (int i = 0; i < times; ++i) {
        digitalWrite(kPinLed, HIGH);
        delay(200);
        digitalWrite(kPinLed, LOW);
        delay(200);
    }
}

void load(fc_config_t& c, bool& have, ground::Antenna& a, uint16_t& seq) {
    Preferences p;
    p.begin(kNvsSpace, true);
    /* A blob saved before an update still reads, longer or shorter: unpack
     * takes its length from the blob's own header. */
    uint8_t blob[FC_CONFIG_MAX_SIZE];
    const size_t n = p.getBytesLength("config");
    have = n > 0 && n <= sizeof blob && p.getBytes("config", blob, n) == n &&
           fc_config_unpack(blob, n, &c);
    a = p.getUChar("antenna", 0) == 1 ? ground::Antenna::Yagi
                                      : ground::Antenna::Monopole;
    seq = p.getUShort("seq", 0);
    p.end();
}

void poll_button() {
    if (digitalRead(kPinButton) == HIGH) {
        pressed_at = 0;
        handled_press = false;
        return;
    }
    if (pressed_at == 0) {
        pressed_at = millis();
    } else if (!handled_press && millis() - pressed_at >= kButtonHoldMs) {
        handled_press = true;
        const ground::Antenna next = core.antenna() == ground::Antenna::Yagi
                                         ? ground::Antenna::Monopole
                                         : ground::Antenna::Yagi;
        // The same request the app sends, so the core keeps the rule.
        uint8_t frame[USB_FRAME_WIRE_MAX];
        const uint8_t a = static_cast<uint8_t>(next);
        const size_t n = usb_frame_encode(ground::kStationSet, 0, &a, 1, frame);
        core.on_usb(frame, n);
        blink(next == ground::Antenna::Yagi ? 2 : 1);
    }
}

}  // namespace

void setup() {
    pinMode(kPinLed, OUTPUT);
    pinMode(kPinButton, INPUT_PULLUP);
    pinMode(kPinBatteryAdcEnable, OUTPUT);
    pinMode(kPinLoraNss, OUTPUT);
    digitalWrite(kPinLoraNss, HIGH);
    pinMode(kPinLoraReset, OUTPUT);
    digitalWrite(kPinLoraReset, HIGH);
    pinMode(kPinLoraBusy, INPUT);
    pinMode(kPinLoraDio1, INPUT);
    Serial.begin(115200);  // native USB CDC: the rate means nothing
    SPI.begin(kPinLoraSck, kPinLoraMiso, kPinLoraMosi, kPinLoraNss);
    fem_start();

    fc_config_t saved;
    bool have = false;
    ground::Antenna antenna;
    uint16_t seq = 0;
    load(saved, have, antenna, seq);
    core.begin(have ? &saved : nullptr, antenna, seq);
    blink(antenna == ground::Antenna::Yagi ? 2 : 1);
}

void loop() {
    uint8_t in[64];
    while (Serial.available() > 0) {
        const size_t n = Serial.read(in, sizeof in);
        core.on_usb(in, n);
    }
    if (digitalRead(kPinLoraDio1) == HIGH) {
        const uint32_t crc_before = receiver.crc_errors();
        uint8_t buf[255];
        uint8_t len = 0;
        if (receiver.receive(buf, sizeof buf, len) == RadioStatus::Ok) {
            radio_link::PacketStatus ps = {0, 0, 0};
            (void)receiver.packet_status(ps);
            core.on_packet(buf, len, ps.rssi_x2, ps.snr_x4);
            digitalWrite(kPinLed, HIGH);
            led_off_at = millis() + kLedFlashMs;
        }
        for (uint32_t i = crc_before; i != receiver.crc_errors(); ++i) {
            core.on_crc_error();
        }
    }
    if (led_off_at != 0 && static_cast<int32_t>(millis() - led_off_at) >= 0) {
        digitalWrite(kPinLed, LOW);
        led_off_at = 0;
    }
    poll_button();
    core.tick();
}
