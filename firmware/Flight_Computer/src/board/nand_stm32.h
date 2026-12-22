#ifndef STAR_NAND_STM32_H
#define STAR_NAND_STM32_H

/*
 * The backup flight log on the SD NAND (U10, Zetta ZDSD01GLGEAG, 1 Gbit SLC,
 * 128 MB) over SPI4 in SD SPI mode. Same log as the eMMC (emmc_log.c: same
 * block format, sessions, power-cut recovery, wipe and card check), its own
 * RAM chunks and its own writer task, so a stalled eMMC never holds it up
 * and the other way round. Every record the sensors and GPS append goes to
 * both. API mirrors emmc_stm32.h.
 */

#include "emmc_stm32.h" /* emmc_writer_t */

#ifdef __cplusplus
extern "C" {
#endif

/* Mutexes, semaphores and the log. No card I/O. Once, before any append. */
emmc_status_t nand_stm32_init(void);

emmc_log_t* nand_stm32_log(void);

/* Its writer, for card read-back, wipe and check (USB): emmc_writer_*().
 * Calls wait up to 4 s. */
emmc_writer_t* nand_stm32_writer(void);

/* The writer: mounts the card at power-up (read-only, never formats), then
 * loops emmc_log_service() on the NAND log. Low priority. */
void nand_stm32_writer_task(void* argument);

/* DIAGNOSTIC: 0 the last start-up, 1 the last failed read/write
 * (step << 24 | r1 << 16 | SPI4 kernel clock / 100 kHz; start steps 1 lock,
 * 2 CMD0, 3 CMD8, 4 ACMD41, 5 CMD58, 6 CMD16, 7 CSD, 0 OK; 0x10 read,
 * 0x11 read timeout, 0x20 write, 0x21 write timeout), 2 start-ups,
 * 3 CSD reads retried. */
uint32_t nand_stm32_diag(int which);

#ifdef __cplusplus
}
#endif
#endif
