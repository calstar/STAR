#ifndef STAR_FAKE_REGS_H
#define STAR_FAKE_REGS_H

/*
 * A pretend ST register-file sensor behind a dev_bus_t, for host tests.
 * First byte of a frame: bit 7 = read, the rest the address. Multi-byte
 * frames auto-increment the address: always (ISM330DHCX, IF_INC), or only
 * when bit 6 of the command is set (H3LIS100DL "MS" bit).
 */

#include <stdbool.h>
#include <stdint.h>

#include "dev_bus.h"

typedef struct {
    uint8_t regs[128];
    bool ms_bit;    /* address in bits 5:0, bit 6 enables increment */
    int fail_after; /* transfers allowed before every one fails (-1 never) */
    uint8_t self_clear_reg; /* these bits clear after clear_after_reads */
    uint8_t self_clear_bits;
    unsigned clear_after_reads;
    unsigned self_clear_rearm; /* non-zero: each set-write re-arms the count */
    uint8_t stuck[128]; /* bits that ignore writes (read-back mismatch) */
    unsigned transfers;
    unsigned reads_at[128]; /* read frames, by start address */
    unsigned writes;
    uint8_t write_reg[64];
    uint8_t write_val[64];
    unsigned delays_ms;
    /* ISM330DHCX FIFO (fifo = true): words go in with fake_regs_fifo_push
     * while FIFO_CTRL4 (0Ah) says Continuous; a read frame from 78h pops one
     * word, FIFO_STATUS1/2 (3Ah) give the count and the latched overrun,
     * Bypass empties it. Full: the oldest word is overwritten (p.45). */
    bool fifo;
    uint8_t fifo_word[438][7];
    unsigned fifo_head, fifo_n;
    bool fifo_ovr_latched;
    unsigned fifo_pushed, fifo_popped;
    /* Called after every register write (a test's hook into "the chip took
     * another sample while the bus was busy"). */
    void (*on_write)(void* ctx, uint8_t reg, uint8_t value);
    void* on_write_ctx;
} fake_regs_t;

void fake_regs_init(fake_regs_t* f, bool ms_bit);
dev_bus_t fake_regs_bus(fake_regs_t* f);
/* One FIFO word: tag (TAG_SENSOR), time slot cnt (0..3), x, y, z. */
void fake_regs_fifo_push(fake_regs_t* f, uint8_t tag, uint8_t cnt,
                         const int16_t xyz[3]);

#endif
