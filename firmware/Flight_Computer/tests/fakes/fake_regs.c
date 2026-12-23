#include "fake_regs.h"

#include <string.h>

void fake_regs_init(fake_regs_t* f, bool ms_bit) {
    memset(f, 0, sizeof(*f));
    f->ms_bit = ms_bit;
    f->fail_after = -1;
}

static int xfer(void* ctx, const uint8_t* tx, uint8_t* rx, uint16_t len) {
    fake_regs_t* f = ctx;
    if (f->fail_after >= 0 && (int)f->transfers >= f->fail_after) {
        return DEV_ERR_BUS;
    }
    f->transfers++;
    if (!tx || len < 1) {
        return DEV_OK;
    }
    bool read = (tx[0] & 0x80U) != 0;
    uint8_t addr = (uint8_t)(tx[0] & (f->ms_bit ? 0x3FU : 0x7FU));
    bool inc = f->ms_bit ? (tx[0] & 0x40U) != 0 : true;
    if (rx) {
        rx[0] = 0xEE;
    }
    if (f->fifo && read && addr == 0x3A) { /* FIFO_STATUS1/2 */
        f->regs[0x3A] = (uint8_t)(f->fifo_n & 0xFFU);
        f->regs[0x3B] = (uint8_t)(((f->fifo_n >> 8) & 0x03U) |
                                  (f->fifo_ovr_latched ? 0x08U : 0U));
        f->fifo_ovr_latched = false; /* "reset when this register is read" */
    }
    if (read) {
        f->reads_at[addr & 0x7FU]++;
    }
    if (f->fifo && read && addr == 0x78) {
        /* FIFO_DATA_OUT_TAG..Z_H: the address rolls back to 78h after 7Eh,
         * so a long frame reads word after word, popping each one as its
         * tag byte goes out. An empty FIFO reads zeros. */
        uint8_t word[7] = {0};
        for (uint16_t i = 1; i < len; ++i) {
            if ((i - 1U) % 7U == 0U) {
                memset(word, 0, sizeof(word));
                if (f->fifo_n) {
                    memcpy(word, f->fifo_word[f->fifo_head], 7);
                    f->fifo_head = (f->fifo_head + 1U) % 438U;
                    f->fifo_n--;
                    f->fifo_popped++;
                }
            }
            if (rx) {
                rx[i] = word[(i - 1U) % 7U];
            }
        }
        return DEV_OK;
    }
    for (uint16_t i = 1; i < len; ++i) {
        uint8_t a = (uint8_t)((addr + (inc ? i - 1U : 0U)) & 0x7FU);
        if (read) {
            if (rx) {
                rx[i] = f->regs[a];
            }
            if (a == f->self_clear_reg && f->self_clear_bits &&
                f->clear_after_reads && --f->clear_after_reads == 0) {
                f->regs[a] &= (uint8_t)~f->self_clear_bits;
            }
        } else {
            uint8_t keep = f->stuck[a];
            f->regs[a] = (uint8_t)((f->regs[a] & keep) | (tx[i] & ~keep));
            /* A real self-clearing bit clears after every write that sets
             * it (ISM330DHCX SW_RESET, p.51), not only the first. */
            if (a == f->self_clear_reg && (tx[i] & f->self_clear_bits) &&
                f->self_clear_rearm) {
                f->clear_after_reads = f->self_clear_rearm;
            }
            if (f->writes < sizeof(f->write_reg)) {
                f->write_reg[f->writes] = a;
                f->write_val[f->writes] = tx[i];
            }
            f->writes++;
            if (f->fifo && a == 0x0A && (tx[i] & 0x07U) == 0) {
                f->fifo_n = 0; /* Bypass: FIFO emptied */
            }
            if (f->on_write) {
                f->on_write(f->on_write_ctx, a, tx[i]);
            }
        }
    }
    return DEV_OK;
}

static void delay_ms(void* ctx, uint32_t ms) {
    ((fake_regs_t*)ctx)->delays_ms += ms;
}

void fake_regs_fifo_push(fake_regs_t* f, uint8_t tag, uint8_t cnt,
                         const int16_t xyz[3]) {
    if (!f->fifo || (f->regs[0x0A] & 0x07U) != 0x06U) {
        return; /* not in Continuous mode: nothing is batched */
    }
    if (f->fifo_n == 438U) { /* full: the oldest word is overwritten */
        f->fifo_head = (f->fifo_head + 1U) % 438U;
        f->fifo_n--;
        f->fifo_ovr_latched = true;
    }
    uint8_t* w = f->fifo_word[(f->fifo_head + f->fifo_n) % 438U];
    w[0] = (uint8_t)(tag << 3 | (cnt & 0x03U) << 1);
    for (int i = 0; i < 3; ++i) {
        w[1 + 2 * i] = (uint8_t)xyz[i];
        w[2 + 2 * i] = (uint8_t)((uint16_t)xyz[i] >> 8);
    }
    f->fifo_n++;
    f->fifo_pushed++;
}

dev_bus_t fake_regs_bus(fake_regs_t* f) {
    dev_bus_t bus = {xfer, delay_ms, f};
    return bus;
}
