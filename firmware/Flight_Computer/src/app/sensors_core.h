#ifndef STAR_SENSORS_CORE_H
#define STAR_SENSORS_CORE_H

/*
 * The SPI3 sensors (IMU, high-g, barometer) as one state machine. Portable:
 * no HAL, no RTOS; time and events are passed in, so the same code runs in
 * sensors_task on the board and in the host tests on a laptop.
 *
 *   IMU     batched in its FIFO at the configured ODR (imu_odr_hz; up to
 *           the chip's 6667 Hz, which is the default: fc_config.c) and
 *           drained every imu_batch data-ready edges (EV_IMU, about 2 ms)
 *           in one FIFO_STATUS read and one burst (ism330_fifo_burst).
 *           Every sample is stamped with its own edge time from the board's
 *           edge ring (sensors_edges_t): the FIFO is emptied at a moment no
 *           edge is in flight, so FIFO sample k is edge (count then) + k.
 *           A FIFO overrun, or edges and samples that stop matching (a
 *           sample with no edge, or a count that disagrees on two drains
 *           running), empties the FIFO and pairs them again (imu_overruns,
 *           imu_resyncs). A sample with no stamp gets the last one + a
 *           period (missed_drdy++). The temperature: every SENSORS_IMU_TEMP_US.
 *   high-g  read on its data-ready edge (EV_HIGHG); its DRDY is a level, so
 *           if no edge for 2 periods it is read anyway (missed_drdy++)
 *   baro    (D2 -> D1 x 9) repeated, each conversion its datasheet maximum
 *           (9.04 ms at OSR 4096) apart, so pressure comes at ~100 Hz and
 *           the temperature it is compensated with is at most 10
 *           conversions old (no DRDY pin)
 *
 * A sensor whose init fails, or that fails SENSORS_MAX_ERRORS reads in a
 * row, is re-initialized every SENSORS_RETRY_US until it answers.
 */

#include <stdbool.h>
#include <stdint.h>

#include "dev_bus.h"
#include "dev_ms5611.h"
#include "fc_config.h"
#include "flight_detect.h"
#include "records.h"

#ifdef __cplusplus
extern "C" {
#endif

#define SENSORS_EV_IMU (1U << 0)
#define SENSORS_EV_HIGHG (1U << 1)

/* The IMU at the chip's top ODR (6667 Hz, FIFO): what imu_odr_hz = 6667
 * gives (the default), and the rate the host tests drive. */
#define SENSORS_IMU_PERIOD_US 150U /* 6667 Hz (ISM330DHCX ODR) */
#define SENSORS_IMU_BATCH 13U      /* edges per wake: 1.95 ms at 6667 Hz */
/* The IMU temperature (OUT_TEMP) is read this often, not every batch. */
#define SENSORS_IMU_TEMP_US 100000U
#define SENSORS_HIGHG_PERIOD_US 2500U /* 400 Hz (H3LIS100DL ODR) */
#define SENSORS_BARO_STEP_US 9040U    /* OSR 4096 conversion, max (datasheet) */
#define SENSORS_BARO_TEMP_EVERY 10U   /* one D2 per 10 conversions */
/* More edges than the FIFO's 219 samples: no stamp is overwritten while
 * the FIFO still holds its sample. */
#define SENSORS_EDGE_RING 256U
#define SENSORS_RETRY_US 1000000U
#define SENSORS_MAX_ERRORS 3U

typedef record_sink_t sensors_sink_t;

/* The IMU's data-ready edges, kept by the board (board_exti_ring): edge k's
 * time is t_us[k & (SENSORS_EDGE_RING - 1)], and *count edges have come. */
typedef struct {
    const volatile uint32_t* t_us;
    const volatile uint32_t* count;
} sensors_edges_t;

typedef struct {
    bool ok;
    int last_error;        /* DEV_* of the last failure */
    uint32_t samples;      /* records produced */
    uint32_t missed_drdy;  /* reads done on timeout, not on an edge */
    uint32_t errors;       /* failed reads */
    uint32_t inits;        /* init attempts */
    uint32_t error_streak; /* consecutive failed reads */
    uint32_t retry_at_us;
} sensors_device_t;

/* Register values and periods from the settings (sensors_settings). */
typedef struct {
    uint8_t imu_ctrl1_xl, imu_ctrl2_g, highg_ctrl1, baro_osr_step;
    uint32_t imu_period_us, highg_period_us, baro_step_us;
    uint32_t imu_batch;    /* EV_IMU every this many edges (board_exti_ring) */
    uint32_t imu_accel_ug; /* accel sensitivity, ug/LSB (61 at 2 g .. 488) */
    flight_detect_params_t detect; /* the det_* settings */
} sensors_settings_t;

sensors_settings_t sensors_settings(const fc_config_t* c);

typedef struct {
    /* Set before sensors_core_init; all zero = the defaults. */
    sensors_settings_t settings;
    dev_bus_t imu_bus, highg_bus, baro_bus;
    sensors_edges_t imu_edges;
    sensors_sink_t sink;
    sensors_device_t imu, highg, baro;
    uint32_t imu_last_us, highg_last_us;
    /* IMU FIFO: synced = FIFO sample k is edge imu_edge + k */
    bool imu_synced;
    uint32_t imu_edge;   /* edge index of the next sample out */
    uint32_t imu_last_t; /* stamp of the last sample out */
    int16_t imu_temp;    /* latest temperature (SENSORS_IMU_TEMP_US) */
    uint32_t imu_temp_due_us;
    int16_t imu_gyro[3];   /* a half-read time slot: gyro word first, */
    int16_t imu_accel[3];  /* accel word, or the other way round */
    uint8_t imu_have;      /* 1 gyro, 2 accel */
    uint8_t imu_cnt;       /* their TAG_CNT */
    uint8_t imu_skew;      /* drains in a row with edges != samples */
    uint32_t imu_overruns; /* FIFO overran: samples lost, resynced */
    uint32_t imu_resyncs;  /* edges and samples stopped matching */
    ms5611_prom_t prom;
    uint8_t baro_phase;      /* 0 start, 1 D1 converting, 2 D2 converting */
    uint8_t baro_since_temp; /* D1 conversions since the last D2 */
    bool baro_have_d2;
    uint32_t baro_due_us;
    uint32_t baro_d2;
    /* Launch/apogee/landing (flight_detect.h): fed every IMU
     * and barometer sample while detect_on (sensors_core_detect). */
    bool detect_on;
    flight_detect_t detect;
    /* Latest sample of each, for low-rate readers (telemetry). */
    rec_imu_t imu_latest;
    rec_highg_t highg_latest;
    rec_baro_t baro_latest;
} sensors_core_t;

/* Buses and sink must be set before init. Initializes all three sensors. */
void sensors_core_init(sensors_core_t* core, uint32_t now_us);

/* Idle: power the IMU and high-g down (DRDY stops) and drop any barometer
 * conversion; the MS5611 is in standby whenever it is not converting.
 * sensors_core_init() starts everything again. */
void sensors_core_stop(sensors_core_t* core);

/* Launch/apogee/landing detection on or off. Turned on, it starts afresh
 * (a new arming); its REC_EVENT records go to the sink with the samples. */
void sensors_core_detect(sensors_core_t* core, bool on);
/* A launch was detected this arming. */
bool sensors_core_launched(const sensors_core_t* core);

/* Handle events (SENSORS_EV_*), then any timeouts. The IMU's edge times
 * come from core->imu_edges; the high-g's from highg_edge_us. */
void sensors_core_step(sensors_core_t* core, uint32_t events,
                       uint32_t highg_edge_us, uint32_t now_us);

/* Microseconds until the next deadline (baro step, DRDY timeout, retry). */
uint32_t sensors_core_wait_us(const sensors_core_t* core, uint32_t now_us);

#ifdef __cplusplus
}
#endif
#endif
