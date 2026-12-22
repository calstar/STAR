/*
 * The bridge between the firmware and the GUI. One row per value:
 *
 *   type  firmware expression  =  GUI name  unit  labels
 *
 * The GUI shows the rows it is sent, in this order: add, rename or remove a
 * row here and the GUI follows, with no GUI change. The expression is read
 * when the row is sent. Labels name an enum's values, from 0. The GUI reads
 * only "state", "flags" and "stream_rate_hz" itself; keep those names.
 */
#include "gui_map.h"

#include "board_bringup.h"
#include "board_chips.h"
#include "board_config.h"
#include "bringup_task.h"
#include "cmsis_os2.h"
#include "emmc_stm32.h"
#include "gnss_task.h"
#include "health_task.h"
#include "idle_task.h"
#include "mode.h"
#include "nand_stm32.h"
#include "radio_task.h"
#include "sensors_task.h"
#include "usb_frame.h"
#include "usb_link.h"

#define FLIGHT "SELF_TEST,IDLE,ARMED,LAUNCHED,RECOVERY"
#define BATTERY "UNKNOWN,OK,WARN,FAIL,USB,INVALID"
#define RESULT "PENDING,PASS,FAIL,TIMEOUT,NOT_CONFIGURED,NOT_IMPLEMENTED"
#define DISK "UNMOUNTED,MOUNTED,FULL,FAULT"
#define ROLE "TRANSMITTER,RECEIVER" /* FC_ROLE_*, as this boot runs */
/* flight_detect: the last event seen this arming (recorded only) */
#define DETECTED "NOTHING,LAUNCH,APOGEE,LANDING"
#define FIX "NO_FIX,DEAD_RECKONING,2D,3D,GNSS_DR,TIME_ONLY"
/* SetupStep (sx1262_setup.h): OK, or the first start-up step that failed */
#define SETUP                                                              \
    "OK,STANDBY,REGULATOR,TCXO,CALIBRATE,RF_SWITCH,PACKET_TYPE,FREQUENCY," \
    "IMAGE_CAL,PA_CONFIG,TX_PARAMS,BUFFER_BASE,MODULATION,PACKET_PARAMS,"  \
    "IRQ_MAP,TX_CLAMP,SYNC_WORD,DEVICE_ERRORS,START_RX"

/* clang-format off */
#define GUI_MAP(X)                                                                          \
    X(U8,  board_config_boot_role(),              "role",                "",       ROLE)    \
    X(U8,  app_state(),                           "state",               "",       FLIGHT)  \
    X(U8,  flags(),                               "flags",               "",       "")      \
    X(U32, osKernelGetTickCount(),                "uptime",              "ms",     "")      \
    X(U16, idle->last.supply_mv,                  "battery",             "mV",     "")      \
    X(U8,  idle->last.battery,                    "battery_state",       "",       BATTERY) \
    X(U32, idle->last.sequence,                   "idle_heartbeats",     "",       "")      \
    X(U8,  idle->last.previous_send,              "idle_last_send",      "",       RESULT)  \
    X(U16, report.adc[0],                         "adc_vbat",            "counts", "")      \
    X(U16, report.adc[1],                         "adc_ext_sense_1",     "counts", "")      \
    X(U16, report.adc[2],                         "adc_pyro_1_cont",     "counts", "")      \
    X(U16, report.adc[3],                         "adc_pyro_2_cont",     "counts", "")      \
    X(U16, report.adc[4],                         "adc_ext_sense_2",     "counts", "")      \
    X(U16, report.adc[5],                         "adc_alt_curr",        "counts", "")      \
    X(U16, report.adc[6],                         "adc_curr",            "counts", "")      \
    X(U32, radio.setup_attempts,                  "radio_setups",        "",       "")      \
    X(U32, radio.frames_ok,                       "radio_rx_ok",         "",       "")      \
    X(U32, radio.frames_dropped,                  "radio_rx_dropped",    "",       "")      \
    X(U32, radio.crc_errors,                      "radio_rx_crc",        "",       "")      \
    X(U32, radio.radio_errors,                    "radio_errors",        "",       "")      \
    X(U32, radio.tx_ok,                           "radio_tx_ok",         "",       "")      \
    X(U32, radio.tx_timeouts,                     "radio_tx_timeouts",   "",       "")      \
    X(U32, radio.arms,                            "radio_arms",          "",       "")      \
    X(U32, radio.disarms,                         "radio_disarms",       "",       "")      \
    X(U8,  radio.chip_mode,                       "radio_chip_mode",     "",       "")      \
    X(U16, radio.chip_irq,                        "radio_chip_irq",      "",       "")      \
    X(U16, radio.chip_rx,                         "radio_chip_rx",       "",       "")      \
    X(U16, radio.chip_crc,                        "radio_chip_crc",      "",       "")      \
    X(U16, radio.chip_header,                     "radio_chip_header",   "",       "")      \
    X(U32, radio.chip_reads,                      "radio_chip_reads",    "",       "")      \
    X(U32, radio.chip_not_rx,                     "radio_chip_not_rx",   "",       "")      \
    X(U32, radio.tx_held,                         "radio_tx_held",       "",       "")      \
    X(I16, radio.noise_min_x2 / 2,                "radio_noise_min",     "dBm",    "")      \
    X(I16, radio.noise_max_x2 / 2,                "radio_noise_max",     "dBm",    "")      \
    X(U8,  rx.type,                               "radio_rx_type",       "",       "")      \
    X(U32, rx.at_ms,                              "radio_rx_at",         "ms",     "")      \
    X(I16, rx.rssi_x2 / 2,                        "radio_rx_rssi",       "dBm",    "")      \
    X(I16, rx.snr_x4 * 10 / 4,                    "radio_rx_snr",        "dB/10",  "")      \
    X(U8,  radio.setup_step,                      "radio_setup",         "",       SETUP)   \
    X(U8,  self_test(SELF_TEST_DEVICE_IMU),       "self_test_imu",       "",       RESULT)  \
    X(U8,  self_test(SELF_TEST_DEVICE_HIGH_G),    "self_test_high_g",    "",       RESULT)  \
    X(U8,  self_test(SELF_TEST_DEVICE_BAROMETER), "self_test_barometer", "",       RESULT)  \
    X(U8,  self_test(SELF_TEST_DEVICE_ETHERNET),  "self_test_ethernet",  "",       RESULT)  \
    X(U8,  self_test(SELF_TEST_DEVICE_RADIO),     "self_test_radio",     "",       RESULT)  \
    X(U8,  self_test(SELF_TEST_DEVICE_GNSS),      "self_test_gnss",      "",       RESULT)  \
    X(U8,  self_test(SELF_TEST_DEVICE_NAND),      "self_test_nand",      "",       RESULT)  \
    X(U8,  self_test(SELF_TEST_DEVICE_EMMC),      "self_test_emmc",      "",       RESULT)  \
    X(U8,  gnss->latest.fix_type,                 "gnss_fix",            "",       FIX)     \
    X(U8,  gnss->latest.num_sv,                   "gnss_satellites",     "",       "")      \
    X(U8,  emmc->disk,                            "emmc",                "",       DISK)    \
    X(U32, log_used(emmc),                        "emmc_blocks_used",    "",       "")      \
    X(U32, emmc->capacity,                        "emmc_blocks_total",   "",       "")      \
    X(U32, emmc->stats.dropped,                   "emmc_dropped",        "",       "")      \
    X(U8,  nand->disk,                            "nand",                "",       DISK)    \
    X(U32, log_used(nand),                        "nand_blocks_used",    "",       "")      \
    X(U32, nand->capacity,                        "nand_blocks_total",   "",       "")      \
    X(U32, nand->stats.dropped,                   "nand_dropped",        "",       "")      \
    X(U32, nand->stats.write_errors,              "nand_write_errors",   "",       "")      \
    X(U32, nand->stats.chunks_written,            "nand_chunks_written", "",       "")      \
    X(U32, nand_stm32_diag(0),                    "nand_start_diag",     "",       "")      \
    X(U32, nand_stm32_diag(1),                    "nand_io_diag",        "",       "")      \
    X(U32, nand_stm32_diag(2),                    "nand_starts",         "",       "")      \
    X(U32, nand_stm32_diag(3),                    "nand_csd_retries",    "",       "")      \
    X(U32, nand_stm32_diag(4),                    "nand_data_diag",      "",       "")      \
    X(U32, nand_stm32_diag(5),                    "nand_crc_diag",       "",       "")      \
    X(U32, nand_stm32_diag(6),                    "nand_head_diag",      "",       "")      \
    X(U32, nand_stm32_diag(7),                    "nand_data_fails",     "",       "")      \
    X(U32, sensor_errors(),                       "sensor_errors",       "",       "")      \
    X(U32, sensors.imu_overruns,                  "sensor_imu_overruns", "",       "")      \
    X(U32, sensors.imu_resyncs,                   "sensor_imu_resyncs",  "",       "")      \
    X(U32, sensors.imu.missed_drdy,               "sensor_imu_unstamped", "",      "")      \
    X(U8,  sensors.detect_on ? sensors.detect.done : 0U, "sensor_detected", "", DETECTED) \
    X(U16, sensors_task_cpu_permille(),           "sensors_cpu",         "permille", "")    \
    X(U16, sensors_task_cpu_permille_max(),       "sensors_cpu_max",     "permille", "")    \
    X(U32, sensors_task_prof(SENSORS_PROF_WAKES),    "prof_wakes",    "/s", "")             \
    X(U32, sensors_task_prof(SENSORS_PROF_XFERS),    "prof_xfers",    "/s", "")             \
    X(U32, sensors_task_prof(SENSORS_PROF_BYTES),    "prof_bytes",    "/s", "")             \
    X(U32, sensors_task_prof(SENSORS_PROF_LOCK_US),  "prof_lock_us",  "us/s", "")           \
    X(U32, sensors_task_prof(SENSORS_PROF_FRAME_US), "prof_frame_us", "us/s", "")           \
    X(U32, sensors_task_prof(SENSORS_PROF_RECORDS),  "prof_records",  "/s", "")             \
    X(U32, sensors_task_prof(SENSORS_PROF_EMMC_US),  "prof_emmc_us",  "us/s", "")           \
    X(U32, sensors_task_prof(SENSORS_PROF_NAND_US),  "prof_nand_us",  "us/s", "")           \
    X(U32, health_task_faults(),                  "task_faults",         "",       "")      \
    X(U32, g_bringup_report.report.reset_flags,   "reset_flags",         "",       "")      \
    X(U8,  boot_result(SELF_TEST_DEVICE_RADIO),   "boot_radio",          "",       RESULT)  \
    X(U32, boot_diag(SELF_TEST_DEVICE_RADIO),     "boot_radio_diag",     "",       "")      \
    X(U16, usb_link_rate_hz(),                    "stream_rate_hz",      "Hz",     "")
/* clang-format on */

enum { GUI_U8, GUI_U16, GUI_U32, GUI_I8, GUI_I16, GUI_I32 };
#define RAW_U8(e) ((uint32_t)(uint8_t)(e))
#define RAW_U16(e) ((uint32_t)(uint16_t)(e))
#define RAW_U32(e) ((uint32_t)(e))
#define RAW_I8(e) ((uint32_t)(int32_t)(int8_t)(e))
#define RAW_I16(e) ((uint32_t)(int32_t)(int16_t)(e))
#define RAW_I32(e) ((uint32_t)(int32_t)(e))

static const struct {
    uint8_t type;
    const char *name, *unit, *labels;
} rows[] = {
#define X(type, expr, name, unit, labels) {GUI_##type, name, unit, labels},
    GUI_MAP(X)
#undef X
};
#define COUNT (sizeof rows / sizeof rows[0])

/* Every row fits one VALUE payload (7 bytes + three NUL-ended strings), or
 * the build stops here instead of the row going out empty. */
#define X(type, expr, name, unit, labels)                               \
    _Static_assert(7U + sizeof(name) + sizeof(unit) + sizeof(labels) <= \
                       GUI_VALUE_MAX,                                   \
                   "gui_map row " name " is longer than GUI_VALUE_MAX");
GUI_MAP(X)
#undef X

static uint32_t values[COUNT];
static sensors_core_t sensors; /* a snapshot: too big for the stack */
static const idle_t* idle;
static const gnss_core_t* gnss;
static radio_status_t radio;
static radio_rx_t rx;          /* the last frame the rocket heard */
static status_report_t report; /* the last Idle report (idle_task.c) */
static const emmc_log_t* emmc;
static const emmc_log_t* nand;

static uint8_t flags(void) {
    /* bit 0 on USB power, 1 settings not saved, 2 streaming, 3 flash held
     * no settings at boot (running the defaults) */
    return (uint8_t)((board_bringup_on_usb() ? 1U : 0U) |
                     (board_config_unsaved() ? 2U : 0U) |
                     (usb_link_rate_hz() ? 4U : 0U) |
                     (board_config_from_defaults() ? 8U : 0U));
}

/* The last live check (Idle report or USB SELF_TEST), else the boot result. */
static uint8_t self_test(uint16_t id) {
    return board_chips_result(id);
}

/* The boot self-test's own result and diagnostic for a chip (the live rows
 * above are overwritten by later checks). The diagnostic codes are in
 * self_test_devices.h / board_bringup.h; without an ST-Link this row is the
 * only way to read them. */
static const self_test_device_status_t* boot_entry(uint16_t id) {
    const self_test_status_t* s = &g_bringup_report.self_test;
    for (uint8_t i = 0; i < s->device_count && i < SELF_TEST_MAX_DEVICES; ++i) {
        if (s->devices[i].device_id == id) {
            return &s->devices[i];
        }
    }
    return NULL;
}

static uint8_t boot_result(uint16_t id) {
    const self_test_device_status_t* d = boot_entry(id);
    return d ? (uint8_t)d->reply.result : 0U;
}

static uint32_t boot_diag(uint16_t id) {
    const self_test_device_status_t* d = boot_entry(id);
    return d ? (uint32_t)d->reply.diagnostic : 0U;
}

static uint32_t log_used(const emmc_log_t* log) {
    return log->disk == EMMC_DISK_UNMOUNTED
               ? 0U
               : log->head - log->config.data_start_lba;
}

static uint32_t sensor_errors(void) {
    return sensors.imu.errors + sensors.highg.errors + sensors.baro.errors;
}

uint8_t gui_map_count(void) {
    return (uint8_t)COUNT;
}

void gui_map_read(void) {
    sensors_task_snapshot(&sensors);
    idle = idle_task_state();
    gnss = gnss_task_core();
    radio_task_status(&radio);
    radio_task_last_rx(&rx);
    idle_task_last_status(&report);
    emmc = emmc_stm32_log();
    nand = nand_stm32_log();
    size_t i = 0;
#define X(type, expr, name, unit, labels) values[i++] = RAW_##type(expr);
    GUI_MAP(X)
#undef X
}

uint16_t gui_map_value(uint8_t i, uint8_t* out) {
    if (i >= COUNT) {
        return 0;
    }
    return usb_frame_value(out, GUI_VALUE_MAX, i, (uint8_t)COUNT, rows[i].type,
                           values[i], rows[i].name, rows[i].unit,
                           rows[i].labels);
}
