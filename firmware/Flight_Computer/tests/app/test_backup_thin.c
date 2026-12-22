/*
 * backup_thin: the NAND backup keeps IMU samples at about 1 kHz, whatever
 * the ODR, and every other record.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "backup_thin.h"
#include "emmc_log.h"

#define CHECK(c)                                                    \
    do {                                                            \
        if (!(c)) {                                                 \
            fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #c); \
            exit(1);                                                \
        }                                                           \
    } while (0)

static bool keep_imu(backup_thin_t* b, uint32_t t_us) {
    rec_imu_t r;
    memset(&r, 0, sizeof(r));
    r.t_us = t_us;
    return backup_thin_keep(b, REC_IMU, &r, sizeof(r));
}

/* One second of IMU samples period_us apart (board time), from start. */
static unsigned kept_in_a_second(uint32_t start, uint32_t period_us,
                                 uint32_t* max_gap) {
    backup_thin_t b;
    backup_thin_init(&b);
    unsigned kept = 0;
    uint32_t last = 0;
    *max_gap = 0;
    for (uint32_t t = start; t - start < 1000000U; t += period_us) {
        if (keep_imu(&b, t)) {
            if (kept && t - last > *max_gap) {
                *max_gap = t - last;
            }
            last = t;
            kept++;
        }
    }
    return kept;
}

static void test_imu_is_kept_at_about_1khz_at_every_odr(void) {
    uint32_t gap;
    /* The board's measured IMU periods (rate = 1.055 x ODR). */
    const uint32_t fast[] = {569, 284, 142, 150, 600};
    for (unsigned i = 0; i < sizeof(fast) / sizeof(fast[0]); ++i) {
        unsigned n = kept_in_a_second(5000, fast[i], &gap);
        CHECK(n >= 990 && n <= 1001);
        CHECK(gap < 1000U + fast[i] + 1U); /* never a hole */
    }
    /* Slower than 1 kHz: every sample. */
    CHECK(kept_in_a_second(5000, 1138, &gap) == 879);
    CHECK(kept_in_a_second(5000, 9615, &gap) == 105);
}

static void test_first_sample_is_kept_and_wrap_is_harmless(void) {
    backup_thin_t b;
    backup_thin_init(&b);
    CHECK(keep_imu(&b, 0xFFFFFE00U)); /* first one, just before the wrap */
    CHECK(!keep_imu(&b, 0xFFFFFF00U));
    CHECK(keep_imu(&b, 0x00000200U)); /* 1024 us later, across the wrap */
    CHECK(!keep_imu(&b, 0x00000300U));
}

static void test_a_gap_restarts_without_a_burst(void) {
    backup_thin_t b;
    backup_thin_init(&b);
    CHECK(keep_imu(&b, 1000));
    /* The sensors stop for a second (a resync, a chip retry). */
    CHECK(keep_imu(&b, 1001000));
    CHECK(!keep_imu(&b, 1001284)); /* back to 1 kHz, no catch-up */
    CHECK(!keep_imu(&b, 1001568));
    CHECK(!keep_imu(&b, 1001852));
    CHECK(keep_imu(&b, 1002136));
}

static void test_every_other_record_is_kept(void) {
    backup_thin_t b;
    backup_thin_init(&b);
    CHECK(keep_imu(&b, 1000));
    uint8_t data[64] = {0};
    const uint8_t types[] = {REC_HIGHG,       REC_BARO,
                             REC_GNSS,        REC_HEALTH,
                             REC_EVENT,       EMMC_REC_SESSION_START,
                             EMMC_REC_STATE,  EMMC_REC_SESSION_END,
                             EMMC_REC_DROPPED};
    for (int rep = 0; rep < 50; ++rep) {
        for (unsigned i = 0; i < sizeof(types); ++i) {
            CHECK(backup_thin_keep(&b, types[i], data, 8));
        }
    }
    /* An IMU record too short to hold a time is kept, not guessed at. */
    CHECK(backup_thin_keep(&b, REC_IMU, data, 2));
    CHECK(backup_thin_keep(NULL, REC_IMU, data, sizeof(rec_imu_t)));
}

int main(void) {
    test_imu_is_kept_at_about_1khz_at_every_odr();
    test_first_sample_is_kept_and_wrap_is_harmless();
    test_a_gap_restarts_without_a_burst();
    test_every_other_record_is_kept();
    puts("backup_thin: all tests passed");
    return 0;
}
