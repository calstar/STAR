#include "status_report.h"

#include <string.h>

static uint8_t* put(uint8_t* p, uint32_t v, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        *p++ = (uint8_t)(v >> (8U * i));
    }
    return p;
}

static uint32_t get(const uint8_t** p, size_t n) {
    uint32_t v = 0;
    for (size_t i = 0; i < n; ++i) {
        v |= (uint32_t)(*p)[i] << (8U * i);
    }
    *p += n;
    return v;
}

/* state u8, uptime_ms u32, sequence u32, adc u16 x7, battery_mv u16,
 * flags u8, live_mask u8, chips {result u8, value u8} x8, radio errors u16 */
void status_report_pack(const status_report_t* r,
                        uint8_t out[STATUS_REPORT_LEN]) {
    uint8_t* p = out;
    p = put(p, r->state, 1);
    p = put(p, r->uptime_ms, 4);
    p = put(p, r->sequence, 4);
    for (int i = 0; i < STATUS_ADC_COUNT; ++i) {
        p = put(p, r->adc[i], 2);
    }
    p = put(p, r->battery_mv, 2);
    p = put(p, r->flags, 1);
    p = put(p, r->live_mask, 1);
    for (int i = 0; i < STATUS_CHIP_COUNT; ++i) {
        p = put(p, r->chips[i].result, 1);
        p = put(p, r->chips[i].value, 1);
    }
    put(p, r->radio_device_errors, 2);
}

bool status_report_unpack(const uint8_t* p, size_t len, status_report_t* r) {
    if (len != STATUS_REPORT_LEN) {
        return false;
    }
    r->state = (uint8_t)get(&p, 1);
    r->uptime_ms = get(&p, 4);
    r->sequence = get(&p, 4);
    for (int i = 0; i < STATUS_ADC_COUNT; ++i) {
        r->adc[i] = (uint16_t)get(&p, 2);
    }
    r->battery_mv = (uint16_t)get(&p, 2);
    r->flags = (uint8_t)get(&p, 1);
    r->live_mask = (uint8_t)get(&p, 1);
    for (int i = 0; i < STATUS_CHIP_COUNT; ++i) {
        r->chips[i].result = (uint8_t)get(&p, 1);
        r->chips[i].value = (uint8_t)get(&p, 1);
    }
    r->radio_device_errors = (uint16_t)get(&p, 2);
    return true;
}

/* state u8, uptime_ms u32, fresh u8, rec_imu_t 18, rec_highg_t 7,
 * rec_baro_t 12 (records.h, as-is), lat/lon/hmsl i32, fix u8, sats u8 */
static int32_t clamp(int64_t v, int64_t lo, int64_t hi) {
    return (int32_t)(v < lo ? lo : (v > hi ? hi : v));
}

/* Round half away from zero: x / d for d > 0. */
static int64_t div_round(int64_t x, int64_t d) {
    return x >= 0 ? (x + d / 2) / d : -((-x + d / 2) / d);
}

static int32_t sign_extend(uint32_t v, unsigned bits) {
    const uint32_t m = 1UL << (bits - 1U);
    return (int32_t)((v ^ m) - m);
}

void telemetry_pack(const telemetry_t* t, uint8_t out[TELEMETRY_LEN]) {
    uint8_t* p = out;
    p = put(p,
            (uint32_t)(t->state & 0x1FU) | (uint32_t)(t->detected & 0x07U) << 5,
            1);
    p = put(p, t->uptime_ms, 4);
    const uint8_t fix = t->fix_type > 15U ? 15U : t->fix_type;
    p = put(p, (uint32_t)(t->fresh & 0x0FU) | ((uint32_t)fix << 4), 1);
    for (int i = 0; i < 3; ++i) {
        p = put(p, (uint16_t)t->imu.accel[i], 2);
    }
    for (int i = 0; i < 3; ++i) {
        p = put(p, (uint16_t)t->imu.gyro[i], 2);
    }
    for (int i = 0; i < 3; ++i) {
        p = put(p, (uint8_t)t->highg.accel[i], 1);
    }
    p = put(p, (uint32_t)clamp(t->baro.pressure_pa, 0, 0xFFFFFF), 3);
    p = put(p, (uint32_t)t->lat_e7, 4);
    p = put(p, (uint32_t)t->lon_e7, 4);
    p = put(p, (uint32_t)clamp(div_round(t->hmsl_mm, 100), -0x800000, 0x7FFFFF),
            3);
    for (int i = 0; i < 3; ++i) {
        p = put(p,
                (uint16_t)clamp(div_round(t->vel_ned_mms[i], 100), INT16_MIN,
                                INT16_MAX),
                2);
    }
    p = put(p, (uint32_t)clamp(div_round((int64_t)t->hacc_mm, 500), 0, 255), 1);
    p = put(p, (uint32_t)clamp(div_round((int64_t)t->vacc_mm, 500), 0, 255), 1);
    put(p, t->num_sv, 1);
}

bool telemetry_unpack(const uint8_t* p, size_t len, telemetry_t* t) {
    if (len != TELEMETRY_LEN) {
        return false;
    }
    memset(t, 0, sizeof *t);
    const uint8_t s = (uint8_t)get(&p, 1);
    t->state = s & 0x1FU;
    t->detected = (uint8_t)(s >> 5);
    t->uptime_ms = get(&p, 4);
    const uint8_t b = (uint8_t)get(&p, 1);
    t->fresh = b & 0x0FU;
    t->fix_type = (uint8_t)(b >> 4);
    for (int i = 0; i < 3; ++i) {
        t->imu.accel[i] = (int16_t)get(&p, 2);
    }
    for (int i = 0; i < 3; ++i) {
        t->imu.gyro[i] = (int16_t)get(&p, 2);
    }
    for (int i = 0; i < 3; ++i) {
        t->highg.accel[i] = (int8_t)get(&p, 1);
    }
    t->baro.pressure_pa = (int32_t)get(&p, 3);
    t->lat_e7 = (int32_t)get(&p, 4);
    t->lon_e7 = (int32_t)get(&p, 4);
    t->hmsl_mm = sign_extend(get(&p, 3), 24) * 100;
    for (int i = 0; i < 3; ++i) {
        t->vel_ned_mms[i] = (int16_t)get(&p, 2) * 100;
    }
    t->hacc_mm = get(&p, 1) * 500U;
    t->vacc_mm = get(&p, 1) * 500U;
    t->num_sv = (uint8_t)get(&p, 1);
    return true;
}

uint32_t telemetry_wait_ms(uint32_t now_ms, uint32_t* next_ms,
                           uint32_t period_ms) {
    *next_ms += period_ms;
    int32_t ahead = (int32_t)(*next_ms - now_ms);
    if (ahead <= 0) {
        *next_ms = now_ms; /* behind: send now, and the grid starts here */
        return 0;
    }
    if ((uint32_t)ahead > period_ms) {
        *next_ms = now_ms + period_ms; /* the period was just shortened */
        return period_ms;
    }
    return (uint32_t)ahead;
}
