#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "dev_ism330dhcx.h"
#include "fake_regs.h"

#define CHECK(c)                                                    \
    do {                                                            \
        if (!(c)) {                                                 \
            fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #c); \
            exit(1);                                                \
        }                                                           \
    } while (0)

/* A chip that answers WHO_AM_I and finishes its reset after two reads. */
static void healthy(fake_regs_t* f) {
    fake_regs_init(f, false);
    f->regs[0x0F] = 0x6B;
    f->self_clear_reg = 0x12;
    f->self_clear_bits = 0x01;
    f->clear_after_reads = 2;
}

static void test_init_writes_the_datasheet_configuration(void) {
    fake_regs_t f;
    healthy(&f);
    dev_bus_t bus = fake_regs_bus(&f);
    CHECK(ism330_init(&bus) == DEV_OK);
    /* Reset first, then the configuration in this order (DS13012 Rev 7). */
    static const uint8_t reg[] = {0x12, 0x12, 0x13, 0x10, 0x11, 0x0B, 0x0D};
    static const uint8_t val[] = {0x01, 0x44, 0x04, 0x74, 0x71, 0x80, 0x01};
    CHECK(f.writes == sizeof(reg));
    for (unsigned i = 0; i < sizeof(reg); ++i) {
        CHECK(f.write_reg[i] == reg[i]);
        CHECK(f.write_val[i] == val[i]);
    }
    CHECK(f.delays_ms >= 1);
}

static void test_wrong_identity_is_refused_before_any_write(void) {
    fake_regs_t f;
    healthy(&f);
    f.regs[0x0F] = 0x6A;
    dev_bus_t bus = fake_regs_bus(&f);
    CHECK(ism330_init(&bus) == DEV_ERR_ID);
    CHECK(f.writes == 0);
}

static void test_dead_bus_reads_ff_and_is_refused(void) {
    fake_regs_t f;
    fake_regs_init(&f, false);
    memset(f.regs, 0xFF, sizeof(f.regs));
    dev_bus_t bus = fake_regs_bus(&f);
    CHECK(ism330_init(&bus) == DEV_ERR_ID);
}

static void test_reset_that_never_finishes_times_out(void) {
    fake_regs_t f;
    healthy(&f);
    f.clear_after_reads = 0; /* SW_RESET stays set */
    dev_bus_t bus = fake_regs_bus(&f);
    CHECK(ism330_init(&bus) == DEV_ERR_TIMEOUT);
    CHECK(f.writes == 1); /* only the reset itself */
}

static void test_register_that_does_not_read_back_fails(void) {
    fake_regs_t f;
    healthy(&f);
    f.stuck[0x10] = 0x0F; /* low bits of CTRL1_XL ignore writes */
    f.regs[0x10] = 0x0A;
    dev_bus_t bus = fake_regs_bus(&f);
    CHECK(ism330_init(&bus) == DEV_ERR_VERIFY);
}

static void test_bus_error_is_reported(void) {
    fake_regs_t f;
    healthy(&f);
    f.fail_after = 3;
    dev_bus_t bus = fake_regs_bus(&f);
    CHECK(ism330_init(&bus) == DEV_ERR_BUS);
}

static void test_read_decodes_the_burst(void) {
    fake_regs_t f;
    healthy(&f);
    /* 20h..2Dh: temp 0x0100 (+1 degC), gyro x/y/z, accel x/y/z,
     * little-endian, two's complement. */
    static const uint8_t out[14] = {0x00, 0x01, 0x34, 0x12, 0xCC, 0xED, 0x00,
                                    0x80, 0xFF, 0x7F, 0x01, 0x00, 0x00, 0xF8};
    memcpy(&f.regs[0x20], out, sizeof(out));
    dev_bus_t bus = fake_regs_bus(&f);
    ism330_sample_t s;
    CHECK(ism330_read(&bus, &s) == DEV_OK);
    CHECK(s.temp == 256);
    CHECK(s.gyro[0] == 0x1234);
    CHECK(s.gyro[1] == -0x1234);
    CHECK(s.gyro[2] == -32768);
    CHECK(s.accel[0] == 32767);
    CHECK(s.accel[1] == 1);
    CHECK(s.accel[2] == -2048); /* -2048 x 0.488 mg = -1.0 g */
    CHECK(f.transfers == 1);    /* one burst, not 7 reads */
}

/* The FIFO path: the base configuration, then both sensors batched at the
 * ODR (FIFO_CTRL3) in Continuous mode (FIFO_CTRL4), each verified. */
static void test_fifo_init_batches_both_at_the_odr(void) {
    fake_regs_t f;
    healthy(&f);
    f.fifo = true;
    dev_bus_t bus = fake_regs_bus(&f);
    CHECK(ism330_init_fifo(&bus, 0xA4, 0xA1) == DEV_OK);
    static const uint8_t reg[] = {0x12, 0x12, 0x13, 0x10, 0x11,
                                  0x0B, 0x0D, 0x09, 0x0A};
    static const uint8_t val[] = {0x01, 0x44, 0x04, 0xA4, 0xA1,
                                  0x80, 0x01, 0xAA, 0x06};
    CHECK(f.writes == sizeof(reg));
    for (unsigned i = 0; i < sizeof(reg); ++i) {
        CHECK(f.write_reg[i] == reg[i]);
        CHECK(f.write_val[i] == val[i]);
    }
    /* Different rates for the two: each nibble its own sensor's. */
    healthy(&f);
    f.fifo = true;
    CHECK(ism330_init_fifo(&bus, 0x84, 0x91) == DEV_OK);
    CHECK(f.regs[0x09] == 0x98);
}

static void test_fifo_words_status_and_reset(void) {
    fake_regs_t f;
    healthy(&f);
    f.fifo = true;
    dev_bus_t bus = fake_regs_bus(&f);
    CHECK(ism330_init_fifo(&bus, 0xA4, 0xA1) == DEV_OK);
    const int16_t g[3] = {1, -2, 300}, a[3] = {-32768, 0, 32767};
    fake_regs_fifo_push(&f, ISM330_TAG_GYRO, 3, g);
    fake_regs_fifo_push(&f, ISM330_TAG_ACCEL, 3, a);
    uint16_t words = 0;
    int overrun = 1;
    CHECK(ism330_fifo_status(&bus, &words, &overrun) == DEV_OK);
    CHECK(words == 2 && !overrun);
    ism330_fifo_word_t w;
    CHECK(ism330_fifo_burst(&bus, &w, 1) == DEV_OK);
    CHECK(w.tag == ISM330_TAG_GYRO && w.cnt == 3);
    CHECK(w.xyz[0] == 1 && w.xyz[1] == -2 && w.xyz[2] == 300);
    CHECK(ism330_fifo_burst(&bus, &w, 1) == DEV_OK);
    CHECK(w.tag == ISM330_TAG_ACCEL && w.cnt == 3);
    CHECK(w.xyz[0] == -32768 && w.xyz[2] == 32767);
    CHECK(ism330_fifo_status(&bus, &words, &overrun) == DEV_OK);
    CHECK(words == 0);
    /* Over 10 bits of count: DIFF_FIFO[9:8] is in FIFO_STATUS2. */
    for (int i = 0; i < 300; ++i)
        fake_regs_fifo_push(&f, ISM330_TAG_GYRO, 0, g);
    CHECK(ism330_fifo_status(&bus, &words, &overrun) == DEV_OK);
    CHECK(words == 300 && !overrun);
    /* Full: the oldest is overwritten and the overrun reported. */
    for (int i = 0; i < 200; ++i)
        fake_regs_fifo_push(&f, ISM330_TAG_ACCEL, 0, a);
    CHECK(ism330_fifo_status(&bus, &words, &overrun) == DEV_OK);
    CHECK(words == ISM330_FIFO_WORDS && overrun);
    /* Bypass then Continuous: empty, and batching again. */
    CHECK(ism330_fifo_reset(&bus) == DEV_OK);
    CHECK(f.regs[0x0A] == 0x06);
    CHECK(ism330_fifo_status(&bus, &words, &overrun) == DEV_OK);
    CHECK(words == 0 && !overrun);
    fake_regs_fifo_push(&f, ISM330_TAG_GYRO, 1, g);
    CHECK(ism330_fifo_status(&bus, &words, &overrun) == DEV_OK);
    CHECK(words == 1);
    /* The temperature alone, from OUT_TEMP_L/H. */
    f.regs[0x20] = 0x34;
    f.regs[0x21] = 0xF2;
    int16_t t = 0;
    CHECK(ism330_read_temp(&bus, &t) == DEV_OK && t == (int16_t)0xF234);
    /* A dead bus is reported, not read as an empty FIFO. */
    f.fail_after = (int)f.transfers;
    CHECK(ism330_fifo_status(&bus, &words, &overrun) == DEV_ERR_BUS);
    CHECK(ism330_fifo_burst(&bus, &w, 1) == DEV_ERR_BUS);
    CHECK(ism330_fifo_reset(&bus) == DEV_ERR_BUS);
}

/* Every word waiting, in one frame: the chip rolls the address back from
 * FIFO_DATA_OUT_Z_H (7Eh) to FIFO_DATA_OUT_TAG (78h) after each word. */
static void test_fifo_burst_reads_many_words_in_one_frame(void) {
    fake_regs_t f;
    healthy(&f);
    f.fifo = true;
    dev_bus_t bus = fake_regs_bus(&f);
    CHECK(ism330_init_fifo(&bus, 0x84, 0x81) == DEV_OK);
    for (int16_t k = 0; k < 5; ++k) {
        const int16_t v[3] = {k, (int16_t)-k, (int16_t)(1000 + k)};
        fake_regs_fifo_push(&f, k & 1 ? ISM330_TAG_ACCEL : ISM330_TAG_GYRO,
                            (uint8_t)(k / 2), v);
    }
    ism330_fifo_word_t w[ISM330_BURST_MAX];
    unsigned before = f.transfers;
    CHECK(ism330_fifo_burst(&bus, w, 5) == DEV_OK);
    CHECK(f.transfers == before + 1U); /* one chip-select frame */
    for (int k = 0; k < 5; ++k) {
        CHECK(w[k].tag == (k & 1 ? ISM330_TAG_ACCEL : ISM330_TAG_GYRO));
        CHECK(w[k].cnt == k / 2);
        CHECK(w[k].xyz[0] == k && w[k].xyz[1] == -k && w[k].xyz[2] == 1000 + k);
    }
    CHECK(f.fifo_n == 0);
    /* The largest burst, and nothing more than asked is popped. */
    const int16_t g[3] = {7, 8, 9};
    for (unsigned k = 0; k < ISM330_BURST_MAX + 3U; ++k)
        fake_regs_fifo_push(&f, ISM330_TAG_GYRO, 0, g);
    CHECK(ism330_fifo_burst(&bus, w, ISM330_BURST_MAX) == DEV_OK);
    CHECK(w[ISM330_BURST_MAX - 1U].xyz[2] == 9 && f.fifo_n == 3);
    /* Zero words: no frame at all. Too many, or no buffer: refused. */
    before = f.transfers;
    CHECK(ism330_fifo_burst(&bus, w, 0) == DEV_OK && f.transfers == before);
    CHECK(ism330_fifo_burst(&bus, w, ISM330_BURST_MAX + 1U) == DEV_ERR_PARAM);
    CHECK(ism330_fifo_burst(&bus, NULL, 1) == DEV_ERR_PARAM);
    CHECK(ism330_fifo_burst(NULL, w, 1) == DEV_ERR_PARAM);
    f.fail_after = (int)f.transfers;
    CHECK(ism330_fifo_burst(&bus, w, 1) == DEV_ERR_BUS);
}

static void test_missing_arguments_are_refused(void) {
    CHECK(ism330_init(NULL) == DEV_ERR_PARAM);
    fake_regs_t f;
    healthy(&f);
    dev_bus_t bus = fake_regs_bus(&f);
    CHECK(ism330_read(&bus, NULL) == DEV_ERR_PARAM);
}

int main(void) {
    test_init_writes_the_datasheet_configuration();
    test_wrong_identity_is_refused_before_any_write();
    test_dead_bus_reads_ff_and_is_refused();
    test_reset_that_never_finishes_times_out();
    test_register_that_does_not_read_back_fails();
    test_bus_error_is_reported();
    test_read_decodes_the_burst();
    test_fifo_init_batches_both_at_the_odr();
    test_fifo_words_status_and_reset();
    test_fifo_burst_reads_many_words_in_one_frame();
    test_missing_arguments_are_refused();
    puts("ism330dhcx: all tests passed");
    return 0;
}
