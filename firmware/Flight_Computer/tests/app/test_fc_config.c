/* fc_config: defaults, checks, the blob, and finding the newest record. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "emmc_log.h"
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
    CHECK(c.radio_sf == 9 && c.radio_bw_hz == 500000 && c.hb_flight_ms == 200);
    /* The defaults by hand (DS 6.1.4): 51 B at SF9/500 kHz, CR 4/5, 8
     * symbols: 1.024 ms symbols, ceil((408 - 36 + 44) / 36) = 12 blocks,
     * (12.25 + 8 + 12 x 5) x 1024 us = 82.176 ms; 41 % of 200 ms. The
     * fastest allowed: 82.176 / 0.8 = 102.7 ms. */
    CHECK(fc_config_time_on_air_us(&c, 51) == 82176);
    CHECK(fc_config_check(&c) == 0);
    c.hb_flight_ms = 103;
    CHECK(fc_config_check(&c) == 0);
    c.hb_flight_ms = 102;
    CHECK(fc_config_check(&c) == 10);
    /* Independent: 51 B at SF7/500 kHz, CR 4/5, 8 symbols:
     * (12.25 + 8 + 16 x 5) x 256 us. And the C++ helper's tested values
     * (test_sx1262_setup): SF9/125 kHz, 14 B. */
    c = fc_config_defaults();
    c.radio_sf = 7;
    CHECK(fc_config_time_on_air_us(&c, 51) == 25664);
    fc_config_t sf9 = c;
    sf9.radio_sf = 9;
    sf9.radio_bw_hz = 125000;
    CHECK(fc_config_time_on_air_us(&sf9, 14) == 164864);
    sf9.radio_sf = 12; /* LDRO on */
    CHECK(fc_config_time_on_air_us(&sf9, 10) == 991232);

    CHECK(fc_config_check(&c) == 0);
    c.hb_flight_ms = 50; /* SF7: 26 ms of 50: 51 % */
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
    /* The defaults: the IMU at its top 6667 Hz (1010), from the FIFO,
     * +-16 g and +-4000 dps, batched at the rate the sensors_core tests
     * drive their fake IMU; the rest the old constants (0x37, ...). */
    fc_config_t c = fc_config_defaults();
    sensors_settings_t s = sensors_settings(&c);
    CHECK(c.imu_odr_hz == 6667);
    CHECK(s.imu_ctrl1_xl == 0xA4 && s.imu_ctrl2_g == 0xA1);
    CHECK(s.imu_period_us == SENSORS_IMU_PERIOD_US);
    CHECK(s.imu_batch == SENSORS_IMU_BATCH);
    /* 1666 Hz (1000) is a choice: a wake about every 2 ms (3 samples,
     * 1.8 ms), not one per sample. */
    fc_config_t mid = c;
    mid.imu_odr_hz = 1666;
    s = sensors_settings(&mid);
    CHECK(s.imu_ctrl1_xl == 0x84 && s.imu_ctrl2_g == 0x81);
    CHECK(s.imu_period_us == 600 && s.imu_batch == 3);
    fc_config_t r = c;
    const uint16_t odrs[] = {26, 104, 208, 416, 833, 3332, 6667};
    const uint32_t batches[] = {1, 1, 1, 1, 2, 7, 13};
    for (unsigned i = 0; i < sizeof(odrs) / sizeof(odrs[0]); ++i) {
        r.imu_odr_hz = odrs[i];
        CHECK(sensors_settings(&r).imu_batch == batches[i]);
    }
    s = sensors_settings(&c);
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
    /* The old 833 Hz is still a choice, two samples per wake (2.4 ms). */
    c.imu_odr_hz = 833;
    s = sensors_settings(&c);
    CHECK((s.imu_ctrl1_xl >> 4) == 7 && s.imu_period_us == 1200);
    CHECK(s.imu_batch == 2);
}

static void test_detection_settings(void) {
    fc_config_t d = fc_config_defaults();
    /* The defaults are flight_detect's, in the settings' units. */
    sensors_settings_t s = sensors_settings(&d);
    flight_detect_params_t p = flight_detect_defaults();
    CHECK(memcmp(&s.detect, &p, sizeof p) == 0);
    /* Each field converts to its own parameter. */
    fc_config_t c = d;
    c.det_launch_mg = 3100;
    c.det_launch_ms = 250;
    c.det_launch_alt_m = 45;
    c.det_apogee_min_ms = 12000;
    c.det_apogee_drop_m = 7;
    c.det_apogee_hold_ms = 800;
    c.det_landing_band_m = 4;
    c.det_landing_still_s = 9;
    CHECK(fc_config_check(&c) == 0);
    s = sensors_settings(&c);
    CHECK(
        s.detect.launch_accel_mg == 3100 &&
        s.detect.launch_accel_us == 250000 && s.detect.launch_alt_cm == 4500 &&
        s.detect.apogee_min_us == 12000000 && s.detect.apogee_drop_cm == 700 &&
        s.detect.apogee_hold_us == 800000 && s.detect.landing_band_cm == 400 &&
        s.detect.landing_still_us == 9000000);
    /* ... and survives the blob. */
    uint8_t blob[FC_CONFIG_SIZE];
    fc_config_t back;
    fc_config_pack(&c, blob);
    CHECK(fc_config_unpack(blob, sizeof blob, &back) &&
          fc_config_equal(&c, &back) && back.det_apogee_min_ms == 12000 &&
          back.det_landing_still_s == 9);
    /* Checks: each field's own range, and a launch threshold the accel can
     * reach (a 2 g range saturates below 2.5 g). */
    c = d;
    c.det_launch_mg = 1000; /* the pad's own 1 g */
    CHECK(fc_config_check(&c) == 20);
    c = d;
    c.imu_accel_fs_g = 2;
    CHECK(fc_config_check(&c) == 20);
    c.det_launch_mg = 1900;
    CHECK(fc_config_check(&c) == 0);
    c = d;
    c.det_launch_ms = 5;
    CHECK(fc_config_check(&c) == 21);
    c = d;
    c.det_launch_alt_m = 2000;
    CHECK(fc_config_check(&c) == 22);
    c = d;
    c.det_apogee_min_ms = 60001;
    CHECK(fc_config_check(&c) == 23);
    c = d;
    c.det_apogee_drop_m = 0;
    CHECK(fc_config_check(&c) == 24);
    c = d;
    c.det_apogee_hold_ms = 10;
    CHECK(fc_config_check(&c) == 25);
    c = d;
    c.det_landing_band_m = 0;
    CHECK(fc_config_check(&c) == 26);
    c = d;
    c.det_landing_still_s = 0;
    CHECK(fc_config_check(&c) == 27);
}

/* An older version's blob from d, as that firmware and GUI wrote it: the 18
 * fields before the role (34 B), the role, then version 3's detection. */
static size_t old_blob(const fc_config_t* d, uint8_t version, uint8_t role,
                       uint8_t out[FC_CONFIG_MAX_SIZE]) {
    uint8_t v4[FC_CONFIG_SIZE];
    size_t n = version == 3 ? FC_CONFIG_V3_SIZE : FC_CONFIG_V2_SIZE;
    fc_config_pack(d, v4);
    memcpy(out, v4, 38);
    out[0] = version;
    out[2] = (uint8_t)n;
    out[38] = role;
    memcpy(out + 39, v4 + 38, n - 39U - 4U);
    uint32_t crc = emmc_log_crc32(out, n - 4U);
    for (size_t i = 0; i < 4; ++i)
        out[n - 4U + i] = (uint8_t)(crc >> (8U * i));
    return n;
}

/* Version 3 (with the role byte): every setting survives the update, also
 * from a flash record, whichever role was saved. */
static void test_version_3_blob_still_reads(void) {
    fc_config_t d = fc_config_defaults(), back;
    d.radio_freq_hz = 903500000UL;
    d.baro_osr = 1024;
    d.det_launch_mg = 3100;     /* the field right after the role */
    d.det_landing_still_s = 77; /* the last one */
    for (uint8_t role = 0; role < 2; ++role) {
        uint8_t v3[FC_CONFIG_MAX_SIZE], sector[2 * FC_CONFIG_RECORD];
        CHECK(old_blob(&d, 3, role, v3) == 56);
        memset(&back, 0x5A, sizeof back);
        CHECK(fc_config_unpack(v3, sizeof v3, &back));
        CHECK(fc_config_equal(&back, &d));
        memset(sector, 0xFF, sizeof sector);
        const uint8_t head[8] = {0x46, 0x43, 0x43, 0x46, 7, 0, 0, 0};
        memcpy(sector, head, 8);
        memcpy(sector + 8, v3, sizeof v3);
        uint32_t seq = 0;
        size_t next = 0;
        CHECK(fc_config_find(sector, sizeof sector, NULL, &back, &seq, &next));
        CHECK(seq == 7 && next == 1 && fc_config_equal(&back, &d));
    }
}

/* Version 2 (before the detection fields): still read, with detection at its
 * defaults, from USB and from an old flash record. */
static void test_version_2_blob_still_reads(void) {
    fc_config_t d = fc_config_defaults();
    d.radio_tx_dbm = 10; /* someone's saved setting */
    uint8_t v2[FC_CONFIG_MAX_SIZE];
    CHECK(old_blob(&d, 2, 0, v2) == 43);
    fc_config_t back;
    memset(&back, 0x5A, sizeof back);
    CHECK(fc_config_unpack(v2, sizeof v2, &back));
    CHECK(back.radio_tx_dbm == 10 && fc_config_equal(&back, &d));
    v2[8] ^= 1;
    CHECK(!fc_config_unpack(v2, sizeof v2, &back)); /* its CRC still counts */
    v2[8] ^= 1;
    v2[2] = FC_CONFIG_SIZE; /* a v2 that claims v4's size */
    CHECK(!fc_config_unpack(v2, sizeof v2, &back));
    v2[2] = FC_CONFIG_V2_SIZE;
    /* An old flash record: magic, sequence, the 43 B blob, erased padding */
    uint8_t sector[2 * FC_CONFIG_RECORD];
    memset(sector, 0xFF, sizeof sector);
    const uint8_t head[8] = {0x46, 0x43, 0x43, 0x46, 7, 0, 0, 0};
    memcpy(sector, head, 8);
    memcpy(sector + 8, v2, FC_CONFIG_V2_SIZE);
    uint32_t seq = 0;
    size_t next = 0;
    CHECK(fc_config_find(sector, sizeof sector, NULL, &back, &seq, &next));
    CHECK(seq == 7 && next == 1 && back.radio_tx_dbm == 10 &&
          back.det_launch_mg == 2500);
}

int main(void) {
    test_sensor_registers_from_the_settings();
    test_detection_settings();
    test_version_2_blob_still_reads();
    test_version_3_blob_still_reads();
    test_defaults_are_allowed_and_round_trip();
    test_check_names_the_first_bad_field();
    test_telemetry_rate_fits_the_modulation();
    test_newest_record_wins_and_torn_slots_are_skipped();
    test_unreadable_slot_is_skipped();
    printf("test_fc_config: ok\n");
    return 0;
}
