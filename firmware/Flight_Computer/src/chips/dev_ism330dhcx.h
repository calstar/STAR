#ifndef STAR_DEV_ISM330DHCX_H
#define STAR_DEV_ISM330DHCX_H

/*
 * ISM330DHCX 6-axis IMU (U4), SPI mode 3. Datasheet DS13012 Rev 7.
 *
 * Configuration (page numbers in DS13012):
 *   CTRL3_C   0x44  BDU + IF_INC (p.51): halves of a sample never mix,
 *                   burst reads auto-increment
 *   CTRL4_C   0x04  I2C_disable (p.52): SPI3 is shared, never mistake
 *                   traffic for I2C
 *   CTRL1_XL  0x74  833 Hz, +-16 g (p.49, Tables 42-43); the settings
 *                   choose the rate, up to 0xA4 = 6667 Hz
 *   CTRL2_G   0x71  833 Hz, +-4000 dps (p.50, Tables 45-46); likewise
 *   COUNTER_BDR_REG1 0x80  pulsed data-ready (p.46): a clean edge per sample
 *   INT1_CTRL 0x01  accelerometer data-ready on INT1 (p.47)
 *
 * Scale (p.10, Table 2): 0.488 mg/LSB, 140 mdps/LSB.
 * Temperature (p.13, Table 4): 256 LSB/degC, 0 LSB at 25 degC.
 */

#include <stdint.h>

#include "dev_bus.h"

#ifdef __cplusplus
extern "C" {
#endif

#define ISM330_WHO_AM_I_VALUE 0x6BU
#define ISM330_ACCEL_UG_PER_LSB 488  /* micro-g */
#define ISM330_GYRO_MDPS_PER_LSB 140 /* milli-degrees per second */
#define ISM330_TEMP_LSB_PER_DEGC 256

typedef struct {
    int16_t temp;     /* raw; degC = 25 + temp / 256 */
    int16_t gyro[3];  /* raw x, y, z */
    int16_t accel[3]; /* raw x, y, z */
} ism330_sample_t;

/* Identify, software-reset, configure and verify every register. */
int ism330_init(const dev_bus_t* bus);
/* The same, with CTRL1_XL / CTRL2_G from the settings (ism330_init: 0x74,
 * 0x71). */
int ism330_init_with(const dev_bus_t* bus, uint8_t ctrl1_xl, uint8_t ctrl2_g);

/* Accelerometer and gyro to power-down (Idle): ODR_XL = ODR_G = 0000 in
 * CTRL1_XL / CTRL2_G (Table 43 p.49, Table 46 p.50); 3 uA (p.13). DRDY
 * stops. ism330_init() wakes it again. */
int ism330_power_down(const dev_bus_t* bus);

/* One 14-byte burst from OUT_TEMP_L (20h): temperature, gyro, accel. */
int ism330_read(const dev_bus_t* bus, ism330_sample_t* out);

/*
 * FIFO (DS13012 section 6.5, registers p.43-45, 70, 85). Used at the high
 * rates, where reading each sample on its own data-ready edge would wake
 * the sensors task every 150 us:
 *   FIFO_CTRL3 0x09  BDR_GY[7:4], BDR_XL[3:0]: batch both at their ODR
 *                    (the codes are the ODR codes, 1010 = 6667 Hz, p.44)
 *   FIFO_CTRL4 0x0A  FIFO_MODE = 110 continuous: a full FIFO overwrites its
 *                    oldest word and raises FIFO_OVR (p.45)
 * Data-ready stays pulsed on INT1, one edge per accelerometer sample, so
 * the board still stamps every sample's time; the data comes from the FIFO.
 * The FIFO holds 3 kbytes uncompressed (p.33): 438 words, 219 gyro+accel
 * pairs, 33 ms at 6667 Hz.
 */
#define ISM330_FIFO_WORDS 438U
#define ISM330_TAG_GYRO 0x01U  /* FIFO tag: gyroscope NC (Table 159) */
#define ISM330_TAG_ACCEL 0x02U /* accelerometer NC */

typedef struct {
    uint8_t tag; /* TAG_SENSOR[4:0] */
    uint8_t cnt; /* TAG_CNT[1:0]: the time slot, modulo 4 */
    int16_t xyz[3];
} ism330_fifo_word_t;

/* ism330_init_with, plus FIFO_CTRL3 (both batched at their ODR) and
 * FIFO_CTRL4 (continuous), each verified like the rest. */
int ism330_init_fifo(const dev_bus_t* bus, uint8_t ctrl1_xl, uint8_t ctrl2_g);

/* Empty the FIFO: Bypass, then Continuous again (p.45: "to reset FIFO
 * content, Bypass mode should be selected"). */
int ism330_fifo_reset(const dev_bus_t* bus);

/* FIFO_STATUS1/2 (3Ah, 3Bh, p.70): unread words, and whether the FIFO
 * overran since the last read (FIFO_OVR_LATCHED, cleared by this read). */
int ism330_fifo_status(const dev_bus_t* bus, uint16_t* words, int* overrun);

/* One word: FIFO_DATA_OUT_TAG (78h) and the six data bytes after it (p.85),
 * in a frame of its own. sensors_core reads in bursts (ism330_fifo_burst). */
int ism330_fifo_word(const dev_bus_t* bus, ism330_fifo_word_t* out);

/* n words (at most ISM330_BURST_MAX) in one frame from FIFO_DATA_OUT_TAG:
 * after FIFO_DATA_OUT_Z_H (7Eh) the chip rolls the address back to 78h and
 * pops the next word. DS13012 does not promise this; it was checked on the
 * rev 1 board (2026-12-05): bursts of up to 26 words at 833-6667 Hz gave
 * every sample (rate = ODR), 0 overruns, 0 unstamped, |accel| 1.00 g at
 * rest, and no gyro/accel word ever out of place. n = 0 sends nothing. */
#define ISM330_BURST_MAX 32U
int ism330_fifo_burst(const dev_bus_t* bus, ism330_fifo_word_t* out,
                      uint16_t n);

/* OUT_TEMP_L/H (20h, 21h): the temperature, raw. */
int ism330_read_temp(const dev_bus_t* bus, int16_t* out);

#ifdef __cplusplus
}
#endif
#endif
