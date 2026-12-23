/*
 * emmc_port_t on SPI4 for U10, the ZDSD01GLGEAG SD NAND, in SD SPI mode.
 *
 * Datasheet facts this file relies on (Zetta ZDSD01G/02G/04G, LCSC C2830323):
 *   - SD 2.0 compliant; 1 Gbit SLC with its own controller (ECC, wear
 *     levelling): the MCU sees 512-byte blocks, like the eMMC (pp. 1-2).
 *   - SPI mode: CS low during CMD0; >= 74 clocks with CS high after power-up
 *     (p. 16, 8.1). Init flow CMD0, CMD8, ACMD41, CMD58 (p. 9, 6.2.2).
 *   - Up to 50 MHz in SD mode; SPI mode runs default speed (<= 25 MHz). We
 *     use <= 8 MHz: ~1 MB/s, ~6x what the log needs (~176 kB/s).
 *   - Single-block erase is not allowed (CSD ERASE_BLK_EN, p. 14). The log
 *     never erases: it only ever writes forward.
 *   - 15-30 mA reading or writing, 150 uA standby (p. 10).
 *
 * The SD protocol pieces (frames, CRCs, CSD) are portable and host-tested
 * in src/chips/sd_spi.c. This file moves the bytes over board_spi.
 */
#include "nand_stm32.h"

#include "board.h"
#include "board_spi.h"
#include "board_time.h"
#include "cmsis_os2.h"
#include "main.h"
#include "sd_spi.h"

extern SPI_HandleTypeDef hspi4;

#define DEV BOARD_SPI_NAND
#define LOG_CHUNKS 5U         /* 80 KB: ~0.45 s of NAND stall at ~176 kB/s */
#define DATA_MAX_HZ 8000000UL /* SPI4 after init */
#define INIT_MAX_HZ 400000UL  /* identification */
#define DRAIN_BYTES 520U      /* > token + 512 data + 2 CRC */
#define INIT_MS 1000U         /* ACMD41 loop (SD spec: 1 s) */
#define TOKEN_TRIES 2000U     /* bytes to wait for a read data token */
#define DATA_START 2048UL     /* 1 MB: the log starts here, check gap below */

/* Not DMA buffers (SPI here is polled), but DTCM is tight: AXI SRAM. */
static emmc_log_chunk_t chunks[LOG_CHUNKS] BOARD_DMA_BUFFER;
static uint8_t scratch[EMMC_BLOCK_SIZE] BOARD_DMA_BUFFER;
static uint8_t read_buf[EMMC_BLOCK_SIZE] BOARD_DMA_BUFFER;

static emmc_log_t flight_log;
static osMutexId_t queue_mutex;
static bool block_addressed; /* SDHC (OCR CCS): LBA, else byte address */
static emmc_writer_t writer = {&flight_log, read_buf, 4000U}; /* 4 s calls */

/* DIAGNOSTIC (nand_stm32_diag): the last port_start, and the last failed
 * read or write: step << 24 | r1 << 16 | SPI4 kernel clock in 100 kHz. */
static volatile uint32_t diag_start, diag_io, diag_starts, diag_csd_retries;
static void note(volatile uint32_t* at, uint32_t step, uint8_t r1) {
    uint32_t k = HAL_RCCEx_GetPeriphCLKFreq(RCC_PERIPHCLK_SPI45) / 100000UL;
    *at = step << 24 | (uint32_t)r1 << 16 | (k & 0xFFFFU);
}

/* ---- SPI4 clock ---------------------------------------------------------- */

/* Slowest prescaler code whose SCK is <= max_hz (H7 MBR: divide by
 * 2^(code+1)). SPI must be disabled to change CFG1; HAL leaves it so. */
/* SPI4 is set up (main.c) with MasterKeepIOState off: between transfers,
 * when the HAL clears SPE, SCK is not driven at all (RM0468 CFG2.AFCNTR) and
 * PE2 has no pull. The SD protocol polls a byte at a time with CS low, so a
 * stray edge on the floating SCK clocks the card one bit on and every byte
 * after it is shifted: the CSD read failed (bad token or CRC) about 1 arming
 * in 6, when the sensors task preempts this one between bytes. Keep the
 * pins driven at their idle levels instead. SPE must be 0 to change CFG2. */
static void keep_io(void) {
    __HAL_SPI_DISABLE(&hspi4);
    SET_BIT(hspi4.Instance->CFG2, SPI_CFG2_AFCNTR);
    hspi4.Init.MasterKeepIOState = SPI_MASTER_KEEP_IO_STATE_ENABLE;
}

static void set_clock(uint32_t max_hz) {
    uint32_t kernel = HAL_RCCEx_GetPeriphCLKFreq(RCC_PERIPHCLK_SPI45);
    uint32_t code = 0;
    while (code < 7U && (kernel >> (code + 1U)) > max_hz) {
        ++code;
    }
    keep_io();
    MODIFY_REG(hspi4.Instance->CFG1, SPI_CFG1_MBR, code << SPI_CFG1_MBR_Pos);
    hspi4.Init.BaudRatePrescaler = code << SPI_CFG1_MBR_Pos;
}

/* ---- SD commands, caller holds the bus lock ------------------------------ */

static bool byte_in(uint8_t* b, uint32_t deadline) {
    return board_spi_shift(DEV, NULL, b, 1, deadline) == BOARD_SPI_OK;
}

/* MISO held low while the card programs; wait for it to let go. */
static bool wait_ready(uint32_t deadline) {
    uint8_t b = 0;
    for (uint32_t n = 0;; ++n) {
        if (!byte_in(&b, deadline)) {
            return false;
        }
        if (b == 0xFFU) {
            return true;
        }
        if ((n & 255U) == 255U) {
            osDelay(1U); /* long programs: let other low tasks run */
        }
    }
}

/* CS low, wait ready, frame, R1. CS stays low: the caller ends with end(). */
static bool command(uint8_t index, uint32_t arg, uint8_t* r1,
                    uint32_t deadline) {
    uint8_t frame[6];
    sd_command_frame(frame, index, arg);
    board_spi_select(DEV);
    *r1 = 0xFF;
    if (index != SD_CMD0_GO_IDLE && !wait_ready(deadline)) {
        return false;
    }
    if (board_spi_shift(DEV, frame, NULL, 6, deadline) != BOARD_SPI_OK) {
        return false;
    }
    if (index == SD_CMD12_STOP_TRANSMISSION && !byte_in(r1, deadline)) {
        return false; /* a stuff byte follows CMD12 */
    }
    for (int i = 0; i < 10 && !sd_is_r1(*r1); ++i) {
        if (!byte_in(r1, deadline)) {
            return false;
        }
    }
    return sd_is_r1(*r1);
}

static void end(uint32_t deadline) {
    board_spi_deselect(DEV);
    (void)board_spi_shift(DEV, NULL, NULL, 1, deadline); /* 8 clocks */
}

/* One command with R1 (and extra_len more response bytes), CS released. */
static bool simple(uint8_t index, uint32_t arg, uint8_t* r1, uint8_t* extra,
                   uint8_t extra_len, uint32_t deadline) {
    bool ok = command(index, arg, r1, deadline);
    if (ok && extra_len) {
        ok = board_spi_shift(DEV, NULL, extra, extra_len, deadline) ==
             BOARD_SPI_OK;
    }
    end(deadline);
    return ok;
}

/* After R1: the 0xFE token, len bytes, CRC16 (checked). */
/* DIAGNOSTIC: the last data_in failure. kind << 28 | token << 20 | HAL
 * ErrorCode (low 8) << 12 | count of 0xFF bytes waited (12 bits);
 * kind 1 token read, 2 wrong token, 3 data read, 4 CRC read, 5 CRC wrong.
 * diag_crc: received CRC << 16 | computed. diag_head: first 4 bytes. */
static volatile uint32_t diag_data, diag_crc, diag_head, diag_data_fails;
static bool data_fail(uint32_t kind, uint8_t token, uint32_t waited) {
    diag_data = kind << 28 | (uint32_t)token << 20 |
                (hspi4.ErrorCode & 0xFFU) << 12 | (waited & 0xFFFU);
    diag_data_fails++;
    return false;
}

static bool data_in(uint8_t* out, uint16_t len, uint32_t deadline) {
    uint8_t token = 0xFF, crc[2];
    uint32_t i = 0;
    for (; i < TOKEN_TRIES && token == 0xFFU; ++i) {
        if (!byte_in(&token, deadline)) {
            return data_fail(1, token, i);
        }
    }
    if (token != SD_DATA_TOKEN) {
        return data_fail(2, token, i);
    }
    /* The card is now sending the block: finish it, whatever the caller's
     * deadline. Abandoned, it stays queued in the card and the next command
     * clocks out its bytes as replies (Saleae, bench 2026-12-22: this task
     * paused 572 ms after 61 of 515 bytes at boot; every start-up after it
     * read old data as R1 until the log gave up). The rest is < 1 ms of bus
     * time, so a fresh second only waits out this task being paused. */
    deadline = board_now_ms() + 1000U;
    if (board_spi_shift(DEV, NULL, out, len, deadline) != BOARD_SPI_OK) {
        return data_fail(3, token, i);
    }
    if (board_spi_shift(DEV, NULL, crc, 2, deadline) != BOARD_SPI_OK) {
        return data_fail(4, token, i);
    }
    uint16_t got = (uint16_t)(crc[0] << 8 | crc[1]), want = sd_crc16(out, len);
    if (got != want) {
        diag_crc = (uint32_t)got << 16 | want;
        diag_head = (uint32_t)out[0] << 24 | (uint32_t)out[1] << 16 |
                    (uint32_t)out[2] << 8 | out[3];
        return data_fail(5, token, i);
    }
    return true;
}

static uint32_t address(uint32_t lba) {
    return block_addressed ? lba : lba * EMMC_BLOCK_SIZE;
}

/* ---- the port ------------------------------------------------------------ */

/* Clock out anything the card is still sending (a block or CSD whose read
 * was cut short, at most token + 512 + CRC) with CS low: else the next
 * command's reply is that data. 0xFF on MOSI is never a command. ~10 ms at
 * the init clock. */
static void drain(uint32_t deadline) {
    board_spi_select(DEV);
    (void)board_spi_shift(DEV, NULL, NULL, DRAIN_BYTES, deadline);
    board_spi_deselect(DEV);
}

static emmc_status_t port_start(void* context, uint32_t* block_count) {
    (void)context;
    /* This task is low priority: at power-up (and at Arm, if the card is
     * not mounted yet) the sensors task and the eMMC's mount take the CPU,
     * and a 3 s budget for the whole start-up ran out mid-CSD (bench
     * 2026-12-05: token 0xFE read, then the data timed out, and every retry
     * with it). Room for that, and a fresh second per CSD try below. */
    uint32_t deadline = board_now_ms() + 10000U;
    diag_starts++;
    if (board_spi_lock(DEV, deadline) != BOARD_SPI_OK) {
        note(&diag_start, 1, 0xFF);
        return EMMC_ERR_TIMEOUT;
    }
    emmc_status_t st = EMMC_ERR_IO;
    uint8_t r1 = 0xFF, r7[4], ocr[4], csd[16];
    uint32_t step = 2; /* CMD0 */
    set_clock(INIT_MAX_HZ);
    drain(deadline);
    (void)board_spi_idle_clocks(DEV, 10, deadline); /* >= 74 clocks, CS high */
    bool ok = false;
    for (int i = 0; i < 5 && !ok; ++i) {
        ok = simple(SD_CMD0_GO_IDLE, 0, &r1, NULL, 0, deadline) &&
             r1 == SD_R1_IDLE;
    }
    if (!ok) {
        goto done;
    }
    step = 3; /* CMD8 */
    if (!simple(SD_CMD8_SEND_IF_COND, SD_CMD8_ARG, &r1, r7, 4, deadline) ||
        r1 != SD_R1_IDLE || !sd_r7_ok(r7)) {
        goto done;
    }
    step = 4; /* ACMD41 */
    uint32_t init_end = board_now_ms() + INIT_MS;
    do {
        if (simple(SD_CMD55_APP_CMD, 0, &r1, NULL, 0, deadline) &&
            (r1 & ~SD_R1_IDLE) == 0U &&
            simple(SD_ACMD41_SD_SEND_OP_COND, SD_ACMD41_HCS, &r1, NULL, 0,
                   deadline) &&
            r1 == 0x00U) {
            break;
        }
        osDelay(10U);
    } while (!board_deadline_passed(init_end));
    if (r1 != 0x00U) {
        st = EMMC_ERR_TIMEOUT;
        goto done;
    }
    step = 5; /* CMD58 */
    if (!simple(SD_CMD58_READ_OCR, 0, &r1, ocr, 4, deadline) || r1 != 0x00U) {
        st = EMMC_ERR_TIMEOUT;
        goto done;
    }
    block_addressed = (ocr[0] & 0x40U) != 0U; /* OCR bit 30, CCS */
    step = 6;                                 /* CMD16 */
    if (!block_addressed && (!simple(SD_CMD16_SET_BLOCKLEN, EMMC_BLOCK_SIZE,
                                     &r1, NULL, 0, deadline) ||
                             r1 != 0x00U)) {
        goto done;
    }
    step = 7; /* CMD9, CSD */
    /* The CSD read came back corrupted about 1 time in 6 on the first
     * start-up while the sensors start (R1 0x00, then no data token or a bad
     * CRC16; bench 2026-12-05). Drain what the card was still sending and
     * read it again. */
    ok = false;
    for (int i = 0; i < 3 && !ok; ++i) {
        if (i) {
            diag_csd_retries++;
            drain(deadline);
        }
        const uint32_t try_end = board_now_ms() + 1000U;
        ok = command(SD_CMD9_SEND_CSD, 0, &r1, try_end) && r1 == 0x00U &&
             data_in(csd, sizeof csd, try_end);
        end(try_end);
    }
    if (!ok || (*block_count = sd_csd_blocks(csd)) == 0U) {
        goto done;
    }
    st = EMMC_OK;
    step = 0;
done:
    note(&diag_start, step, r1);
    set_clock(st == EMMC_OK ? DATA_MAX_HZ : INIT_MAX_HZ);
    board_spi_unlock(DEV);
    return st;
}

static emmc_status_t port_read(void* context, uint32_t lba, void* buffer,
                               uint32_t count, uint32_t budget_ms) {
    (void)context;
    if (count == 0U || !buffer) {
        return EMMC_ERR_PARAM;
    }
    uint32_t deadline = board_now_ms() + budget_ms;
    if (board_spi_lock(DEV, deadline) != BOARD_SPI_OK) {
        return EMMC_ERR_TIMEOUT;
    }
    uint8_t r1, *out = buffer;
    bool multi = count > 1U;
    bool ok = command(multi ? SD_CMD18_READ_MULTIPLE_BLOCK
                            : SD_CMD17_READ_SINGLE_BLOCK,
                      address(lba), &r1, deadline) &&
              r1 == 0x00U;
    for (uint32_t i = 0; ok && i < count; ++i) {
        ok = data_in(out + i * EMMC_BLOCK_SIZE, EMMC_BLOCK_SIZE, deadline);
    }
    if (multi) {
        uint8_t r1_stop;
        end(deadline);
        ok = simple(SD_CMD12_STOP_TRANSMISSION, 0, &r1_stop, NULL, 0,
                    deadline) &&
             ok;
    } else {
        end(deadline);
    }
    board_spi_unlock(DEV);
    if (ok) {
        return EMMC_OK;
    }
    note(&diag_io, board_deadline_passed(deadline) ? 0x11 : 0x10, r1);
    return board_deadline_passed(deadline) ? EMMC_ERR_TIMEOUT : EMMC_ERR_IO;
}

static emmc_status_t port_write(void* context, uint32_t lba, const void* buffer,
                                uint32_t count, uint32_t budget_ms) {
    (void)context;
    if (count == 0U || !buffer) {
        return EMMC_ERR_PARAM;
    }
    uint32_t deadline = board_now_ms() + budget_ms;
    if (board_spi_lock(DEV, deadline) != BOARD_SPI_OK) {
        return EMMC_ERR_TIMEOUT;
    }
    const uint8_t* in = buffer;
    bool multi = count > 1U;
    uint8_t r1, resp = 0xFF, gap = 0xFF;
    uint8_t token = multi ? SD_MULTI_WRITE_TOKEN : SD_DATA_TOKEN;
    bool ok =
        command(multi ? SD_CMD25_WRITE_MULTIPLE_BLOCK : SD_CMD24_WRITE_BLOCK,
                address(lba), &r1, deadline) &&
        r1 == 0x00U &&
        board_spi_shift(DEV, &gap, NULL, 1, deadline) == BOARD_SPI_OK;
    for (uint32_t i = 0; ok && i < count; ++i) {
        const uint8_t* block = in + i * EMMC_BLOCK_SIZE;
        uint16_t crc = sd_crc16(block, EMMC_BLOCK_SIZE);
        uint8_t crc_bytes[2] = {(uint8_t)(crc >> 8), (uint8_t)crc};
        ok = board_spi_shift(DEV, &token, NULL, 1, deadline) == BOARD_SPI_OK &&
             board_spi_shift(DEV, block, NULL, EMMC_BLOCK_SIZE, deadline) ==
                 BOARD_SPI_OK &&
             board_spi_shift(DEV, crc_bytes, NULL, 2, deadline) ==
                 BOARD_SPI_OK &&
             byte_in(&resp, deadline) && sd_data_accepted(resp) &&
             wait_ready(deadline);
    }
    if (multi && r1 == 0x00U) {
        uint8_t stop = SD_STOP_TRAN_TOKEN;
        bool stopped =
            board_spi_shift(DEV, &stop, NULL, 1, deadline) == BOARD_SPI_OK &&
            board_spi_shift(DEV, NULL, NULL, 1, deadline) == BOARD_SPI_OK &&
            wait_ready(deadline);
        ok = ok && stopped;
    }
    end(deadline);
    /* CMD13: R2's second byte is 0 when programming went through. */
    uint8_t status = 0xFF;
    ok = simple(SD_CMD13_SEND_STATUS, 0, &r1, &status, 1, deadline) && ok &&
         r1 == 0x00U && status == 0x00U;
    board_spi_unlock(DEV);
    if (ok) {
        return EMMC_OK;
    }
    /* A write: step, data response, CMD13 status byte, R1 (no clock). */
    diag_io = (board_deadline_passed(deadline) ? 0x21UL : 0x20UL) << 24 |
              (uint32_t)resp << 16 | (uint32_t)status << 8 | r1;
    return board_deadline_passed(deadline) ? EMMC_ERR_TIMEOUT : EMMC_ERR_IO;
}

static void port_lock(void* context) {
    (void)context;
    (void)osMutexAcquire(queue_mutex, osWaitForever);
}

static void port_unlock(void* context) {
    (void)context;
    (void)osMutexRelease(queue_mutex);
}

static const emmc_port_t port = {port_start, port_read, port_write, port_lock,
                                 port_unlock};

/* ---- public -------------------------------------------------------------- */

emmc_status_t nand_stm32_init(void) {
    keep_io();
    queue_mutex = osMutexNew(NULL);
    if (!queue_mutex || !emmc_writer_init(&writer)) {
        return EMMC_ERR_NOT_READY;
    }
    emmc_log_config_t config = emmc_log_default_config();
    /* If the power-up mount (nand_stm32_writer_task) has not succeeded by
     * Arm, the log mounts at the first chunk. A failed start-up there once
     * lost the whole backup (bench 2026-12-05, a corrupted CSD read), so
     * start it again on the next chunks (each failed try loses its chunk);
     * the eMMC does not. */
    config.mount_attempts = 3U;
    /* Low priority: at boot the other tasks' start-up can pause this one for
     * over half a second (bench 2026-12-22). Reads only run at mount and for
     * USB read-back, so a slow read costs nothing; a timed-out one costs the
     * mount. */
    config.read_budget_ms = 1000U;
    config.data_start_lba = DATA_START;
    return emmc_log_init(&flight_log, &port, NULL, &config, chunks, LOG_CHUNKS,
                         scratch);
}

emmc_log_t* nand_stm32_log(void) {
    return &flight_log;
}

emmc_writer_t* nand_stm32_writer(void) {
    return &writer;
}

/* Mount at power-up, in Idle, instead of at the first chunk after Arm. A
 * slow or failed first start-up then costs nothing: at Arm it cost the
 * flight. Bench 2026-12-22: the first start-up after a wipe failed, the
 * retry came after the 5-chunk queue had filled, and only the first 1.97 s
 * of a 10 s recording were kept (11 548 records dropped).
 * emmc_log_open() never formats: a card with no log volume stays as it is
 * and is formatted at the first chunk after Arm, as before. Arm during these
 * tries ends them; the log's own mount at the first chunk takes over. */
#define BOOT_MOUNT_TRIES 3U
#define BOOT_MOUNT_RETRY_MS 1000U

void nand_stm32_writer_task(void* argument) {
    (void)argument;
    for (uint32_t i = 0; i < BOOT_MOUNT_TRIES && !flight_log.recording; ++i) {
        if (emmc_log_open(&flight_log) == EMMC_OK) {
            break;
        }
        osDelay(BOOT_MOUNT_RETRY_MS);
    }
    emmc_writer_run(&writer, false); /* HEALTH_LOG watches the eMMC */
}

uint32_t nand_stm32_diag(int which) {
    return which == 0   ? diag_start
           : which == 1 ? diag_io
           : which == 2 ? diag_starts
           : which == 3 ? diag_csd_retries
           : which == 4 ? diag_data
           : which == 5 ? diag_crc
           : which == 6 ? diag_head
                        : diag_data_fails;
}
