#include "backup_thin.h"

#include <string.h>

void backup_thin_init(backup_thin_t* b) {
    b->started = false;
    b->next_us = 0;
}

bool backup_thin_keep(backup_thin_t* b, uint8_t type, const void* data,
                      uint8_t len) {
    if (!b || type != REC_IMU || !data || len < sizeof(uint32_t)) {
        return true;
    }
    uint32_t t;
    memcpy(&t, data, sizeof(t)); /* rec_imu_t.t_us is first */
    int32_t ahead = (int32_t)(b->next_us - t);
    if (b->started && ahead > 0) {
        return false;
    }
    /* On schedule: the next slot. Started, or more than a slot behind (a
     * gap in the samples): restart from this one. */
    b->next_us = (b->started && ahead > -(int32_t)BACKUP_THIN_IMU_US)
                     ? b->next_us + BACKUP_THIN_IMU_US
                     : t + BACKUP_THIN_IMU_US;
    b->started = true;
    return true;
}
