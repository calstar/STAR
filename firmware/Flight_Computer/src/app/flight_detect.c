#include "flight_detect.h"

#include <math.h>

/* Pad pressure: an average over ~1024 barometer samples (~10 s at ~100 Hz).
 * Altitude: over ~10 samples (~0.1 s), enough to smooth a single bad read
 * without lagging a 30 m/s descent by more than ~3 m. */
#define GROUND_ALPHA (1.0f / 1024.0f)
#define ALT_ALPHA 0.1f

flight_detect_params_t flight_detect_defaults(void) {
    flight_detect_params_t p = {
        .launch_accel_mg = 2500,
        .launch_accel_us = 100000,
        .launch_alt_cm = 3000,
        .apogee_min_us = 3000000,
        .apogee_drop_cm = 1000,
        .apogee_hold_us = 500000,
        .landing_band_cm = 300,
        .landing_still_us = 5000000,
    };
    return p;
}

void flight_detect_reset(flight_detect_t* d, const flight_detect_params_t* p,
                         uint32_t accel_ug_per_lsb) {
    *d = (flight_detect_t){0};
    d->p = *p;
    uint64_t thr =
        accel_ug_per_lsb
            ? ((uint64_t)p->launch_accel_mg * 1000U + accel_ug_per_lsb / 2U) /
                  accel_ug_per_lsb
            : 0U;
    d->accel_thr2 = thr * thr;
}

/* ISA troposphere pressure altitude, cm: 44330.77 m (1 - (p / 101325)^0.190263)
 */
static float pressure_altitude_cm(float pressure_pa) {
    return 4433077.0f * (1.0f - powf(pressure_pa / 101325.0f, 0.190263f));
}

float flight_detect_altitude_cm(float pressure_pa, float ground_pa) {
    /* The difference of the two pressure altitudes, not the formula with
     * p0 = ground: that treats the pad as sea level and reads ~1.6 % high
     * from a 700 m pad. */
    if (pressure_pa <= 0.0f || ground_pa <= 0.0f) {
        return 0.0f;
    }
    return pressure_altitude_cm(pressure_pa) - pressure_altitude_cm(ground_pa);
}

uint8_t flight_detect_seen(const flight_detect_t* d) {
    return (uint8_t)((1U << (d->done > 3U ? 3U : d->done)) - 1U);
}

static int32_t to_cm(float cm) {
    return (int32_t)(cm >= 0.0f ? cm + 0.5f : cm - 0.5f);
}

static bool since(uint32_t now, uint32_t then, uint32_t us) {
    return now - then >= us; /* modular: then is never after now */
}

static void event(rec_event_t* ev, uint32_t t_us, uint8_t kind, uint8_t why,
                  uint32_t at_us, float alt_cm) {
    ev->t_us = t_us;
    ev->at_us = at_us;
    ev->alt_cm = to_cm(alt_cm);
    ev->kind = kind;
    ev->why = why;
}

static void launched(flight_detect_t* d, uint32_t at_us) {
    d->done = REC_EVENT_LAUNCH;
    d->launch_us = at_us;
    d->peak_cm = d->alt_cm; /* only meaningful once have_alt */
    d->peak_us = at_us;
    d->below = false;
}

bool flight_detect_imu(flight_detect_t* d, const rec_imu_t* s,
                       rec_event_t* ev) {
    int64_t x = s->accel[0], y = s->accel[1], z = s->accel[2];
    uint64_t mag2 = (uint64_t)(x * x + y * y + z * z);
    d->thrust = d->accel_thr2 && mag2 >= d->accel_thr2;
    if (!d->thrust) {
        d->in_run = false;
        return false;
    }
    if (!d->in_run) {
        d->in_run = true;
        d->run_start_us = s->t_us;
    }
    if (d->done == 0 && since(s->t_us, d->run_start_us, d->p.launch_accel_us)) {
        launched(d, d->run_start_us);
        event(ev, s->t_us, REC_EVENT_LAUNCH, REC_EVENT_WHY_ACCEL,
              d->run_start_us, d->have_alt ? d->alt_cm : 0.0f);
        return true;
    }
    return false;
}

bool flight_detect_baro(flight_detect_t* d, const rec_baro_t* s,
                        rec_event_t* ev) {
    float p = (float)s->pressure_pa;
    if (p <= 0.0f) {
        return false; /* not a pressure */
    }
    if (!d->have_ground) {
        d->have_ground = true;
        d->ground_pa = p;
    } else if (d->done == 0) {
        d->ground_pa += GROUND_ALPHA * (p - d->ground_pa); /* the pad */
    }
    float raw = flight_detect_altitude_cm(p, d->ground_pa);
    if (!d->have_alt) {
        d->have_alt = true;
        d->alt_cm = raw;
        if (d->done) { /* launch came from the IMU before any barometer */
            d->peak_cm = raw;
            d->peak_us = s->t_us;
        }
    } else {
        d->alt_cm += ALT_ALPHA * (raw - d->alt_cm);
    }
    uint32_t t = s->t_us;
    switch (d->done) {
        case 0:
            if (d->alt_cm >= (float)d->p.launch_alt_cm) {
                launched(d, t);
                event(ev, t, REC_EVENT_LAUNCH, REC_EVENT_WHY_BARO, t,
                      d->alt_cm);
                return true;
            }
            return false;
        case REC_EVENT_LAUNCH:
            if (d->alt_cm > d->peak_cm) {
                d->peak_cm = d->alt_cm;
                d->peak_us = t;
            }
            if (!since(t, d->launch_us, d->p.apogee_min_us) || d->thrust ||
                d->alt_cm > d->peak_cm - (float)d->p.apogee_drop_cm) {
                d->below = false;
                return false;
            }
            if (!d->below) {
                d->below = true;
                d->below_us = t;
            }
            if (!since(t, d->below_us, d->p.apogee_hold_us)) {
                return false;
            }
            d->done = REC_EVENT_APOGEE;
            d->settle_cm = d->alt_cm;
            d->settle_us = t;
            event(ev, t, REC_EVENT_APOGEE, REC_EVENT_WHY_BARO, d->peak_us,
                  d->peak_cm);
            return true;
        case REC_EVENT_APOGEE:
            if (fabsf(d->alt_cm - d->settle_cm) > (float)d->p.landing_band_cm) {
                d->settle_cm = d->alt_cm;
                d->settle_us = t;
                return false;
            }
            if (!since(t, d->settle_us, d->p.landing_still_us)) {
                return false;
            }
            d->done = REC_EVENT_LANDING;
            event(ev, t, REC_EVENT_LANDING, REC_EVENT_WHY_BARO, d->settle_us,
                  d->settle_cm);
            return true;
        default:
            return false;
    }
}
