/*
 * sensors_core under a virtual clock: the test plays the RTOS task (wakes on
 * data-ready edges or on the core's next deadline) against fake chips.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fake_baro.h"
#include "fake_regs.h"
#include "sensors_core.h"

#define CHECK(c)                                                    \
    do {                                                            \
        if (!(c)) {                                                 \
            fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #c); \
            exit(1);                                                \
        }                                                           \
    } while (0)

typedef struct {
    unsigned n[3];
    rec_imu_t imu;
    rec_highg_t highg;
    rec_baro_t baro;
    uint32_t last_t[3];
    int non_monotonic;
    unsigned imu_mismatch; /* a sample stamped with another sample's edge */
} sink_t;

/* The IMU chip's truth: sample k carries k in gyro[1], and its data-ready
 * edge came at edge_t[k % N]. */
#define TRUTH 8192U
static uint32_t truth_t[TRUTH];

static void record(void* ctx, uint8_t type, const void* data, uint8_t len) {
    sink_t* s = ctx;
    int i = type - REC_IMU;
    if (i < 0 || i > 2) {
        return;
    }
    uint32_t t;
    memcpy(&t, data, sizeof(t));
    if (s->n[i] && (int32_t)(t - s->last_t[i]) <= 0) {
        s->non_monotonic++;
    }
    s->last_t[i] = t;
    s->n[i]++;
    if (type == REC_IMU && len == sizeof(rec_imu_t)) {
        memcpy(&s->imu, data, len);
        uint16_t k = (uint16_t)s->imu.gyro[1];
        if (truth_t[k % TRUTH] != t)
            s->imu_mismatch++;
    }
    if (type == REC_HIGHG && len == sizeof(rec_highg_t))
        memcpy(&s->highg, data, len);
    if (type == REC_BARO && len == sizeof(rec_baro_t))
        memcpy(&s->baro, data, len);
}

typedef struct {
    fake_regs_t imu, highg;
    fake_baro_t baro;
    sensors_core_t core;
    sink_t sink;
    uint32_t now, next_imu, next_highg, edge_highg;
    int imu_edges, highg_edges;
    uint16_t sample; /* the chip's next sample number */
    /* The board's edge ring (board_exti_ring). */
    volatile uint32_t ring[SENSORS_EDGE_RING];
    volatile uint32_t count;
    uint32_t posted;   /* edge count when EV_IMU was last raised */
    int drop_edges;    /* the next n samples raise no edge */
    int extra_edges;   /* the next n edges come with no sample */
    int edge_in_reset; /* an edge lands during the next FIFO reset */
} rig_t;

static void rig_edge(rig_t* r, uint32_t t) {
    r->ring[r->count % SENSORS_EDGE_RING] = t;
    r->count++;
}

/* One ODR tick of the IMU: a gyro and an accel word into its FIFO, and the
 * data-ready edge stamped into the ring. */
static void imu_tick(rig_t* r, uint32_t t) {
    uint16_t k = r->sample++;
    truth_t[k % TRUTH] = t;
    const int16_t gyro[3] = {1, (int16_t)k, 3};
    const int16_t accel[3] = {-2048, 0, 2048};
    /* Gyro first on even slots, accel first on odd: either order pairs. */
    uint8_t first = k & 1U ? 0x02 : 0x01, second = k & 1U ? 0x01 : 0x02;
    fake_regs_fifo_push(&r->imu, first, k & 3U, first == 1 ? gyro : accel);
    fake_regs_fifo_push(&r->imu, second, k & 3U, second == 1 ? gyro : accel);
    if (r->drop_edges > 0) {
        r->drop_edges--;
    } else {
        rig_edge(r, t);
    }
    if (r->extra_edges > 0) {
        r->extra_edges--;
        rig_edge(r, t + 1);
    }
}

static void on_imu_write(void* ctx, uint8_t reg, uint8_t value) {
    rig_t* r = ctx;
    if (reg == 0x0A && (value & 7U) == 0 && r->edge_in_reset > 0) {
        r->edge_in_reset--; /* a sample lands between Bypass and Continuous */
        imu_tick(r, r->now);
    }
}

static void rig_init(rig_t* r, uint32_t start_us) {
    memset(r, 0, sizeof(*r));
    fake_regs_init(&r->imu, false);
    r->imu.regs[0x0F] = 0x6B;
    r->imu.self_clear_reg = 0x12;
    r->imu.self_clear_bits = 0x01;
    r->imu.clear_after_reads = 1;
    r->imu.self_clear_rearm = 1;
    r->imu.fifo = true;
    r->imu.on_write = on_imu_write;
    r->imu.on_write_ctx = r;
    r->imu.regs[0x20] = 0x00; /* OUT_TEMP */
    r->imu.regs[0x21] = 0x02;
    fake_regs_init(&r->highg, true);
    r->highg.regs[0x0F] = 0x32;
    r->highg.regs[0x29] = (uint8_t)-13;
    r->highg.regs[0x2B] = 0;
    r->highg.regs[0x2D] = 64;
    memcpy(r->baro.prom, fake_baro_datasheet_prom, sizeof(r->baro.prom));
    r->baro.d1 = 9085466;
    r->baro.d2 = 8569150;
    r->core.imu_bus = fake_regs_bus(&r->imu);
    r->core.highg_bus = fake_regs_bus(&r->highg);
    r->core.baro_bus = fake_baro_bus(&r->baro);
    r->core.imu_edges.t_us = r->ring;
    r->core.imu_edges.count = &r->count;
    r->core.sink.record = record;
    r->core.sink.ctx = &r->sink;
    r->now = start_us;
    r->imu_edges = r->highg_edges = 1;
    /* The FIFO path at the chip's top ODR (6667 Hz, SENSORS_IMU_PERIOD_US),
     * set here: the default (fc_config_defaults) is lower. */
    fc_config_t top = fc_config_defaults();
    top.imu_odr_hz = 6667;
    r->core.settings = sensors_settings(&top);
    sensors_core_init(&r->core, r->now);
    r->next_imu = r->now + SENSORS_IMU_PERIOD_US;
    r->next_highg = r->now + SENSORS_HIGHG_PERIOD_US;
}

#define kWakeLatencyUs 37U /* a real task runs a little after its IRQ */

static int32_t diff(uint32_t a, uint32_t b) {
    return (int32_t)(a - b);
}

/* The IMU runs on its own clock: every tick up to t has happened. */
static void chip_until(rig_t* r, uint32_t t) {
    while (r->imu_edges && diff(r->next_imu, t) <= 0) {
        imu_tick(r, r->next_imu);
        r->next_imu += SENSORS_IMU_PERIOD_US;
    }
}

/* When the edge that raises EV_IMU comes (board_exti: every
 * SENSORS_IMU_BATCH edges), as far as the chip's schedule says. */
static uint32_t next_post(const rig_t* r) {
    uint32_t left = SENSORS_IMU_BATCH - r->count % SENSORS_IMU_BATCH;
    return r->next_imu + (left - 1U) * SENSORS_IMU_PERIOD_US;
}

/* Advance virtual time to `until`, as sensors_task does: sleep until EV_IMU
 * (every SENSORS_IMU_BATCH edges), a high-g edge or the core's next
 * deadline, wake kWakeLatencyUs after an edge, and step. The chip keeps
 * sampling during the latency. Time never runs backwards. */
static void run(rig_t* r, uint32_t until) {
    while (diff(until, r->now) > 0) {
        uint32_t wake = r->now + sensors_core_wait_us(&r->core, r->now);
        if (wake == r->now) {
            wake = r->now + 1; /* deadline due: step now, then move on */
        }
        if (r->imu_edges && diff(next_post(r), wake) < 0)
            wake = next_post(r);
        if (r->highg_edges && diff(r->next_highg, wake) < 0)
            wake = r->next_highg;
        if (diff(wake, until) > 0)
            wake = until;
        chip_until(r, wake);
        uint32_t ev = 0;
        if (r->count / SENSORS_IMU_BATCH != r->posted / SENSORS_IMU_BATCH) {
            ev |= SENSORS_EV_IMU;
            r->posted = r->count;
        }
        if (r->highg_edges && diff(r->next_highg, wake) <= 0) {
            ev |= SENSORS_EV_HIGHG;
            r->edge_highg = r->next_highg;
            r->next_highg += SENSORS_HIGHG_PERIOD_US;
        }
        uint32_t now = ev ? wake + kWakeLatencyUs : wake;
        if (diff(now, r->now) > 0)
            r->now = now;
        chip_until(r, r->now);
        sensors_core_step(&r->core, ev, r->edge_highg, r->now);
    }
}

/* Every sample the chip made has come out, or is still in its FIFO. */
static int conserved(const rig_t* r) {
    unsigned in_fifo = (r->imu.fifo_n + 1U) / 2U; /* a half-read slot too */
    return r->sink.n[0] + in_fifo == r->sample;
}

#define IMU_HZ (1000000U / SENSORS_IMU_PERIOD_US) /* 6666 */

static void test_nominal_rates_values_and_timestamps(void) {
    static rig_t r;
    rig_init(&r, 1000);
    CHECK(r.core.imu.ok && r.core.highg.ok && r.core.baro.ok);
    run(&r, 1000 + 1000000); /* one second */
    /* 6667 Hz, less what is still in the FIFO (under two batches) */
    CHECK(r.sample >= IMU_HZ && r.sample <= IMU_HZ + 1);
    CHECK(r.sink.n[0] + 2 * SENSORS_IMU_BATCH >= r.sample);
    CHECK(conserved(&r));
    CHECK(r.sink.n[1] == 400); /* 400 Hz */
    /* 110 conversions of 9.04 ms, one in ten a temperature: 99 pressures */
    CHECK(r.sink.n[2] >= 98 && r.sink.n[2] <= 99);
    CHECK(r.core.imu.missed_drdy == 0 && r.core.highg.missed_drdy == 0);
    CHECK(r.core.imu_overruns == 0 && r.core.imu_resyncs == 0);
    CHECK(r.sink.non_monotonic == 0);
    /* Values decode from the fake chips' FIFO and registers. */
    CHECK(r.sink.imu.temp == 0x0200);
    CHECK(r.sink.imu.gyro[0] == 1 && r.sink.imu.gyro[2] == 3);
    CHECK(r.sink.imu.accel[0] == -2048 && r.sink.imu.accel[2] == 2048);
    CHECK(r.sink.highg.accel[0] == -13 && r.sink.highg.accel[2] == 64);
    CHECK(r.sink.baro.temp_c100 == 2007 && r.sink.baro.pressure_pa == 100009);
    /* Every IMU sample carries its own data-ready edge time, not the time
     * of the read that drained it, nor a neighbour's. */
    CHECK(r.sink.imu_mismatch == 0);
    CHECK(r.sink.last_t[0] != r.now);
    CHECK(r.sink.highg.t_us == r.edge_highg);
    /* One wake per batch, not per sample. */
    CHECK(r.imu.fifo_popped == 2U * r.sink.n[0] + (r.core.imu_have ? 1 : 0));
}

static void test_highg_without_edges_is_read_on_timeout(void) {
    static rig_t r;
    rig_init(&r, 0);
    r.highg_edges = 0; /* DRDY level stuck high: no more rising edges */
    run(&r, 1000000);
    /* one read per 2 periods (5 ms) instead of none */
    CHECK(r.sink.n[1] >= 199 && r.sink.n[1] <= 200);
    CHECK(r.core.highg.missed_drdy == r.sink.n[1]);
    CHECK(r.sink.n[0] >= IMU_HZ - 2 * SENSORS_IMU_BATCH); /* unaffected */
}

/* The task falls 50 ms behind (more than the FIFO's 33 ms): the chip
 * overwrites its oldest words. Counted once, the FIFO is emptied and the
 * samples after it are stamped right again. */
static void test_fifo_overrun_is_counted_and_resynced(void) {
    static rig_t r;
    rig_init(&r, 0);
    run(&r, 100000);
    chip_until(&r, r.now + 50000); /* nobody drains for 50 ms */
    CHECK(r.imu.fifo_ovr_latched);
    run(&r, r.now + 50000 + 100000);
    CHECK(r.core.imu_overruns == 1);
    CHECK(r.core.imu_resyncs == 0 && r.core.imu.missed_drdy == 0);
    CHECK(r.sink.imu_mismatch == 0);
    CHECK(r.sink.non_monotonic == 0);
    CHECK(r.core.imu.ok);
    /* sampling at the full rate again afterwards */
    unsigned before = r.sink.n[0];
    run(&r, r.now + 100000);
    CHECK(r.sink.n[0] - before >= IMU_HZ / 10 - 2 * SENSORS_IMU_BATCH);
}

/* A sample whose edge never came (missed EXTI): it is stamped a period
 * after the last, counted, and the pairing starts over. */
static void test_missed_edge_is_counted_and_resynced(void) {
    static rig_t r;
    rig_init(&r, 0);
    run(&r, 100000);
    r.drop_edges = 1;
    run(&r, 200000);
    CHECK(r.core.imu.missed_drdy >= 1);
    CHECK(r.core.imu_resyncs == 1);
    unsigned bad = r.sink.imu_mismatch;
    /* Only the drain that found the unstamped sample: it resyncs at once
     * rather than waiting for the count to disagree twice. */
    CHECK(bad >= 1 && bad <= SENSORS_IMU_BATCH + 2);
    run(&r, 300000);
    CHECK(r.sink.imu_mismatch == bad); /* right again after the resync */
    /* Until then each sample wore the next one's stamp, so the guessed
     * last one can equal the first after the resync: never earlier. */
    CHECK(r.sink.non_monotonic <= 1);
}

/* An edge with no sample (a glitch on the line) would stamp every later
 * sample with the edge before its own; the count disagrees at the next
 * two drains and the pairing starts over. */
static void test_spurious_edge_is_caught_and_resynced(void) {
    static rig_t r;
    rig_init(&r, 0);
    run(&r, 100000);
    r.extra_edges = 1;
    run(&r, 200000);
    CHECK(r.core.imu_resyncs == 1);
    unsigned bad = r.sink.imu_mismatch;
    CHECK(bad <= 4 * SENSORS_IMU_BATCH);
    run(&r, 300000);
    CHECK(r.sink.imu_mismatch == bad);
}

/* A sample landing while the FIFO is being emptied may or may not be in
 * it: the sync is abandoned and tried again rather than guessed. */
static void test_edge_during_fifo_reset_retries_the_sync(void) {
    static rig_t r;
    rig_init(&r, 0);
    CHECK(r.core.imu_synced);
    r.edge_in_reset = 1;
    sensors_core_stop(&r.core);
    sensors_core_init(&r.core, r.now);
    CHECK(!r.core.imu_synced);
    run(&r, 100000);
    CHECK(r.core.imu_synced);
    CHECK(r.sink.imu_mismatch == 0 && r.sink.n[0] > 0);
}

static void test_failing_imu_is_dropped_and_recovered(void) {
    static rig_t r;
    rig_init(&r, 0);
    run(&r, 100000);
    unsigned before = r.sink.n[0];
    r.imu.fail_after = (int)r.imu.transfers; /* every IMU transfer fails */
    run(&r, 200000);
    CHECK(r.sink.n[0] == before);
    CHECK(!r.core.imu.ok);
    CHECK(r.core.imu.errors == SENSORS_MAX_ERRORS);
    CHECK(r.core.imu.last_error == DEV_ERR_BUS);
    CHECK(r.sink.n[1] > 0 && r.core.highg.ok); /* others keep going */
    r.imu.fail_after = -1;                     /* the chip comes back */
    r.imu.self_clear_reg = 0x12;
    r.imu.clear_after_reads = 1;
    run(&r, 200000 + SENSORS_RETRY_US + 100000);
    CHECK(r.core.imu.ok);
    CHECK(r.core.imu.inits == 2);
    CHECK(r.sink.n[0] > before + IMU_HZ / 20); /* sampling again */
}

static void test_wrong_chip_never_produces_and_keeps_retrying(void) {
    static rig_t r;
    memset(&r, 0, sizeof(r));
    rig_init(&r, 0);
    r.highg.regs[0x0F] = 0x00; /* now answers the wrong ID */
    r.core.highg.ok = false;
    r.core.highg.retry_at_us = 0;
    run(&r, 3 * SENSORS_RETRY_US + 1);
    CHECK(!r.core.highg.ok);
    CHECK(r.core.highg.inits >= 4);
    CHECK(r.core.highg.last_error == DEV_ERR_ID);
}

static void test_dead_baro_bus_is_reported(void) {
    static rig_t r;
    rig_init(&r, 0);
    r.baro.fail = 1;
    run(&r, 200000);
    CHECK(!r.core.baro.ok);
    CHECK(r.core.baro.last_error == DEV_ERR_BUS);
}

/* The barometer converts D2, then D1 nine times, each the datasheet's
 * 9.04 ms maximum after its command, and stamps each pressure when read. */
static void test_baro_cycle_and_spacing(void) {
    static rig_t r;
    rig_init(&r, 0);
    r.imu_edges = 0; /* wake only on the core's own deadlines */
    r.highg_edges = 0;
    uint32_t t[30];
    unsigned n = 0;
    while (n < 30) {
        unsigned before = r.sink.n[2];
        run(&r, r.now + 100);
        if (r.sink.n[2] != before)
            t[n++] = r.sink.baro.t_us;
    }
    unsigned short_gaps = 0, long_gaps = 0;
    for (unsigned i = 1; i < n; ++i) {
        uint32_t gap = t[i] - t[i - 1];
        CHECK(gap >= SENSORS_BARO_STEP_US);
        if (gap < SENSORS_BARO_STEP_US + 100)
            short_gaps++;
        else if (gap >= 2 * SENSORS_BARO_STEP_US &&
                 gap < 2 * SENSORS_BARO_STEP_US + 100)
            long_gaps++; /* a temperature conversion in between */
    }
    CHECK(short_gaps + long_gaps == n - 1);
    CHECK(long_gaps == 3); /* one in every ten conversions */
    CHECK(r.baro.converts_d2 * 9 <= r.baro.converts_d1 + 9);
}

/* Idle: both accelerometers in power-down by their datasheets' registers,
 * then a fresh init on Arm restores the full rates. */
static void test_stop_powers_down_and_init_restarts(void) {
    static rig_t r;
    rig_init(&r, 1000);
    run(&r, 101000);
    sensors_core_stop(&r.core);
    CHECK(r.imu.regs[0x10] == 0x00 && r.imu.regs[0x11] == 0x00); /* ODR 0 */
    CHECK(r.highg.regs[0x20] == 0x07); /* CTRL_REG1 PM = 000 */
    CHECK(!r.core.imu.ok && !r.core.highg.ok && !r.core.baro.ok);
    CHECK(r.core.baro_phase == 0);
    unsigned before = r.sink.n[0];
    r.now += 5000000U; /* 5 s of Idle: the task does not step the core */
    sensors_core_init(&r.core, r.now);
    /* 6667 Hz (ODR 1010), FIFO batching both at it, continuous */
    CHECK(r.imu.regs[0x10] == 0xA4 && r.imu.regs[0x11] == 0xA1);
    CHECK(r.imu.regs[0x09] == 0xAA && r.imu.regs[0x0A] == 0x06);
    CHECK(r.highg.regs[0x20] == 0x37);
    r.next_imu = r.now + SENSORS_IMU_PERIOD_US;
    r.next_highg = r.now + SENSORS_HIGHG_PERIOD_US;
    uint32_t t = r.now;
    run(&r, t + 1000000U);
    CHECK(r.sink.n[0] - before >= IMU_HZ - 2 * SENSORS_IMU_BATCH);
    CHECK(r.sink.imu_mismatch == 0);
}

static void test_wait_never_overshoots_a_deadline(void) {
    static rig_t r;
    rig_init(&r, 0);
    CHECK(sensors_core_wait_us(&r.core, r.now) <=
          2U * SENSORS_IMU_BATCH * SENSORS_IMU_PERIOD_US);
    run(&r, 50000);
    CHECK(sensors_core_wait_us(&r.core, r.now) <= SENSORS_BARO_STEP_US);
}

static void test_clock_wrap_is_harmless(void) {
    static rig_t r;
    rig_init(&r, 0xFFFFFFFFU - 500000U); /* wraps half way through */
    run(&r, 500000U);
    CHECK(r.sink.n[0] >= IMU_HZ - 2 * SENSORS_IMU_BATCH && r.sink.n[1] == 400);
    /* Timestamps compared modulo 2^32 stay in order across the wrap. */
    CHECK(r.sink.non_monotonic == 0);
    CHECK(r.sink.imu_mismatch == 0);
}

/* The SPI cost of the IMU: one FIFO_STATUS read and one burst per batch
 * (not a frame per FIFO word), and the temperature about every 100 ms
 * (not every batch). Bench 2026-12-05: each frame costs about 30 us of
 * CPU at 64 MHz, and per-word frames were 4.6 per sample. */
static void test_imu_reads_one_burst_per_batch_and_rarely_the_temp(void) {
    static rig_t r;
    rig_init(&r, 1000);
    run(&r, 1000 + 1000000);
    unsigned status = r.imu.reads_at[0x3A], bursts = r.imu.reads_at[0x78];
    unsigned batches = IMU_HZ / SENSORS_IMU_BATCH;
    CHECK(status >= batches - 2U && status <= batches + 2U);
    CHECK(bursts <= status); /* never more than one burst per drain */
    CHECK(bursts + 2U >= status);
    CHECK(r.imu.reads_at[0x20] >= 9 && r.imu.reads_at[0x20] <= 11);
    CHECK(r.core.imu_resyncs == 0 && conserved(&r));
    /* A new temperature reaches the records within 100 ms. */
    r.imu.regs[0x20] = 0x34;
    r.imu.regs[0x21] = 0x01;
    run(&r, r.now + SENSORS_IMU_TEMP_US +
                3U * SENSORS_IMU_BATCH * SENSORS_IMU_PERIOD_US);
    CHECK(r.sink.imu.temp == 0x0134);
}

/* Arm, launch, Abort (stop), Arm again: the second arming starts from
 * nothing seen, so the last one's launch does not move it to LAUNCHED. */
static void test_each_arming_detects_afresh(void) {
    static rig_t r;
    rig_init(&r, 1000);
    sensors_core_detect(&r.core, true);
    CHECK(!sensors_core_launched(&r.core));
    r.core.detect.done = REC_EVENT_LAUNCH;
    CHECK(sensors_core_launched(&r.core));
    sensors_core_stop(&r.core);
    CHECK(!sensors_core_launched(&r.core));
    sensors_core_init(&r.core, r.now);
    sensors_core_detect(&r.core, true);
    CHECK(!sensors_core_launched(&r.core));
}

/* A late wake finds more words than one burst holds: several bursts, every
 * sample out once and in order, still in sync. */
static void test_a_backlog_drains_in_several_bursts(void) {
    static rig_t r;
    rig_init(&r, 1000);
    run(&r, 1000 + 100000);
    unsigned before = r.sink.n[0];
    /* 40 samples (80 words) pile up while the task is away. */
    chip_until(&r, r.now + 40U * SENSORS_IMU_PERIOD_US);
    r.now += 40U * SENSORS_IMU_PERIOD_US;
    unsigned bursts = r.imu.reads_at[0x78];
    sensors_core_step(&r.core, SENSORS_EV_IMU, r.edge_highg, r.now);
    r.posted = r.count;
    CHECK(r.imu.reads_at[0x78] - bursts >= 3U); /* 80 words > 2 x 32 */
    CHECK(r.sink.n[0] - before >= 40U);
    CHECK(r.sink.imu_mismatch == 0 && r.sink.non_monotonic == 0);
    CHECK(r.core.imu_resyncs == 0 && conserved(&r));
    run(&r, r.now + 100000);
    CHECK(r.core.imu_resyncs == 0 && r.sink.imu_mismatch == 0);
}

int main(void) {
    test_nominal_rates_values_and_timestamps();
    test_highg_without_edges_is_read_on_timeout();
    test_fifo_overrun_is_counted_and_resynced();
    test_missed_edge_is_counted_and_resynced();
    test_spurious_edge_is_caught_and_resynced();
    test_edge_during_fifo_reset_retries_the_sync();
    test_baro_cycle_and_spacing();
    test_failing_imu_is_dropped_and_recovered();
    test_wrong_chip_never_produces_and_keeps_retrying();
    test_dead_baro_bus_is_reported();
    test_stop_powers_down_and_init_restarts();
    test_wait_never_overshoots_a_deadline();
    test_clock_wrap_is_harmless();
    test_imu_reads_one_burst_per_batch_and_rarely_the_temp();
    test_a_backlog_drains_in_several_bursts();
    test_each_arming_detects_afresh();
    puts("sensors_core: all tests passed");
    return 0;
}
