#ifndef STAR_SENSORS_TASK_H
#define STAR_SENSORS_TASK_H

/*
 * Owns SPI3 (IMU, high-g, baro). Wakes on the IMU and high-g data-ready
 * interrupts (board_exti) or on sensors_core's next deadline, runs
 * sensors_core_step, and hands each record to the eMMC log. Highest
 * priority of the application tasks.
 */

#include <stdbool.h>

#include "sensors_core.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Starts stopped: chips stay in power-down until sensors_task_set_active. */
bool sensors_task_start(void);

/* true: init the three chips and sample; false: power them down (Idle).
 * Any task; takes effect on the sensors task's next wake. */
void sensors_task_set_active(bool on);

/* Snapshot of the latest samples and per-sensor counters (any task). */
void sensors_task_snapshot(sensors_core_t* out);

/* Hold the sensor buses for a chip check (board_chips_check). On resume a
 * running sensors task starts its chips over: the check may have left them
 * in any mode. No-ops before the task starts. */
void sensors_task_pause(void);
void sensors_task_resume(void);

/* This task's busy share in permille: the last 1 s window (0 while
 * stopped), and the highest window since the sensors last started (each
 * arming; kept after Un-arm until the next start). */
uint16_t sensors_task_cpu_permille(void);
uint16_t sensors_task_cpu_permille_max(void);

/* PROFILE (diagnostic): totals over the last 1 s window. */
enum {
    SENSORS_PROF_WAKES,    /* task wakes */
    SENSORS_PROF_XFERS,    /* SPI transfers to the three sensors */
    SENSORS_PROF_BYTES,    /* bytes in them */
    SENSORS_PROF_LOCK_US,  /* in the bus lock + unlock */
    SENSORS_PROF_FRAME_US, /* in the chip-select frame (HAL transfer) */
    SENSORS_PROF_RECORDS,  /* records sent to the logs */
    SENSORS_PROF_EMMC_US,  /* in emmc_log_append */
    SENSORS_PROF_NAND_US,  /* in the NAND backup's emmc_log_append */
    SENSORS_PROF_COUNT
};
uint32_t sensors_task_prof(int which);

#ifdef __cplusplus
}
#endif
#endif
