#ifndef STAR_EMMC_STM32_H
#define STAR_EMMC_STM32_H

/*
 * Board side of the eMMC flight log: emmc_port_t on SDMMC1 (4-bit, IDMA),
 * the log's RAM buffers in AXI SRAM, and the writer task.
 *
 * NOT YET COMPILED: the STM32 build (PlatformIO env:flight) comes with
 * PR #165. The portable log it serves is host-tested (tests/emmc). What
 * integration still needs (linker section for the DMA buffers, SDMMC1
 * interrupt, writer task) is listed in EMMC-ARCHITECTURE.md, section 7.
 */

#include <stdbool.h>
#include <stdint.h>

#include "cmsis_os2.h"
#include "emmc_card.h"
#include "emmc_log.h"

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Create the mutex and completion semaphore and initialise the log. No card
 * I/O. Call once after osKernelInitialize(), before any task appends.
 */
emmc_status_t emmc_stm32_init(void);

/* The board's one flight log, for emmc_log_on_state()/emmc_log_append(). */
emmc_log_t* emmc_stm32_log(void);

/*
 * What start() read from the card (CID/EXT_CSD) and emmc_card_check()'s
 * verdict. Valid once the log has mounted (first service after Arm);
 * returns NULL before.
 */
const emmc_card_info_t* emmc_stm32_card(uint32_t* issues);

/*
 * A card's writer task and the calls it runs between its transfers, so no
 * card access overlaps another (CMD13 checks, log reads). One per card:
 * emmc_stm32_writer() here, nand_stm32_writer() for the SD NAND.
 */
typedef struct {
    emmc_log_t* log;
    uint8_t* read_buf; /* one block, DMA-reachable: USB reads land here */
    uint32_t wait_ms;  /* how long a call waits for the writer */
    osMutexId_t lock;
    osSemaphoreId_t done;
    void (*volatile fn)(void* ctx);
    void* volatile ctx;
    osThreadId_t task;
    struct { /* the read-back call in progress */
        emmc_status_t st;
        uint32_t start, max, k;
        uint32_t *n, *total;
        emmc_log_session_t* out;
        uint8_t* block;
        uint32_t seed, elapsed_ms;
        emmc_log_check_t check;
    } req;
} emmc_writer_t;

/* Its mutex and semaphore; false if the RTOS has no room. */
bool emmc_writer_init(emmc_writer_t* w);

/* Run fn(ctx) in w's writer task between its transfers. Waits up to
 * w->wait_ms; false if the writer is not running or did not get to it (fn
 * may still run once, so ctx must outlive the call: make it static). Any
 * task but the writer. */
bool emmc_writer_call(emmc_writer_t* w, void (*fn)(void* ctx), void* ctx);

/* The writer task's loop: emmc_log_service(), then a pending call; beat:
 * health_task_beat(HEALTH_LOG) each pass. Never returns. */
void emmc_writer_run(emmc_writer_t* w, bool beat);

/* Reading the log back (USB): emmc_log_open / _sessions / _read / _wipe /
 * _check, run in the writer task through emmc_writer_call.
 * EMMC_ERR_TIMEOUT if the writer did not get to it. *elapsed_ms: how long
 * the check's write + read-back took. */
emmc_status_t emmc_writer_open(emmc_writer_t* w);
emmc_status_t emmc_writer_sessions(emmc_writer_t* w, uint32_t start,
                                   emmc_log_session_t* out, uint32_t max,
                                   uint32_t* n, uint32_t* total);
emmc_status_t emmc_writer_read(emmc_writer_t* w, uint32_t k,
                               uint8_t out[EMMC_BLOCK_SIZE]);
emmc_status_t emmc_writer_wipe(emmc_writer_t* w);
emmc_status_t emmc_writer_check(emmc_writer_t* w, uint32_t seed,
                                emmc_log_check_t* out, uint32_t* elapsed_ms);

/* The eMMC's writer (calls wait up to 2 s). */
emmc_writer_t* emmc_stm32_writer(void);

/* emmc_writer_call on the eMMC's writer. */
bool emmc_stm32_call(void (*fn)(void* ctx), void* ctx);

/* The writer: loops emmc_log_service(). Run at low priority. */
void emmc_stm32_writer_task(void* argument);

#ifdef __cplusplus
}
#endif
#endif
