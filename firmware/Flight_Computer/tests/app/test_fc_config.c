/* fc_config: defaults, checks, the blob, and finding the newest record. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fc_config.h"
#include "sensors_core.h"

#define CHECK(c)                                                    \
    do {                                                            \
        if (!(c)) {                                                 \
            fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #c); \
            exit(1);                                                \
        }                                                           \
    } while (0)

static void test_defaults_are_allowed_and_round_trip(void) {
    fc_config_t d = fc_config_defaults(), back;
    uint8_t blob[FC_CONFIG_SIZE];
    CHECK(fc_config_check(&d) == 0);
    fc_config_pack(&d, blob);
    CHECK(fc_config_unpack(blob, sizeof blob, &back));
    CHECK(fc_config_equal(&d, &back));
    memset(&back, 0x5A, sizeof back); /* garbage in the padding too */
    CHECK(fc_config_unpack(blob, sizeof blob, &back) &&
          fc_config_equal(&d, &back));
    blob[10] ^= 1; /* any flipped bit: the CRC refuses it */
    CHECK(!fc_config_unpack(blob, sizeof blob, &back));
    CHECK(!fc_config_unpack(blob, sizeof blob - 1, &back));
}

static void test_check_names_the_first_bad_field(void) {
    fc_config_t c = fc_config_defaults();
    c.radio_freq_hz = 927950000UL; /* 125 kHz wide: spills past 928 MHz */
    CHECK(fc_config_check(&c) == 1);
    c = fc_config_defaults();
    c.radio_bw_hz = 62500; /* time-on-air knows 125/250/500 kHz only */
    CHECK(fc_config_check(&c) == 3);
    c = fc_config_defaults();
    c.hb_idle_ms = 500; /* Idle needs at least 1 s */
    CHECK(fc_config_check(&c) == 9);
    c = fc_config_defaults();
    c.highg_odr_hz = 1000; /* not a normal-mode rate on the H3LIS100DL */
    CHECK(fc_config_check(&c) == 17);
    c.radio_sf = 5; /* two bad: the first is named */
    CHECK(fc_config_check(&c) == 2);
}

static void test_telemetry_rate_fits_the_modulation(void) {
    fc_config_t c = fc_config_defaults();
    CHECK(c.radio_sf == 7 && c.radio_bw_hz == 500000 && c.hb_flight_ms == 100);
    /* Independent: SX1262 DS 6.1.4 by hand, 51 B at SF7/500 kHz, CR 4/5,
     * 8 symbols: (12.25 + 8 + 16 x 5) x 256 us. And the C++ helper's
     * tested values (test_sx1262_setup): SF9/125 kHz, 14 B. */
    CHECK(fc_config_time_on_air_us(&c, 51) == 25664);
    fc_config_t sf9 = c;
    sf9.radio_sf = 9;
    sf9.radio_bw_hz = 125000;
    CHECK(fc_config_time_on_air_us(&sf9, 14) == 164864);
    sf9.radio_sf = 12; /* LDRO on */
    CHECK(fc_config_time_on_air_us(&sf9, 10) == 991232);

    CHECK(fc_config_check(&c) == 0);
    c.hb_flight_ms = 50; /* 26 ms of 50: 51 % */
    CHECK(fc_config_check(&c) == 0);
    c.hb_flight_ms = 49; /* under the floor */
    CHECK(fc_config_check(&c) == 10);
    c = fc_config_defaults();
    c.radio_sf = 9;
    c.radio_bw_hz = 125000; /* 329 ms a frame */
    c.hb_flight_ms = 411;   /* 80.0 %: allowed */
    CHECK(fc_config_check(&c) == 0);
    c.hb_flight_ms = 410; /* 80.2 %: refused, named as the interval */
    CHECK(fc_config_check(&c) == 10);
}

static void test_newest_record_wins_and_torn_slots_are_skipped(void) {
    static uint8_t sector[8 * FC_CONFIG_RECORD];
    fc_config_t a = fc_config_defaults(), b = a, got;
    uint32_t seq;
    size_t next;
    memset(sector, 0xFF, sizeof sector);
    CHECK(!fc_config_find(sector, sizeof sector, NULL, &got, &seq, &next));
    CHECK(next == 0);
    b.radio_tx_dbm = 10;
    fc_config_record(&a, 1, sector);
    fc_config_record(&b, 2, sector + FC_CONFIG_RECORD);
    CHECK(fc_config_find(sector, sizeof sector, NULL, &got, &seq, &next));
    CHECK(seq == 2 && got.radio_tx_dbm == 10 && next == 2);
    /* A torn third write: garbage where a record was going. */
    memset(sector + 2 * FC_CONFIG_RECORD, 0x5A, 20);
    CHECK(fc_config_find(sector, sizeof sector, NULL, &got, &seq, &next));
    CHECK(seq == 2 && next == 3); /* the next write goes past the torn one */
    memset(sector + 3 * FC_CONFIG_RECORD, 0x5A, 5 * FC_CONFIG_RECORD);
    CHECK(fc_config_find(sector, sizeof sector, NULL, &got, &seq, &next));
    CHECK(seq == 2 && next == 8); /* no erased slot left: "full" */
}

static bool not_slot_1(size_t slot) {
    return slot != 1;
}

static void test_unreadable_slot_is_skipped(void) {
    static uint8_t sector[4 * FC_CONFIG_RECORD];
    fc_config_t a = fc_config_defaults(), b = a, got;
    uint32_t seq;
    size_t next;
    memset(sector, 0xFF, sizeof sector);
    b.radio_tx_dbm = 10;
    fc_config_record(&a, 1, sector);
    fc_config_record(&b, 2, sector + FC_CONFIG_RECORD);
    CHECK(fc_config_find(sector, sizeof sector, not_slot_1, &got, &seq, &next));
    CHECK(seq == 1 && got.radio_tx_dbm == 22 && next == 2);
}

static void test_sensor_registers_from_the_settings(void) {
    /* The defaults: the IMU at its top ODR, 6667 Hz (1010), +-16 g and
     * +-4000 dps as before; the rest the old constants (0x37, ...). */
    fc_config_t c = fc_config_defaults();
    sensors_settings_t s = sensors_settings(&c);
    CHECK(s.imu_ctrl1_xl == 0xA4 && s.imu_ctrl2_g == 0xA1);
    CHECK(s.imu_period_us == SENSORS_IMU_PERIOD_US);
    CHECK(s.imu_batch == SENSORS_IMU_BATCH);
    CHECK(s.highg_ctrl1 == 0x37 &&
          s.highg_period_us == SENSORS_HIGHG_PERIOD_US);
    CHECK(s.baro_osr_step == 4 && s.baro_step_us == SENSORS_BARO_STEP_US);
    /* 104 Hz, +-4 g, 250 dps; high-g 50 Hz; OSR 512 (datasheet codes). */
    c.imu_odr_hz = 104;
    c.imu_accel_fs_g = 4;
    c.imu_gyro_fs_dps = 250;
    c.highg_odr_hz = 50;
    c.baro_osr = 512;
    s = sensors_settings(&c);
    CHECK(s.imu_ctrl1_xl == 0x48 && s.imu_ctrl2_g == 0x40);
    CHECK(s.imu_period_us == 9615 && s.imu_batch == 1);
    CHECK(s.highg_ctrl1 == 0x27 && s.highg_period_us == 20000);
    CHECK(s.baro_osr_step == 1 && s.baro_step_us == 1170); /* its maximum */
    /* The old 833 Hz is still a choice, one sample per wake. */
    c.imu_odr_hz = 833;
    s = sensors_settings(&c);
    CHECK((s.imu_ctrl1_xl >> 4) == 7 && s.imu_period_us == 1200);
    CHECK(s.imu_batch == 1);
}

int main(void) {
    test_sensor_registers_from_the_settings();
    test_defaults_are_allowed_and_round_trip();
    test_check_names_the_first_bad_field();
    test_telemetry_rate_fits_the_modulation();
    test_newest_record_wins_and_torn_slots_are_skipped();
    test_unreadable_slot_is_skipped();
    printf("test_fc_config: ok\n");
    return 0;
}
