#include "sensors_task.h"

#include "backup_thin.h"
#include "board.h"
#include "board_config.h"
#include "board_devbus.h"
#include "board_exti.h"
#include "board_spi.h"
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

/* How busy this task is: the share of wall time between waking from
 * osThreadFlagsWait and waiting again, per 1 s window, in permille. It runs
 * at osPriorityRealtime, so every task below it gets at most the rest. */
#define CPU_WINDOW_US 1000000U
static volatile uint16_t cpu_permille;     /* the last full window */
static volatile uint16_t cpu_permille_max; /* the highest since the start */
static uint32_t cpu_window_start_us, cpu_window_busy_us;

/* PROFILE (diagnostic): where the busy time goes, per 1 s window. Only the
 * sensors task touches the accumulators. */
static uint32_t prof_acc[SENSORS_PROF_COUNT];
static volatile uint32_t prof_last[SENSORS_PROF_COUNT];

static int prof_xfer(void* ctx, const uint8_t* tx, uint8_t* rx, uint16_t len) {
    board_spi_device_t device = *(const board_spi_device_t*)ctx;
    uint32_t deadline = board_now_ms() + BOARD_DEVBUS_FRAME_MS;
    uint32_t t0 = board_time_us();
    board_spi_status_t st = board_spi_lock(device, deadline);
    const bool locked = st == BOARD_SPI_OK;
    uint32_t t1 = board_time_us();
    if (locked) {
        st = board_spi_frame(device, tx, rx, len, deadline);
    }
    uint32_t t2 = board_time_us();
    if (locked) {
        board_spi_unlock(device);
    }
    uint32_t t3 = board_time_us();
    prof_acc[SENSORS_PROF_XFERS]++;
    prof_acc[SENSORS_PROF_LOCK_US] += (t1 - t0) + (t3 - t2);
    prof_acc[SENSORS_PROF_FRAME_US] += t2 - t1;
    prof_acc[SENSORS_PROF_BYTES] += len;
    return st == BOARD_SPI_OK ? DEV_OK : DEV_ERR_BUS;
}

static void cpu_account(uint32_t busy_us, uint32_t now_us) {
    cpu_window_busy_us += busy_us;
    prof_acc[SENSORS_PROF_WAKES]++;
    uint32_t span = now_us - cpu_window_start_us;
    if (span < CPU_WINDOW_US) {
        return;
    }
    for (int i = 0; i < SENSORS_PROF_COUNT; ++i) {
        prof_last[i] = prof_acc[i];
        prof_acc[i] = 0;
    }
    uint64_t p = (uint64_t)cpu_window_busy_us * 1000U / span;
    uint16_t v = (uint16_t)(p > 1000U ? 1000U : p);
    cpu_permille = v;
    if (v > cpu_permille_max) {
        cpu_permille_max = v;
    }
    cpu_window_start_us = now_us;
    cpu_window_busy_us = 0;
}

/* The NAND backup's share of the records (backup_thin.h). */
static backup_thin_t backup;

static void to_emmc(void* ctx, uint8_t type, const void* data, uint8_t len) {
    (void)ctx;
    /* Non-blocking; false outside ARMED/LAUNCHED/RECOVERY or when every
     * chunk is full (the log counts and reports drops itself). */
    uint32_t t = osKernelGetTickCount();
    uint32_t t0 = board_time_us();
    (void)emmc_log_append(emmc_stm32_log(), type, t, data, len);
    uint32_t t1 = board_time_us();
    if (backup_thin_keep(&backup, type, data, len)) { /* IMU at ~1 kHz */
        (void)emmc_log_append(nand_stm32_log(), type, t, data, len);
    }
    uint32_t t2 = board_time_us();
    prof_acc[SENSORS_PROF_RECORDS]++;
    prof_acc[SENSORS_PROF_EMMC_US] += t1 - t0;
    prof_acc[SENSORS_PROF_NAND_US] += t2 - t1;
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
    core.imu_bus.xfer = prof_xfer; /* PROFILE: same transfer, timed */
    core.highg_bus.xfer = prof_xfer;
    core.baro_bus.xfer = prof_xfer;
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
                cpu_permille = 0; /* the peak stays until the next start */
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
            backup_thin_init(&backup); /* this arming's backup */
            sensors_core_init(&core, board_time_us());
            osMutexRelease(snapshot_lock);
            active = true;
            cpu_window_start_us = board_time_us(); /* a fresh start */
            cpu_window_busy_us = 0;
            cpu_permille = 0;
            cpu_permille_max = 0;
        }
        uint32_t wait_us = sensors_core_wait_us(&core, board_time_us());
        uint32_t ticks = (wait_us + 999U) / 1000U; /* 1 kHz tick */
        uint32_t flags = osThreadFlagsWait(
            SENSORS_EV_IMU | SENSORS_EV_HIGHG | EV_MODE, osFlagsWaitAny, ticks);
        if (flags & osFlagsError) {
            flags = 0; /* timeout: deadlines only */
        }
        flags &= ~EV_MODE; /* re-checked at the top of the loop */
        const uint32_t woke_us = board_time_us();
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
        const uint32_t done_us = board_time_us();
        cpu_account(done_us - woke_us, done_us);
    }
}

uint16_t sensors_task_cpu_permille(void) {
    return cpu_permille;
}

uint16_t sensors_task_cpu_permille_max(void) {
    return cpu_permille_max;
}

uint32_t sensors_task_prof(int which) {
    return which >= 0 && which < SENSORS_PROF_COUNT ? prof_last[which] : 0U;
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
