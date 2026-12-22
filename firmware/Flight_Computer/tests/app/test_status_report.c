/* status_report: the Status and Telemetry payloads, byte for byte. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "status_report.h"

#define CHECK(c)                                                    \
    do {                                                            \
        if (!(c)) {                                                 \
            fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #c); \
            exit(1);                                                \
        }                                                           \
    } while (0)

static void test_status_round_trip_and_layout(void) {
    status_report_t r = {0}, back;
    r.state = 1;
    r.uptime_ms = 0x11223344;
    r.sequence = 7;
    for (int i = 0; i < STATUS_ADC_COUNT; ++i) {
        r.adc[i] = (uint16_t)(0x1000 + i);
    }
    r.battery_mv = 7920;
    r.flags = STATUS_ON_USB;
    r.live_mask = 0x97;
    r.chips[0] = (status_chip_t){1, 0x6B}; /* IMU WHO_AM_I */
    r.chips[7] = (status_chip_t){1, 4};    /* eMMC in transfer state */
    r.radio_device_errors = 0x0020;
    uint8_t b[STATUS_REPORT_LEN];
    status_report_pack(&r, b);
    /* Fixed positions the ground station decodes. */
    CHECK(b[0] == 1 && b[1] == 0x44 && b[4] == 0x11);
    CHECK(b[9] == 0x00 && b[10] == 0x10); /* adc[0] at 9..10 */
    CHECK(b[23] == (7920 & 0xFF) && b[25] == STATUS_ON_USB && b[26] == 0x97);
    CHECK(b[27] == 1 && b[28] == 0x6B); /* chip 0 at 27..28 */
    CHECK(b[43] == 0x20 && b[44] == 0x00);
    CHECK(status_report_unpack(b, sizeof b, &back));
    CHECK(back.uptime_ms == r.uptime_ms && back.adc[6] == 0x1006);
    CHECK(back.chips[7].value == 4 && back.radio_device_errors == 0x20);
    CHECK(!status_report_unpack(b, sizeof b - 1, &back));
}

static void test_telemetry_round_trip_and_layout(void) {
    telemetry_t t = {0}, back;
    t.state = 2;
    t.uptime_ms = 1000;
    t.fresh = TELEMETRY_IMU | TELEMETRY_GNSS;
    t.imu.t_us = 77;       /* not sent */
    t.imu.accel[2] = 2048; /* ~1 g at +-16 g */
    t.imu.gyro[0] = -300;
    t.highg.accel[0] = -3;
    t.baro.pressure_pa = 101325;
    t.baro.temp_c100 = 2100; /* not sent */
    t.lat_e7 = -123456789;
    t.lon_e7 = 1234567890;
    t.hmsl_mm = 150049;         /* -> 1500 dm */
    t.vel_ned_mms[0] = 12345;   /* -> 123 dm/s */
    t.vel_ned_mms[2] = -12350;  /* -> -124 dm/s (half away from zero) */
    t.vel_ned_mms[1] = 9000000; /* saturates at 32767 dm/s */
    t.hacc_mm = 1240;           /* -> 2 (1.0 m) */
    t.vacc_mm = 999999;         /* saturates at 255 */
    t.fix_type = 3;
    t.num_sv = 11;
    uint8_t b[TELEMETRY_LEN];
    telemetry_pack(&t, b);
    CHECK(TELEMETRY_LEN == 44);
    CHECK(b[0] == 2 && b[1] == 0xE8 && b[2] == 0x03);
    CHECK(b[5] == ((TELEMETRY_IMU | TELEMETRY_GNSS) | (3U << 4)));
    CHECK(b[10] == 0x00 && b[11] == 0x08); /* accel z at 10..11 */
    CHECK(b[18] == 0xFD);                  /* high-g x at 18 */
    CHECK(b[21] == 0xCD && b[22] == 0x8B && b[23] == 0x01); /* 101325 */
    CHECK(b[32] == 0xDC && b[33] == 0x05 && b[34] == 0x00); /* 1500 dm */
    CHECK(b[41] == 2 && b[42] == 255 && b[43] == 11);
    CHECK(telemetry_unpack(b, sizeof b, &back));
    CHECK(back.imu.accel[2] == 2048 && back.imu.gyro[0] == -300);
    CHECK(back.imu.t_us == 0 && back.baro.temp_c100 == 0);
    CHECK(back.highg.accel[0] == -3 && back.fresh == t.fresh);
    CHECK(back.baro.pressure_pa == 101325 && back.lat_e7 == -123456789);
    CHECK(back.lon_e7 == 1234567890 && back.hmsl_mm == 150000);
    CHECK(back.vel_ned_mms[0] == 12300 && back.vel_ned_mms[2] == -12400);
    CHECK(back.vel_ned_mms[1] == 3276700);
    CHECK(back.hacc_mm == 1000 && back.vacc_mm == 127500);
    CHECK(back.fix_type == 3 && back.num_sv == 11);
    CHECK(!telemetry_unpack(b, sizeof b + 1, &back));

    /* Detected events ride in the state byte's top bits. */
    t.state = 2; /* ARMED */
    t.detected = TELEMETRY_SEEN_LAUNCH | TELEMETRY_SEEN_APOGEE;
    telemetry_pack(&t, b);
    CHECK(b[0] == (2U | 0x03U << 5));
    CHECK(telemetry_unpack(b, sizeof b, &back) && back.state == 2 &&
          back.detected == (TELEMETRY_SEEN_LAUNCH | TELEMETRY_SEEN_APOGEE));
    t.detected = 0;

    /* A negative height (below MSL) survives the 24-bit field. */
    t.hmsl_mm = -2500;
    telemetry_pack(&t, b);
    CHECK(telemetry_unpack(b, sizeof b, &back) && back.hmsl_mm == -2500);
}

/* Telemetry is sent every hb_flight_ms from the start of one frame to the
 * next, however long the blocking send takes (bench: ~38 ms, which a plain
 * osDelay(period) added to every period: 138 ms, 7.2 Hz instead of 10). */
static void test_telemetry_keeps_its_period_through_a_slow_send(void) {
    uint32_t now = 5000, next = now, starts[6];
    for (int i = 0; i < 6; ++i) {
        now += telemetry_wait_ms(now, &next, 100);
        starts[i] = now;
        now += 38; /* the send blocks until TxDone */
    }
    for (int i = 1; i < 6; ++i) {
        CHECK(starts[i] - starts[i - 1] == 100);
    }
    CHECK(starts[0] == 5100);
}

static void test_telemetry_late_send_restarts_without_a_burst(void) {
    uint32_t now = 0, next = 0;
    now += telemetry_wait_ms(now, &next, 100); /* frame at 100 */
    now += 250;                                /* a send overran: now 350 */
    CHECK(telemetry_wait_ms(now, &next, 100) == 0); /* send again at once */
    CHECK(next == 350);
    now += 38; /* 388: then back on a 100 ms grid from 350 */
    CHECK(telemetry_wait_ms(now, &next, 100) == 62);
    /* A shorter period (new settings) never waits longer than it. */
    next = 10000;
    CHECK(telemetry_wait_ms(500, &next, 50) == 50 && next == 550);
    /* The tick counter wraps (49.7 days): still 100 ms apart. */
    now = 0xFFFFFFC0U;
    next = now;
    now += telemetry_wait_ms(now, &next, 100);
    CHECK(now == 0x24U);
}

int main(void) {
    test_status_round_trip_and_layout();
    test_telemetry_round_trip_and_layout();
    test_telemetry_keeps_its_period_through_a_slow_send();
    test_telemetry_late_send_restarts_without_a_burst();
    printf("test_status_report: ok\n");
    return 0;
}
