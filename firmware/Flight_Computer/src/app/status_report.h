#ifndef STAR_STATUS_REPORT_H
#define STAR_STATUS_REPORT_H

/*
 * The radio payloads the rocket sends besides the 7-byte heartbeat
 * (src/radio/frame.h): Status (0x03) in Idle and Telemetry (0x21) once armed.
 * Little-endian, fixed length. No I/O: the ground station and the laptop
 * tests unpack with the same code.
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "records.h"

#ifdef __cplusplus
extern "C" {
#endif

#define STATUS_ADC_COUNT 7  /* board_adc.h order */
#define STATUS_CHIP_COUNT 8 /* self_test_devices.h order */
#define STATUS_REPORT_LEN 45
#define TELEMETRY_LEN 44

#define STATUS_ON_USB 0x01U /* flags: the TPS2121 runs the board from USB */

typedef struct {
    uint8_t result; /* self_test_result_t: 1 PASS, 2 FAIL, 3 TIMEOUT, ... */
    uint8_t value;  /* what was read back (see board_chips.h) */
} status_chip_t;

typedef struct {
    uint8_t state; /* flight_state_t */
    uint32_t uptime_ms;
    uint32_t sequence;              /* Idle heartbeat count */
    uint16_t adc[STATUS_ADC_COUNT]; /* raw 16-bit counts */
    uint16_t battery_mv;
    uint8_t flags;
    uint8_t live_mask; /* bit = chip checked now; clear = its boot result */
    status_chip_t chips[STATUS_CHIP_COUNT];
    uint16_t radio_device_errors;
} status_report_t;

/* Bits of telemetry_t.fresh: a reading new since the last frame. */
#define TELEMETRY_IMU 0x01U
#define TELEMETRY_HIGHG 0x02U
#define TELEMETRY_BARO 0x04U
#define TELEMETRY_GNSS 0x08U

/*
 * Telemetry (0x21, 44 B), packed for airtime: one frame timestamp instead of
 * one per record, and the GNSS fix at the resolution its own accuracy allows.
 *
 *   0  u8   state | detected << 5     flight_state_t (bits 0-4); bits 5/6/7:
 *                                     launch/apogee/landing detected
 *                                     (flight_detect, recorded only)
 *   1  u32  uptime_ms
 *   5  u8   fresh | fix_type << 4     TELEMETRY_* bits; u-blox fix type 0..15
 *   6  i16  accel[3]                  ISM330DHCX raw (records.h)
 *  12  i16  gyro[3]                   ISM330DHCX raw
 *  18  i8   highg[3]                  H3LIS100DL raw
 *  21  u24  pressure_pa               MS5611, compensated
 *  24  i32  lat_e7, lon_e7            1e-7 deg
 *  32  i24  hmsl_dm                   height above MSL, 0.1 m
 *  35  i16  vel_n, vel_e, vel_d       0.1 m/s (+-3276 m/s)
 *  41  u8   hacc, vacc                0.5 m, 255 = 127.5 m or worse
 *  43  u8   num_sv
 *
 * telemetry_t holds full-resolution inputs; telemetry_unpack gives back what
 * the frame carried (sensor timestamps and temperatures are not sent: 0).
 */
/* Bits of telemetry_t.detected: what flight_detect has seen this arming. */
#define TELEMETRY_SEEN_LAUNCH 0x01U
#define TELEMETRY_SEEN_APOGEE 0x02U
#define TELEMETRY_SEEN_LANDING 0x04U

typedef struct {
    uint8_t state;    /* flight_state_t, < 32 */
    uint8_t detected; /* TELEMETRY_SEEN_* */
    uint32_t uptime_ms;
    uint8_t fresh;
    rec_imu_t imu;
    rec_highg_t highg;
    rec_baro_t baro;
    int32_t lat_e7, lon_e7, hmsl_mm;
    int32_t vel_ned_mms[3];
    uint32_t hacc_mm, vacc_mm;
    uint8_t fix_type, num_sv;
} telemetry_t;

void status_report_pack(const status_report_t* r,
                        uint8_t out[STATUS_REPORT_LEN]);
bool status_report_unpack(const uint8_t* p, size_t len, status_report_t* r);

void telemetry_pack(const telemetry_t* t, uint8_t out[TELEMETRY_LEN]);
bool telemetry_unpack(const uint8_t* p, size_t len, telemetry_t* t);

/* Fixed-rate telemetry schedule (telemetry_task.c). *next_ms is when the
 * last frame was due (start it at the task's first tick). Returns how long
 * to wait from now_ms until the next one and moves *next_ms to it, so the
 * frames start period_ms apart however long each send blocks. If the
 * schedule fell behind (a send longer than the period), the next frame is
 * due now (returns 0) and the grid restarts there: no burst to catch up.
 * A wait is never longer than period_ms (a period just shortened).
 * Millisecond tick, compared modulo 2^32. */
uint32_t telemetry_wait_ms(uint32_t now_ms, uint32_t* next_ms,
                           uint32_t period_ms);

#ifdef __cplusplus
}
#endif
#endif
