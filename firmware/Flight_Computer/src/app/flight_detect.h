#ifndef STAR_FLIGHT_DETECT_H
#define STAR_FLIGHT_DETECT_H

/*
 * Launch, apogee and landing detection. It watches the IMU and barometer
 * samples as they go to the log and, when it thinks one of the three
 * happened, hands back a rec_event_t for the log. A launch also moves the
 * board from ARMED to LAUNCHED, where Abort is ignored (sensors_task.c);
 * apogee and landing are only recorded. Nothing fires and no output moves.
 * Each event is reported at most once per arming (flight_detect_reset), in
 * order.
 *
 *   launch   |accel| >= launch_accel_mg for launch_accel_us without a break
 *            (why = ACCEL; at_us = the first sample of that run), or the
 *            barometer >= launch_alt_cm above the pad (why = BARO; at_us =
 *            that sample). A knock on the pad is shorter than the run.
 *   apogee   after launch: at least apogee_min_us since launch, no thrust
 *            (|accel| below launch_accel_mg), and the filtered barometer
 *            altitude apogee_drop_cm below its highest since launch for
 *            apogee_hold_us without a break. at_us and alt_cm are the peak's.
 *   landing  after apogee: the filtered altitude stays within
 *            landing_band_cm of where it settled for landing_still_us.
 *            at_us = when it settled; alt_cm = there.
 *
 * Altitude is above the pad: the pad pressure is a slow average (~10 s) of
 * the barometer while armed and not launched, frozen at launch. With no
 * barometer sample yet, only the accelerometer can see a launch, and apogee
 * and landing wait for one.
 *
 * Portable: no HAL, no RTOS. Time is the samples' own t_us (board_time,
 * wraps every ~71.6 min: every comparison is modular).
 */

#include <stdbool.h>
#include <stdint.h>

#include "records.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint32_t launch_accel_mg;  /* 2500: 2.5 g, above the pad's 1 g */
    uint32_t launch_accel_us;  /* 100 ms of it without a break */
    int32_t launch_alt_cm;     /* 3000: 30 m above the pad (backup) */
    uint32_t apogee_min_us;    /* 3 s after launch, at least */
    int32_t apogee_drop_cm;    /* 1000: 10 m below the peak */
    uint32_t apogee_hold_us;   /* for 0.5 s without a break */
    int32_t landing_band_cm;   /* 300: within +-3 m */
    uint32_t landing_still_us; /* for 5 s */
} flight_detect_params_t;

flight_detect_params_t flight_detect_defaults(void);

typedef struct {
    flight_detect_params_t p;
    uint64_t accel_thr2;   /* launch_accel_mg in raw LSB, squared */
    uint8_t done;          /* events reported: 0 none .. 3 landing */
    bool thrust;           /* the last IMU sample was >= the threshold */
    bool in_run;           /* a run of samples above the threshold */
    uint32_t run_start_us; /* its first sample */
    uint32_t launch_us;
    /* barometer */
    bool have_ground;
    float ground_pa; /* the pad, averaged; frozen at launch */
    bool have_alt;
    float alt_cm; /* filtered altitude above the pad */
    float peak_cm;
    uint32_t peak_us;
    bool below;         /* below the peak by apogee_drop_cm ... */
    uint32_t below_us;  /* ... since */
    float settle_cm;    /* landing: where it settled ... */
    uint32_t settle_us; /* ... and since when */
} flight_detect_t;

/* A new arming: forget everything. accel_ug_per_lsb is the IMU's
 * sensitivity at its full scale (61/122/244/488 for 2/4/8/16 g). */
void flight_detect_reset(flight_detect_t* d, const flight_detect_params_t* p,
                         uint32_t accel_ug_per_lsb);

/* One sample each; true when it completes an event (*ev filled). */
bool flight_detect_imu(flight_detect_t* d, const rec_imu_t* s, rec_event_t* ev);
bool flight_detect_baro(flight_detect_t* d, const rec_baro_t* s,
                        rec_event_t* ev);

/* What has been seen this arming: bit 0 launch, 1 apogee, 2 landing (each
 * implies the ones before). */
uint8_t flight_detect_seen(const flight_detect_t* d);

/* Height of pressure_pa above where it was ground_pa, cm: the difference of
 * their ISA pressure altitudes. */
float flight_detect_altitude_cm(float pressure_pa, float ground_pa);

#ifdef __cplusplus
}
#endif
#endif
