/*
 * flight_detect against made-up flights: a whole flight with a noisy
 * barometer, a knock on the pad, a barometer that lies for one sample, a
 * dead accelerometer, thrust that outlasts the lockout, a drifting pad and
 * a clock that wraps. Expected times come from the profile, not the code.
 */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "flight_detect.h"

#define CHECK(c)                                                    \
    do {                                                            \
        if (!(c)) {                                                 \
            fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #c); \
            exit(1);                                                \
        }                                                           \
    } while (0)

#define LSB_UG 488U /* 16 g */
#define P0 101325.0
#define IMU_US 1000U  /* 1 kHz is plenty here; the board feeds 6667 Hz */
#define BARO_US 9040U /* the board's barometer step */

/* The pad's height above sea level: the flights below start from it. */
static double pad_msl_m = 0.0;

/* ISA, the other way round from the code under test (h -> p). */
static int32_t pressure_at(double h_m) {
    double msl = h_m + pad_msl_m;
    return (int32_t)lround(P0 * pow(1.0 - msl / 44330.77, 1.0 / 0.190263));
}

typedef struct {
    double accel_g; /* along the body */
    double alt_m;   /* true altitude above the pad */
} truth_t;

typedef truth_t (*profile_t)(double t_s);

typedef struct {
    int n;
    rec_event_t ev[8];
} events_t;

/* Deterministic noise in [-1, 1]. */
static double noise(uint32_t i) {
    i ^= i << 13;
    i ^= i >> 17;
    i ^= i << 5;
    return (double)(i % 2001U) / 1000.0 - 1.0;
}

/* Feed samples from t0_us for dur_s; the barometer gets +-baro_noise_m.
 * `p0_drift_pa_per_s` moves the weather under the pad. */
static void run(flight_detect_t* d, profile_t f, uint32_t t0_us, double dur_s,
                double baro_noise_m, double p0_drift_pa_per_s, bool imu_dead,
                events_t* out) {
    uint32_t next_imu = 0, next_baro = 0, k = 0;
    uint32_t end = (uint32_t)(dur_s * 1e6);
    for (uint32_t t = 0; t < end;
         t = next_imu < next_baro ? next_imu : next_baro) {
        truth_t v = f(t / 1e6);
        rec_event_t ev;
        if (t == next_imu) {
            rec_imu_t s = {0};
            s.t_us = t0_us + t;
            double raw = imu_dead ? 0.0 : v.accel_g * 1e6 / LSB_UG;
            if (raw > 32767.0)
                raw = 32767.0; /* the chip saturates at 16 g */
            s.accel[2] = (int16_t)lround(raw);
            s.accel[0] = imu_dead ? 0 : (int16_t)(noise(k) * 40.0);
            if (flight_detect_imu(d, &s, &ev))
                out->ev[out->n++] = ev;
            next_imu += IMU_US;
        }
        if (t == next_baro) {
            rec_baro_t s = {0};
            s.t_us = t0_us + t;
            double h = v.alt_m + baro_noise_m * noise(k * 7U + 1U);
            double drift = p0_drift_pa_per_s * t / 1e6;
            s.pressure_pa = pressure_at(h) + (int32_t)lround(drift);
            if (flight_detect_baro(d, &s, &ev))
                out->ev[out->n++] = ev;
            next_baro += BARO_US;
        }
        k++;
        CHECK(out->n < 8);
    }
}

static flight_detect_t fresh(void) {
    flight_detect_t d;
    flight_detect_params_t p = flight_detect_defaults();
    memset(&d, 0xA5, sizeof(d)); /* reset must not leave anything behind */
    flight_detect_reset(&d, &p, LSB_UG);
    return d;
}

/* A flight: 10 s on the pad, 4 s burn at 5 g (gravity included: 4 g up),
 * ballistic coast to apogee, then 25 m/s down, touchdown, 20 s still. */
#define T_LAUNCH 10.0
#define T_BURN 4.0
#define G 9.80665
static double v_burnout, h_burnout, t_apogee, h_apogee, t_land;
static void plan(void) {
    double a = 4.0 * G;
    v_burnout = a * T_BURN;
    h_burnout = 0.5 * a * T_BURN * T_BURN;
    t_apogee = T_LAUNCH + T_BURN + v_burnout / G;
    h_apogee = h_burnout + v_burnout * v_burnout / (2.0 * G);
    t_land = t_apogee + h_apogee / 25.0;
}

static truth_t flight(double t) {
    truth_t v = {1.0, 0.0};
    double s = t - T_LAUNCH;
    if (s < 0.0)
        return v;
    if (s < T_BURN) {
        v.accel_g = 5.0;
        v.alt_m = 0.5 * 4.0 * G * s * s;
        return v;
    }
    if (t < t_apogee) {
        double c = s - T_BURN;
        v.accel_g = 0.0; /* coasting: free fall reads zero */
        v.alt_m = h_burnout + v_burnout * c - 0.5 * G * c * c;
        return v;
    }
    if (t < t_land) {
        v.accel_g = 1.0; /* under the chute at terminal velocity */
        v.alt_m = h_apogee - 25.0 * (t - t_apogee);
        return v;
    }
    v.accel_g = 1.0;
    return v;
}

static void expect_flight(const events_t* e, uint32_t t0) {
    CHECK(e->n == 3);
    CHECK(e->ev[0].kind == REC_EVENT_LAUNCH);
    CHECK(e->ev[1].kind == REC_EVENT_APOGEE);
    CHECK(e->ev[2].kind == REC_EVENT_LANDING);
    /* launch: the first 5 g sample, decided 100 ms later */
    uint32_t launch = (uint32_t)(T_LAUNCH * 1e6);
    CHECK(e->ev[0].why == REC_EVENT_WHY_ACCEL);
    CHECK(e->ev[0].at_us - t0 - launch < IMU_US);
    CHECK(e->ev[0].t_us - e->ev[0].at_us >= 100000U);
    CHECK(e->ev[0].t_us - e->ev[0].at_us < 100000U + IMU_US);
    CHECK(abs(e->ev[0].alt_cm) < 200);
    /* apogee: within 0.5 s and 3 m of the true peak, decided after the
     * 10 m drop held 0.5 s (the parabola needs ~1.4 s to fall 10 m) */
    double at = (int32_t)(e->ev[1].at_us - t0) / 1e6;
    double told = (int32_t)(e->ev[1].t_us - t0) / 1e6;
    CHECK(fabs(at - t_apogee) < 0.5);
    CHECK(fabs(e->ev[1].alt_cm / 100.0 - h_apogee) < 3.0);
    CHECK(told > t_apogee + 0.5 && told < t_apogee + 3.0);
    /* landing: settled within 1 s of touchdown, decided 5 s after that */
    double land = (int32_t)(e->ev[2].at_us - t0) / 1e6;
    double land_told = (int32_t)(e->ev[2].t_us - t0) / 1e6;
    CHECK(fabs(land - t_land) < 1.0);
    CHECK(land_told - land >= 5.0 && land_told - land < 5.1);
    CHECK(abs(e->ev[2].alt_cm) < 300);
}

static void test_whole_flight(void) {
    flight_detect_t d = fresh();
    events_t e = {0};
    CHECK(flight_detect_seen(&d) == 0);
    run(&d, flight, 0, t_land + 20.0, 0.5, 0.0, false, &e);
    expect_flight(&e, 0);
    CHECK(flight_detect_seen(&d) == 0x07); /* launch, apogee, landing */
    /* The same flight cut off before apogee: launch only. */
    d = fresh();
    e.n = 0;
    run(&d, flight, 0, t_apogee, 0.5, 0.0, false, &e);
    CHECK(e.n == 1 && flight_detect_seen(&d) == 0x01);
}

/* +-2.5 m of barometer noise (a turbulent ride under the chute): the
 * landing band is +-3 m, so unfiltered samples would keep restarting it. */
static void test_noisy_barometer(void) {
    flight_detect_t d = fresh();
    events_t e = {0};
    run(&d, flight, 0, t_land + 20.0, 2.5, 0.0, false, &e);
    expect_flight(&e, 0);
}

/* The same flight from a pad 1500 m up (a high desert site): the heights
 * are above the pad, not as if the pad were at sea level (~3.5 % high). */
static void test_high_pad(void) {
    pad_msl_m = 1500.0;
    flight_detect_t d = fresh();
    events_t e = {0};
    run(&d, flight, 0, t_land + 20.0, 0.5, 0.0, false, &e);
    pad_msl_m = 0.0;
    expect_flight(&e, 0);
}

static void test_clock_wraps_mid_flight(void) {
    flight_detect_t d = fresh();
    events_t e = {0};
    uint32_t t0 = 0xFFFFFFFFU - 12000000U; /* wraps 12 s in: during boost */
    run(&d, flight, t0, t_land + 20.0, 0.5, 0.0, false, &e);
    expect_flight(&e, t0);
}

static void test_each_event_once_and_reset_starts_afresh(void) {
    flight_detect_t d = fresh();
    events_t e = {0};
    run(&d, flight, 0, t_land + 20.0, 0.5, 0.0, false, &e);
    CHECK(e.n == 3);
    events_t again = {0};
    run(&d, flight, 200000000U, t_land + 20.0, 0.5, 0.0, false, &again);
    CHECK(again.n == 0); /* same arming: already reported */
    flight_detect_params_t p = flight_detect_defaults();
    flight_detect_reset(&d, &p, LSB_UG);
    run(&d, flight, 400000000U, t_land + 20.0, 0.5, 0.0, false, &again);
    expect_flight(&again, 400000000U);
}

/* 10 g for 50 ms (a knock), then 3 g for 150 ms at 5 s. */
static truth_t knock_then_shove(double t) {
    truth_t v = {1.0, 0.0};
    if (t >= 2.0 && t < 2.05)
        v.accel_g = 10.0;
    if (t >= 5.0 && t < 5.15)
        v.accel_g = 3.0;
    return v;
}

static void test_knock_is_not_a_launch_but_a_long_shove_is(void) {
    flight_detect_t d = fresh();
    events_t e = {0};
    run(&d, knock_then_shove, 0, 8.0, 0.5, 0.0, false, &e);
    CHECK(e.n == 1); /* the shove, not the knock */
    CHECK(e.ev[0].kind == REC_EVENT_LAUNCH);
    CHECK(e.ev[0].at_us == 5000000U);
    CHECK(e.ev[0].t_us == 5100000U);
}

/* Just below the threshold the whole time: never a launch. */
static truth_t heavy(double t) {
    (void)t;
    truth_t v = {2.45, 0.0};
    return v;
}

static void test_below_threshold_never_launches(void) {
    flight_detect_t d = fresh();
    events_t e = {0};
    run(&d, heavy, 0, 10.0, 0.5, 0.0, false, &e);
    CHECK(e.n == 0);
}

static void test_dead_accelerometer_launch_from_the_barometer(void) {
    flight_detect_t d = fresh();
    events_t e = {0};
    run(&d, flight, 0, t_land + 20.0, 0.5, 0.0, true, &e);
    CHECK(e.n == 3);
    CHECK(e.ev[0].kind == REC_EVENT_LAUNCH);
    CHECK(e.ev[0].why == REC_EVENT_WHY_BARO);
    /* 30 m at 4 g is 1.24 s after ignition; the filter adds ~0.1 s */
    double at = e.ev[0].at_us / 1e6 - T_LAUNCH;
    CHECK(at > 1.2 && at < 1.5);
    CHECK(e.ev[0].alt_cm >= 3000 && e.ev[0].alt_cm < 3500);
    CHECK(e.ev[1].kind == REC_EVENT_APOGEE);
    CHECK(fabs(e.ev[1].at_us / 1e6 - t_apogee) < 0.5);
}

/* The weather moves 2 hPa over 10 minutes (~17 m): not a launch. */
static truth_t pad(double t) {
    (void)t;
    truth_t v = {1.0, 0.0};
    return v;
}

static void test_drifting_pad_pressure_is_not_a_launch(void) {
    flight_detect_t d = fresh();
    events_t e = {0};
    run(&d, pad, 0, 600.0, 0.5, -200.0 / 600.0, false, &e);
    CHECK(e.n == 0);
    CHECK(fabsf(d.alt_cm) < 200.0f); /* the pad average followed it */
}

/* Thrust that outlasts apogee_min_us, with the altitude dipping during it
 * (a bad barometer under thrust): no apogee while thrusting. */
static truth_t long_burn_dip(double t) {
    truth_t v = {1.0, 0.0};
    if (t < 1.0)
        return v;
    v.accel_g = 5.0;
    v.alt_m = t < 3.0 ? 100.0 * (t - 1.0) : 200.0 - 50.0 * (t - 3.0);
    if (t >= 7.0) {
        v.accel_g = 1.0;
        v.alt_m = 0.0;
    }
    return v;
}

static void test_no_apogee_under_thrust(void) {
    flight_detect_t d = fresh();
    events_t e = {0};
    run(&d, long_burn_dip, 0, 9.0, 0.0, 0.0, false, &e);
    CHECK(e.n == 2);
    CHECK(e.ev[1].kind == REC_EVENT_APOGEE);
    /* 200 m -> 100 m from 3 s to 5 s, under thrust: the apogee waits for
     * thrust to end at 7 s, + the 0.5 s hold */
    CHECK(e.ev[1].t_us >= 7500000U && e.ev[1].t_us < 7600000U);
    CHECK(e.ev[1].at_us > 2900000U && e.ev[1].at_us < 3200000U);
}

/* Coasting up; the barometer reads 40 m low for one sample, then 30 m low
 * for 0.3 s (a gust at a port): neither is an apogee. */
static truth_t lying_baro(double t) {
    truth_t v = flight(t);
    double s = t - (T_LAUNCH + T_BURN + 2.0);
    if (s >= 0.0 && s < BARO_US / 1e6)
        v.alt_m -= 400.0; /* 40 m after the 0.1 filter */
    if (s >= 1.0 && s < 1.3)
        v.alt_m -= 30.0;
    return v;
}

static void test_short_barometer_glitch_is_not_apogee(void) {
    flight_detect_t d = fresh();
    events_t e = {0};
    run(&d, lying_baro, 0, t_land + 20.0, 0.0, 0.0, false, &e);
    CHECK(e.n == 3);
    CHECK(fabs(e.ev[1].at_us / 1e6 - t_apogee) < 0.5);
}

static void test_before_min_time_no_apogee(void) {
    /* A launch that tops out at 1 s and falls: apogee waits for 3 s. */
    flight_detect_t d = fresh();
    events_t e = {0};
    rec_event_t ev;
    rec_imu_t s = {0};
    for (uint32_t t = 0; t <= 200000U; t += IMU_US) {
        s.t_us = t;
        s.accel[2] = 10000; /* 4.9 g */
        if (flight_detect_imu(&d, &s, &ev))
            e.ev[e.n++] = ev;
    }
    s.accel[2] = 0;
    s.t_us = 201000U;
    (void)flight_detect_imu(&d, &s, &ev);
    CHECK(e.n == 1);
    for (uint32_t t = 0; t < 2900000U; t += BARO_US) {
        rec_baro_t b = {t, 2000, pressure_at(t < 1000000U ? t / 1e4 : 0.0)};
        if (flight_detect_baro(&d, &b, &ev))
            e.ev[e.n++] = ev;
    }
    CHECK(e.n == 1);
    for (uint32_t t = 2900000U; t < 4000000U; t += BARO_US) {
        rec_baro_t b = {t, 2000, pressure_at(0.0)};
        if (flight_detect_baro(&d, &b, &ev))
            e.ev[e.n++] = ev;
    }
    CHECK(e.n == 2);
    CHECK(e.ev[1].kind == REC_EVENT_APOGEE);
    CHECK(e.ev[1].t_us >= 3500000U); /* 3 s, + the 0.5 s hold */
}

static void test_altitude_matches_the_standard_atmosphere(void) {
    /* ISA tables: 1000 m 89874.6 Pa, 3000 m 70108.5 Pa (sea level 101325) */
    CHECK(fabsf(flight_detect_altitude_cm(89874.6f, 101325.0f) - 100000.0f) <
          100.0f);
    CHECK(fabsf(flight_detect_altitude_cm(70108.5f, 101325.0f) - 300000.0f) <
          300.0f);
    CHECK(flight_detect_altitude_cm(101325.0f, 101325.0f) == 0.0f);
    /* from a pad at 1000 m to 3000 m: 2000 m, not 2050 m */
    CHECK(fabsf(flight_detect_altitude_cm(70108.5f, 89874.6f) - 200000.0f) <
          300.0f);
    CHECK(flight_detect_altitude_cm(0.0f, 101325.0f) == 0.0f);
}

int main(void) {
    plan();
    test_altitude_matches_the_standard_atmosphere();
    test_whole_flight();
    test_noisy_barometer();
    test_high_pad();
    test_clock_wraps_mid_flight();
    test_each_event_once_and_reset_starts_afresh();
    test_knock_is_not_a_launch_but_a_long_shove_is();
    test_below_threshold_never_launches();
    test_dead_accelerometer_launch_from_the_barometer();
    test_drifting_pad_pressure_is_not_a_launch();
    test_no_apogee_under_thrust();
    test_short_barometer_glitch_is_not_apogee();
    test_before_min_time_no_apogee();
    puts("test_flight_detect: all passed");
    return 0;
}
