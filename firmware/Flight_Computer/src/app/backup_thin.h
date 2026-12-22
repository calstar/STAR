#ifndef STAR_BACKUP_THIN_H
#define STAR_BACKUP_THIN_H

/*
 * What the NAND backup log keeps: IMU samples at about BACKUP_THIN_IMU_US
 * apart (by their own t_us), every other record. The SD NAND on SPI4 cannot
 * take every IMU sample above ~3 kHz (bench 2026-12-05: 47k records dropped
 * in 13 s at 6667 Hz); the eMMC log keeps them all. Portable, no RTOS.
 */

#include <stdbool.h>
#include <stdint.h>

#include "records.h"

#ifdef __cplusplus
extern "C" {
#endif

#define BACKUP_THIN_IMU_US 1000U /* about 1 kHz */

typedef struct {
    bool started;
    uint32_t next_us; /* the next IMU sample at or after this is kept */
} backup_thin_t;

void backup_thin_init(backup_thin_t* b);

/* true: append this record to the backup. Fixed rate on the samples' own
 * clock: kept samples are BACKUP_THIN_IMU_US apart on average, never more
 * than that plus one sample period; after a gap it starts again, without a
 * burst. */
bool backup_thin_keep(backup_thin_t* b, uint8_t type, const void* data,
                      uint8_t len);

#ifdef __cplusplus
}
#endif
#endif
