#include "sensors_core.h"

#include "dev_h3lis100dl.h"
#include "dev_ism330dhcx.h"

/* Modular microsecond comparisons: a is at or after b. */
static bool reached(uint32_t now, uint32_t t) {
    return (int32_t)(now - t) >= 0;
}

static void emit(sensors_core_t* c, uint8_t type, const void* data,
                 uint8_t len) {
    if (c->sink.record) {
        c->sink.record(c->sink.ctx, type, data, len);
    }
}

static void failed(sensors_device_t* d, int err, uint32_t now_us) {
    d->errors++;
    d->last_error = err;
    if (++d->error_streak >= SENSORS_MAX_ERRORS) {
        d->ok = false;
        d->retry_at_us = now_us + SENSORS_RETRY_US;
    }
}

static void succeeded(sensors_device_t* d) {
    d->samples++;
    d->error_streak = 0;
}

static void imu_sync(sensors_core_t* c, uint32_t now_us);

static void init_imu(sensors_core_t* c, uint32_t now_us) {
    c->imu.inits++;
    int err = c->imu_edges.t_us && c->imu_edges.count
                  ? ism330_init_fifo(&c->imu_bus, c->settings.imu_ctrl1_xl,
                                     c->settings.imu_ctrl2_g)
                  : DEV_ERR_PARAM; /* no edge times: nothing to stamp with */
    c->imu.ok = err == DEV_OK;
    c->imu.last_error = err;
    c->imu.error_streak = 0;
    c->imu.retry_at_us = now_us + SENSORS_RETRY_US;
    c->imu_last_us = now_us;
    c->imu_synced = false;
    c->imu_temp_due_us = now_us; /* the first batch reads it */
    if (c->imu.ok) {
        imu_sync(c, now_us);
    }
}

static void init_highg(sensors_core_t* c, uint32_t now_us) {
    c->highg.inits++;
    int err = h3lis_init_with(&c->highg_bus, c->settings.highg_ctrl1);
    c->highg.ok = err == DEV_OK;
    c->highg.last_error = err;
    c->highg.error_streak = 0;
    c->highg.retry_at_us = now_us + SENSORS_RETRY_US;
    c->highg_last_us = now_us;
}

static void init_baro(sensors_core_t* c, uint32_t now_us) {
    c->baro.inits++;
    int err = ms5611_read_prom(&c->baro_bus, &c->prom);
    c->baro.ok = err == DEV_OK;
    c->baro.last_error = err;
    c->baro.error_streak = 0;
    c->baro.retry_at_us = now_us + SENSORS_RETRY_US;
    c->baro_phase = 0;
    c->baro_have_d2 = false;
    c->baro_due_us = now_us;
}

static uint8_t odr_code(uint16_t hz) { /* ISM330DHCX ODR nibble (p.53) */
    static const uint16_t rates[] = {26,  52,   104,  208, 416,
                                     833, 1666, 3332, 6667};
    for (uint8_t i = 0; i < sizeof(rates) / sizeof(rates[0]); ++i) {
        if (rates[i] == hz) {
            return (uint8_t)(i + 2U);
        }
    }
    return 0x0A; /* 6667 Hz */
}

sensors_settings_t sensors_settings(const fc_config_t* c) {
    sensors_settings_t s;
    /* CTRL1_XL FS_XL[3:2]: 00 2 g, 01 16 g, 10 4 g, 11 8 g (p.53) */
    uint8_t fs_xl = c->imu_accel_fs_g == 2   ? 0U
                    : c->imu_accel_fs_g == 4 ? 2U
                    : c->imu_accel_fs_g == 8 ? 3U
                                             : 1U;
    /* CTRL2_G FS_G[3:2] 250/500/1000/2000, FS_125 bit 1, FS_4000 bit 0 */
    uint8_t fs_g = c->imu_gyro_fs_dps == 125    ? 0x02U
                   : c->imu_gyro_fs_dps == 250  ? 0x00U
                   : c->imu_gyro_fs_dps == 500  ? 0x04U
                   : c->imu_gyro_fs_dps == 1000 ? 0x08U
                   : c->imu_gyro_fs_dps == 2000 ? 0x0CU
                                                : 0x01U;
    uint8_t odr = odr_code(c->imu_odr_hz);
    s.imu_ctrl1_xl = (uint8_t)(odr << 4 | fs_xl << 2);
    /* 0.061/0.122/0.244/0.488 mg/LSB at 2/4/8/16 g (Table 2, p.10) */
    s.imu_accel_ug = fs_xl == 0U   ? 61U
                     : fs_xl == 2U ? 122U
                     : fs_xl == 3U ? 244U
                                   : 488U;
    s.imu_ctrl2_g = (uint8_t)(odr << 4 | fs_g);
    s.imu_period_us = (1000000UL + c->imu_odr_hz / 2U) / c->imu_odr_hz;
    /* Wake about every 2 ms, whatever the rate: each wake is a FIFO status
     * read and one burst, and at 64 MHz a frame costs ~30 us of CPU
     * whatever its length (bench 2026-12-05). */
    s.imu_batch = (c->imu_odr_hz * 2UL + 500UL) / 1000UL;
    if (s.imu_batch == 0U) {
        s.imu_batch = 1U;
    }
    /* H3LIS100DL CTRL_REG1: normal mode, DR[4:3] 50/100/400 Hz, X/Y/Z on */
    uint8_t dr = c->highg_odr_hz == 50 ? 0U : c->highg_odr_hz == 100 ? 1U : 2U;
    s.highg_ctrl1 = (uint8_t)(0x20U | dr << 3 | 0x07U);
    s.highg_period_us = 1000000UL / c->highg_odr_hz;
    /* MS5611 OSR 256 << step; conversion <= 0.60/1.17/2.28/4.54/9.04 ms */
    static const uint16_t step_us[] = {600, 1170, 2280, 4540, 9040};
    s.baro_osr_step = 0;
    while (s.baro_osr_step < 4 && (256U << s.baro_osr_step) < c->baro_osr) {
        s.baro_osr_step++;
    }
    s.baro_step_us = step_us[s.baro_osr_step];
    s.detect.launch_accel_mg = c->det_launch_mg;
    s.detect.launch_accel_us = (uint32_t)c->det_launch_ms * 1000U;
    s.detect.launch_alt_cm = (int32_t)c->det_launch_alt_m * 100;
    s.detect.apogee_min_us = (uint32_t)c->det_apogee_min_ms * 1000U;
    s.detect.apogee_drop_cm = (int32_t)c->det_apogee_drop_m * 100;
    s.detect.apogee_hold_us = (uint32_t)c->det_apogee_hold_ms * 1000U;
    s.detect.landing_band_cm = (int32_t)c->det_landing_band_m * 100;
    s.detect.landing_still_us = (uint32_t)c->det_landing_still_s * 1000000U;
    return s;
}

void sensors_core_init(sensors_core_t* c, uint32_t now_us) {
    if (c->settings.imu_period_us == 0U) {
        fc_config_t d = fc_config_defaults();
        c->settings = sensors_settings(&d);
    }
    init_imu(c, now_us);
    init_highg(c, now_us);
    init_baro(c, now_us);
}

void sensors_core_detect(sensors_core_t* c, bool on) {
    if (on && !c->detect_on) {
        /* this arming's settings; none set (zero): the defaults */
        flight_detect_params_t p = c->settings.detect.launch_accel_mg
                                       ? c->settings.detect
                                       : flight_detect_defaults();
        uint32_t ug = c->settings.imu_accel_ug;
        flight_detect_reset(&c->detect, &p, ug ? ug : 488U);
    }
    c->detect_on = on;
}

void sensors_core_stop(sensors_core_t* c) {
    (void)ism330_power_down(&c->imu_bus);
    (void)h3lis_power_down(&c->highg_bus);
    c->imu.ok = false;
    c->highg.ok = false;
    c->baro.ok = false;
    c->baro_phase = 0;
    c->imu_synced = false;
    c->detect_on = false; /* the next arming looks afresh */
}

bool sensors_core_launched(const sensors_core_t* c) {
    return c->detect_on && c->detect.done >= REC_EVENT_LAUNCH;
}

/* Empty the FIFO at a moment no data-ready edge is in flight: then the next
 * sample batched is the next edge's. An edge during the reset leaves it
 * unsynced, to try again on the next wake. */
static void imu_sync(sensors_core_t* c, uint32_t now_us) {
    uint32_t before = *c->imu_edges.count;
    int err = ism330_fifo_reset(&c->imu_bus);
    uint32_t after = *c->imu_edges.count;
    c->imu_have = 0;
    c->imu_skew = 0;
    c->imu_synced = false;
    if (err != DEV_OK) {
        failed(&c->imu, err, now_us);
        return;
    }
    if (before == after) {
        c->imu_synced = true;
        c->imu_edge = before;
        c->imu_last_t = now_us;
    }
}

/* The sample of edge imu_edge is complete: stamp it and send it. Returns
 * false if that edge has not come (or its time was overwritten), which
 * means edges and samples no longer match. */
static bool imu_emit(sensors_core_t* c) {
    uint32_t k = c->imu_edge++;
    uint32_t ahead = *c->imu_edges.count - k;
    bool stamped = (int32_t)ahead > 0 && ahead <= SENSORS_EDGE_RING;
    rec_imu_t r;
    if (stamped) {
        r.t_us = c->imu_edges.t_us[k & (SENSORS_EDGE_RING - 1U)];
    } else {
        r.t_us = c->imu_last_t + c->settings.imu_period_us;
        c->imu.missed_drdy++;
    }
    c->imu_last_t = r.t_us;
    r.temp = c->imu_temp;
    for (int i = 0; i < 3; ++i) { /* packed record: no member pointers */
        r.gyro[i] = c->imu_gyro[i];
        r.accel[i] = c->imu_accel[i];
    }
    c->imu_latest = r;
    succeeded(&c->imu);
    emit(c, REC_IMU, &r, sizeof(r));
    rec_event_t ev;
    if (c->detect_on && flight_detect_imu(&c->detect, &r, &ev)) {
        emit(c, REC_EVENT, &ev, sizeof(ev));
    }
    return stamped;
}

/* One FIFO word into the current time slot; a slot is out when it has both
 * a gyro and an accel word with the same TAG_CNT. Returns false if a slot
 * was dropped half-read or a sample had no edge. */
static bool imu_word(sensors_core_t* c, const ism330_fifo_word_t* w) {
    uint8_t have = w->tag == ISM330_TAG_GYRO    ? 1U
                   : w->tag == ISM330_TAG_ACCEL ? 2U
                                                : 0U;
    if (!have) {
        return true; /* nothing else is batched */
    }
    bool ok = true;
    if (c->imu_have && (c->imu_cnt != w->cnt || (c->imu_have & have))) {
        ok = false; /* the slot before lost its other half */
        c->imu_have = 0;
    }
    int16_t* into = have == 1U ? c->imu_gyro : c->imu_accel;
    for (int i = 0; i < 3; ++i) {
        into[i] = w->xyz[i];
    }
    c->imu_have |= have;
    c->imu_cnt = w->cnt;
    if (c->imu_have == 3U) {
        c->imu_have = 0;
        ok = imu_emit(c) && ok;
    }
    return ok;
}

/* Drain what the FIFO held when asked, in one go. */
static void imu_drain(sensors_core_t* c, uint32_t now_us) {
    c->imu_last_us = now_us;
    if (!c->imu_synced) {
        imu_sync(c, now_us);
        return;
    }
    uint16_t words = 0;
    int overrun = 0;
    uint32_t edges = *c->imu_edges.count;
    int err = ism330_fifo_status(&c->imu_bus, &words, &overrun);
    if (err == DEV_OK && !overrun && edges == *c->imu_edges.count) {
        /* No edge during the status read: the edges not yet read out should
         * be the samples in the FIFO, in words (a half-read slot counts
         * its other half). A sample being written as the status is read
         * can make one drain disagree by a slot; two in a row cannot. */
        int32_t skew = 2 * (int32_t)(edges - c->imu_edge) - (int32_t)words -
                       (c->imu_have ? 1 : 0);
        c->imu_skew =
            skew >= 2 || skew <= -2 ? (uint8_t)(c->imu_skew + 1U) : 0U;
    }
    if (err == DEV_OK && overrun) {
        c->imu_overruns++; /* samples lost: the slots no longer line up */
        imu_sync(c, now_us);
        return;
    }
    if (err == DEV_OK && words && reached(now_us, c->imu_temp_due_us)) {
        err = ism330_read_temp(&c->imu_bus, &c->imu_temp);
        c->imu_temp_due_us = now_us + SENSORS_IMU_TEMP_US;
    }
    if (err != DEV_OK) {
        failed(&c->imu, err, now_us);
        return; /* nothing popped: still in sync */
    }
    /* Every word counted, in bursts of up to ISM330_BURST_MAX: one frame
     * each, the chip rolling 7Eh back to 78h (checked on the board: see
     * ism330_fifo_burst). */
    bool ok = true;
    for (uint16_t done = 0; done < words;) {
        ism330_fifo_word_t w[ISM330_BURST_MAX];
        uint16_t n = (uint16_t)(words - done);
        if (n > ISM330_BURST_MAX) {
            n = ISM330_BURST_MAX;
        }
        err = ism330_fifo_burst(&c->imu_bus, w, n);
        if (err != DEV_OK) {
            failed(&c->imu, err, now_us);
            c->imu_synced = false; /* part of a batch gone */
            return;
        }
        for (uint16_t i = 0; i < n; ++i) {
            ok = imu_word(c, &w[i]) && ok;
        }
        done = (uint16_t)(done + n);
    }
    if (words) {
        c->imu.error_streak = 0; /* a batch with no sample still answered */
    }
    if (!ok || c->imu_skew >= 2U) {
        c->imu_resyncs++;
        imu_sync(c, now_us);
    }
}

static void read_highg(sensors_core_t* c, uint32_t t_us, uint32_t now_us) {
    h3lis_sample_t s;
    int err = h3lis_read(&c->highg_bus, &s);
    c->highg_last_us = now_us;
    if (err != DEV_OK) {
        failed(&c->highg, err, now_us);
        return;
    }
    rec_highg_t r;
    r.t_us = t_us;
    for (int i = 0; i < 3; ++i) {
        r.accel[i] = s.accel[i];
    }
    c->highg_latest = r;
    succeeded(&c->highg);
    emit(c, REC_HIGHG, &r, sizeof(r));
}

static void step_baro(sensors_core_t* c, uint32_t now_us) {
    int err = DEV_OK;
    uint32_t raw = 0;
    uint8_t next = 2; /* 1 start D1, 2 start D2 */
    if (c->baro_phase) {
        err = ms5611_read_adc(&c->baro_bus, &raw);
    }
    if (err == DEV_OK && c->baro_phase == 2) {
        c->baro_d2 = raw;
        c->baro_have_d2 = true;
        c->baro_since_temp = 0;
        next = 1;
    } else if (err == DEV_OK && c->baro_phase == 1) {
        if (c->baro_have_d2) {
            int32_t temp_c100, pressure_pa;
            ms5611_compensate(&c->prom, raw, c->baro_d2, &temp_c100,
                              &pressure_pa);
            rec_baro_t r;
            r.t_us = now_us;
            r.temp_c100 = temp_c100;
            r.pressure_pa = pressure_pa;
            c->baro_latest = r;
            succeeded(&c->baro);
            emit(c, REC_BARO, &r, sizeof(r));
            rec_event_t ev;
            if (c->detect_on && flight_detect_baro(&c->detect, &r, &ev)) {
                emit(c, REC_EVENT, &ev, sizeof(ev));
            }
        }
        next = ++c->baro_since_temp >= SENSORS_BARO_TEMP_EVERY - 1U ? 2 : 1;
    }
    if (err == DEV_OK) {
        err = ms5611_start_osr(&c->baro_bus,
                               next == 1 ? MS5611_D1_PRESSURE
                                         : MS5611_D2_TEMPERATURE,
                               c->settings.baro_osr_step);
    }
    c->baro_phase = err == DEV_OK ? next : 0;
    if (err != DEV_OK) {
        failed(&c->baro, err, now_us);
    }
    c->baro_due_us = now_us + (c->baro_phase ? c->settings.baro_step_us : 0U);
}

static uint32_t imu_timeout_us(const sensors_core_t* c) {
    return 2U * c->settings.imu_batch * c->settings.imu_period_us;
}

void sensors_core_step(sensors_core_t* c, uint32_t events,
                       uint32_t highg_edge_us, uint32_t now_us) {
    /* IMU: drained on its batch edge, or anyway after two batches' time */
    if (c->imu.ok) {
        if ((events & SENSORS_EV_IMU) ||
            reached(now_us, c->imu_last_us + imu_timeout_us(c))) {
            imu_drain(c, now_us);
        }
    } else if (reached(now_us, c->imu.retry_at_us)) {
        init_imu(c, now_us);
    }
    /* High-g: level DRDY, so a timeout read also re-arms the edge. */
    if (c->highg.ok) {
        if (events & SENSORS_EV_HIGHG) {
            read_highg(c, highg_edge_us, now_us);
        } else if (reached(now_us, c->highg_last_us +
                                       2U * c->settings.highg_period_us)) {
            c->highg.missed_drdy++;
            read_highg(c, now_us, now_us);
        }
    } else if (reached(now_us, c->highg.retry_at_us)) {
        init_highg(c, now_us);
    }
    /* Barometer */
    if (c->baro.ok) {
        if (reached(now_us, c->baro_due_us)) {
            step_baro(c, now_us);
        }
    } else if (reached(now_us, c->baro.retry_at_us)) {
        init_baro(c, now_us);
    }
}

static uint32_t until(uint32_t now, uint32_t t) {
    int32_t d = (int32_t)(t - now);
    return d > 0 ? (uint32_t)d : 0U;
}

static uint32_t sooner(uint32_t a, uint32_t b) {
    return a < b ? a : b;
}

uint32_t sensors_core_wait_us(const sensors_core_t* c, uint32_t now_us) {
    uint32_t wait = SENSORS_RETRY_US;
    wait = sooner(wait, c->imu.ok
                            ? until(now_us, c->imu_last_us + imu_timeout_us(c))
                            : until(now_us, c->imu.retry_at_us));
    wait = sooner(
        wait, c->highg.ok ? until(now_us, c->highg_last_us +
                                              2U * c->settings.highg_period_us)
                          : until(now_us, c->highg.retry_at_us));
    wait = sooner(wait, c->baro.ok ? until(now_us, c->baro_due_us)
                                   : until(now_us, c->baro.retry_at_us));
    return wait;
}
