// Heltec WiFi LoRa 32 V4 (ESP32-S3R2 + SX1262): the pins this firmware uses.
//
// Heltec's own schematic was not reachable (its V4.1 link returns 404), so
// these come from Meshtastic's board files, which drive this board in the
// field: variants/esp32s3/heltec_v4/variant.h and src/mesh/LoRaFEMInterface.cpp
// (github.com/meshtastic/firmware, master, read 2026-12-05). Check them against
// the board before trusting a failure to the radio.
#ifndef HELTEC_V4_H
#define HELTEC_V4_H

// SX1262 on SPI. DIO2 drives the RF switch, DIO3 a 1.8 V TCXO: the same as
// the flight computer's module, so Sx1262Setup's start-up runs unchanged.
constexpr int kPinLoraNss = 8;
constexpr int kPinLoraSck = 9;
constexpr int kPinLoraMosi = 10;
constexpr int kPinLoraMiso = 11;
constexpr int kPinLoraReset = 12;
constexpr int kPinLoraBusy = 13;
constexpr int kPinLoraDio1 = 14;

// The front end (FEM) between the SX1262 and the antenna: a GC1109 on V4.2,
// a KCT8103L on V4.3. Both are powered through an LDO on GPIO7 and enabled
// by CSD on GPIO2; with the LDO on, GPIO2 reads HIGH on a KCT8103L board and
// LOW on a GC1109 one before it is driven (Meshtastic's detection).
constexpr int kPinFemPower = 7;  // VFEM_Ctrl, HIGH = on
constexpr int kPinFemCsd = 2;    // chip enable, HIGH = on
// GC1109 (V4.2): CPS, HIGH = full PA, LOW = bypass. CTX is the SX1262's DIO2.
// Truth table (variant.h): CSD=1 CTX=0: RX through the LNA; CSD=1 CTX=1
// CPS=0: TX bypass; CSD=1 CTX=1 CPS=1: TX through the PA.
constexpr int kPinGc1109Cps = 46;
// KCT8103L (V4.3): CTX, HIGH = TX (or RX bypass), LOW = RX through the LNA.
// CPS is the SX1262's DIO2. Truth table: CSD=1 CTX=1 CPS=1: TX through the
// PA; CSD=1 CTX=0: RX through the LNA; CSD=1 CTX=1 CPS=0: RX bypass.
constexpr int kPinKct8103lCtx = 5;

constexpr int kPinLed = 35;               // white user LED, HIGH = on
constexpr int kPinButton = 0;             // PRG, LOW = pressed
constexpr int kPinBatteryAdc = 1;         // VBAT through a divider
constexpr int kPinBatteryAdcEnable = 37;  // HIGH connects the divider
// Divider ratio x Meshtastic's calibration (variant.h ADC_MULTIPLIER).
constexpr float kBatteryMultiplier = 4.9f * 1.045f;

#endif  // HELTEC_V4_H
