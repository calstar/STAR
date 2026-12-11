#include "sensors_task.h"

#include "board_config.h"
#include "board_devbus.h"
#include "board_exti.h"
#include "board_time.h"
#include "cmsis_os2.h"
#include "emmc_stm32.h"
#include "health_task.h"
#include "main.h"
#include "mode.h"
#include "nand_stm32.h"

#define EV_MODE (1U << 4) /* sensors_task_set_active() */

static sensors_core_t core;
/* Every IMU data-ready edge's time, written by the EXTI ISR. */
static volatile uint32_t imu_edge_t[SENSORS_EDGE_RING];
static volatile uint32_t imu_edge_count;
static osMutexId_t snapshot_lock;
static osThreadId_t thread;
static volatile bool want_active; /* written by the mode, read here */
static volatile bool restart;     /* a chip check ran: init the chips again */

static void to_emmc(void* ctx, uint8_t type, const void* data, uint8_t len) {
    (void)ctx;
    /* Non-blocking; false outside ARMED/LAUNCHED/RECOVERY or when every
     * chunk is full (the log counts and reports drops itself). */
    uint32_t t = osKernelGetTickCount();
    (void)emmc_log_append(emmc_stm32_log(), type, t, data, len);
    (void)emmc_log_append(nand_stm32_log(), type, t, data, len); /* backup */
}

static void sensors_task(void* argument) {
    (void)argument;
    osThreadId_t self = osThreadGetId();
    board_exti_ring(IMU_INT1_Pin, imu_edge_t, SENSORS_EDGE_RING - 1U,
                    &imu_edge_count, SENSORS_IMU_BATCH);
    board_exti_route(IMU_INT1_Pin, self, SENSORS_EV_IMU);
    board_exti_route(ACCEL_INT_1_Pin, self, SENSORS_EV_HIGHG);

    core.imu_bus = board_devbus(BOARD_SPI_IMU);
    core.highg_bus = board_devbus(BOARD_SPI_HIGH_G);
    core.baro_bus = board_devbus(BOARD_SPI_BARO);
    core.sink.record = to_emmc;
    core.imu_edges.t_us = imu_edge_t;
    core.imu_edges.count = &imu_edge_count;

    bool active = false; /* chips sit in power-down until the first start */
    for (;;) {
        if (!want_active) {
            if (active) {
                osMutexAcquire(snapshot_lock, osWaitForever);
                sensors_core_stop(&core); /* Idle: power down */
                osMutexRelease(snapshot_lock);
                active = false;
            }
            health_task_set_active(HEALTH_SENSORS, false);
            (void)osThreadFlagsWait(EV_MODE, osFlagsWaitAny, osWaitForever);
            continue;
        }
        if (!active) {
            health_task_set_active(HEALTH_SENSORS, true);
            osMutexAcquire(snapshot_lock, osWaitForever);
            restart = false;
            fc_config_t cfg = board_config_get(); /* this arming's settings */
            core.settings = sensors_settings(&cfg);
            /* The IMU is powered down here: no edge while the ring moves. */
            board_exti_ring(IMU_INT1_Pin, imu_edge_t, SENSORS_EDGE_RING - 1U,
                            &imu_edge_count, core.settings.imu_batch);
            sensors_core_init(&core, board_time_us());
            osMutexRelease(snapshot_lock);
            active = true;
        }
        uint32_t wait_us = sensors_core_wait_us(&core, board_time_us());
        uint32_t ticks = (wait_us + 999U) / 1000U; /* 1 kHz tick */
        uint32_t flags = osThreadFlagsWait(
            SENSORS_EV_IMU | SENSORS_EV_HIGHG | EV_MODE, osFlagsWaitAny, ticks);
        if (flags & osFlagsError) {
            flags = 0; /* timeout: deadlines only */
        }
        flags &= ~EV_MODE; /* re-checked at the top of the loop */
        osMutexAcquire(snapshot_lock, osWaitForever);
        if (restart) {
            osMutexRelease(snapshot_lock);
            active = false; /* re-init at the top, with the chips as left */
            continue;
        }
        /* Launch/apogee/landing: looked for while the log records (ARMED
         * on), afresh each arming. Recorded only: nothing acts on them. */
        bool detect = flight_state_logs_to_emmc(app_state());
        if (detect && !core.detect_on) { /* arming: the latest det_* */
            fc_config_t cfg = board_config_get();
            core.settings.detect = sensors_settings(&cfg).detect;
        }
        sensors_core_detect(&core, detect);
        sensors_core_step(&core, flags, board_exti_last_us(ACCEL_INT_1_Pin),
                          board_time_us());
        osMutexRelease(snapshot_lock);
        health_task_beat(HEALTH_SENSORS);
    }
}

void sensors_task_snapshot(sensors_core_t* out) {
    osMutexAcquire(snapshot_lock, osWaitForever);
    *out = core;
    osMutexRelease(snapshot_lock);
}

bool sensors_task_start(void) {
    static const osMutexAttr_t lock_attr = {"sensors", osMutexPrioInherit, NULL,
                                            0};
    static const osThreadAttr_t attr = {
        .name = "sensors",
        .stack_size = 2048,
        .priority = osPriorityRealtime,
    };
    snapshot_lock = osMutexNew(&lock_attr);
    thread = snapshot_lock ? osThreadNew(sensors_task, NULL, &attr) : NULL;
    return thread != NULL;
}

void sensors_task_pause(void) {
    if (snapshot_lock) {
        (void)osMutexAcquire(snapshot_lock, osWaitForever);
    }
}

void sensors_task_resume(void) {
    if (snapshot_lock) {
        restart = true;
        (void)osMutexRelease(snapshot_lock);
    }
}

void sensors_task_set_active(bool on) {
    want_active = on;
    if (thread) {
        (void)osThreadFlagsSet(thread, EV_MODE);
    }
}
