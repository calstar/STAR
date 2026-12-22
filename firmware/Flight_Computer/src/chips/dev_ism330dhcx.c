#include "dev_ism330dhcx.h"

#include <stddef.h>

enum {
    REG_FIFO_CTRL3 = 0x09,
    REG_FIFO_CTRL4 = 0x0A,
    REG_COUNTER_BDR_REG1 = 0x0B,
    REG_INT1_CTRL = 0x0D,
    REG_WHO_AM_I = 0x0F,
    REG_CTRL1_XL = 0x10,
    REG_CTRL2_G = 0x11,
    REG_CTRL3_C = 0x12,
    REG_CTRL4_C = 0x13,
    REG_OUT_TEMP_L = 0x20,
    REG_FIFO_STATUS1 = 0x3A,
    REG_FIFO_DATA_OUT_TAG = 0x78,
};

#define FIFO_MODE_BYPASS 0x00U
#define FIFO_MODE_CONTINUOUS 0x06U
#define FIFO_STATUS2_OVR_IA 0x40U      /* p.70 */
#define FIFO_STATUS2_OVR_LATCHED 0x08U /* p.70, cleared by the read */

#define SPI_READ 0x80U       /* bit 7 = 1: read (p.21) */
#define CTRL3_SW_RESET 0x01U /* self-clearing (p.51) */
#define RESET_POLLS 10U      /* 1 ms apart; reset takes far less */

static const struct {
    uint8_t reg;
    uint8_t value;
} config[] = {
    {REG_CTRL3_C, 0x44},          /* BDU + IF_INC */
    {REG_CTRL4_C, 0x04},          /* I2C_disable */
    {REG_CTRL1_XL, 0x74},         /* 833 Hz, +-16 g */
    {REG_CTRL2_G, 0x71},          /* 833 Hz, +-4000 dps */
    {REG_COUNTER_BDR_REG1, 0x80}, /* pulsed data-ready */
    {REG_INT1_CTRL, 0x01},        /* INT1 = accelerometer data-ready */
};

static int write_reg(const dev_bus_t* bus, uint8_t reg, uint8_t value) {
    const uint8_t tx[2] = {reg, value};
    return bus->xfer(bus->ctx, tx, NULL, 2);
}

static int read_reg(const dev_bus_t* bus, uint8_t reg, uint8_t* value) {
    const uint8_t tx[2] = {(uint8_t)(SPI_READ | reg), 0};
    uint8_t rx[2];
    int err = bus->xfer(bus->ctx, tx, rx, 2);
    *value = rx[1];
    return err;
}

int ism330_init(const dev_bus_t* bus) {
    return ism330_init_with(bus, 0x74, 0x71);
}

static int configure(const dev_bus_t* bus, uint8_t ctrl1_xl, uint8_t ctrl2_g,
                     int fifo);

int ism330_init_with(const dev_bus_t* bus, uint8_t ctrl1_xl, uint8_t ctrl2_g) {
    return configure(bus, ctrl1_xl, ctrl2_g, 0);
}

int ism330_init_fifo(const dev_bus_t* bus, uint8_t ctrl1_xl, uint8_t ctrl2_g) {
    return configure(bus, ctrl1_xl, ctrl2_g, 1);
}

static int write_verified(const dev_bus_t* bus, uint8_t reg, uint8_t want) {
    uint8_t value = 0;
    if (write_reg(bus, reg, want) != DEV_OK ||
        read_reg(bus, reg, &value) != DEV_OK) {
        return DEV_ERR_BUS;
    }
    return value == want ? DEV_OK : DEV_ERR_VERIFY;
}

static int configure(const dev_bus_t* bus, uint8_t ctrl1_xl, uint8_t ctrl2_g,
                     int fifo) {
    if (!bus || !bus->xfer || !bus->delay_ms) {
        return DEV_ERR_PARAM;
    }
    uint8_t value = 0;
    if (read_reg(bus, REG_WHO_AM_I, &value) != DEV_OK) {
        return DEV_ERR_BUS;
    }
    if (value != ISM330_WHO_AM_I_VALUE) {
        return DEV_ERR_ID;
    }
    if (write_reg(bus, REG_CTRL3_C, CTRL3_SW_RESET) != DEV_OK) {
        return DEV_ERR_BUS;
    }
    unsigned polls = 0;
    do {
        bus->delay_ms(bus->ctx, 1);
        if (read_reg(bus, REG_CTRL3_C, &value) != DEV_OK) {
            return DEV_ERR_BUS;
        }
    } while ((value & CTRL3_SW_RESET) && ++polls < RESET_POLLS);
    if (value & CTRL3_SW_RESET) {
        return DEV_ERR_TIMEOUT;
    }
    for (size_t i = 0; i < sizeof(config) / sizeof(config[0]); ++i) {
        uint8_t want = config[i].reg == REG_CTRL1_XL  ? ctrl1_xl
                       : config[i].reg == REG_CTRL2_G ? ctrl2_g
                                                      : config[i].value;
        int err = write_verified(bus, config[i].reg, want);
        if (err != DEV_OK) {
            return err;
        }
    }
    if (!fifo) {
        return DEV_OK;
    }
    /* BDR = ODR for both: the FIFO's rate codes are the ODR codes (p.44). */
    uint8_t bdr = (uint8_t)((ctrl2_g & 0xF0U) | (ctrl1_xl >> 4));
    int err = write_verified(bus, REG_FIFO_CTRL3, bdr);
    return err != DEV_OK
               ? err
               : write_verified(bus, REG_FIFO_CTRL4, FIFO_MODE_CONTINUOUS);
}

int ism330_fifo_reset(const dev_bus_t* bus) {
    if (!bus) {
        return DEV_ERR_PARAM;
    }
    if (write_reg(bus, REG_FIFO_CTRL4, FIFO_MODE_BYPASS) != DEV_OK ||
        write_reg(bus, REG_FIFO_CTRL4, FIFO_MODE_CONTINUOUS) != DEV_OK) {
        return DEV_ERR_BUS;
    }
    return DEV_OK;
}

int ism330_fifo_status(const dev_bus_t* bus, uint16_t* words, int* overrun) {
    if (!bus || !words || !overrun) {
        return DEV_ERR_PARAM;
    }
    const uint8_t tx[3] = {(uint8_t)(SPI_READ | REG_FIFO_STATUS1), 0, 0};
    uint8_t rx[3];
    if (bus->xfer(bus->ctx, tx, rx, sizeof(tx)) != DEV_OK) {
        return DEV_ERR_BUS;
    }
    *words = (uint16_t)(rx[1] | (uint16_t)(rx[2] & 0x03U) << 8);
    *overrun = (rx[2] & (FIFO_STATUS2_OVR_IA | FIFO_STATUS2_OVR_LATCHED)) != 0U;
    return DEV_OK;
}

int ism330_power_down(const dev_bus_t* bus) {
    if (!bus) {
        return DEV_ERR_PARAM;
    }
    if (write_reg(bus, REG_CTRL1_XL, 0x00) != DEV_OK ||
        write_reg(bus, REG_CTRL2_G, 0x00) != DEV_OK) {
        return DEV_ERR_BUS;
    }
    return DEV_OK;
}

static int16_t le16(const uint8_t* p) {
    return (int16_t)(uint16_t)(p[0] | (uint16_t)p[1] << 8);
}

int ism330_read(const dev_bus_t* bus, ism330_sample_t* out) {
    if (!bus || !out) {
        return DEV_ERR_PARAM;
    }
    uint8_t tx[15] = {(uint8_t)(SPI_READ | REG_OUT_TEMP_L)};
    uint8_t rx[15];
    if (bus->xfer(bus->ctx, tx, rx, sizeof(tx)) != DEV_OK) {
        return DEV_ERR_BUS;
    }
    /* 20h-21h temperature, 22h-27h gyro x/y/z, 28h-2Dh accel x/y/z (p.64-66) */
    out->temp = le16(&rx[1]);
    for (int i = 0; i < 3; ++i) {
        out->gyro[i] = le16(&rx[3 + 2 * i]);
        out->accel[i] = le16(&rx[9 + 2 * i]);
    }
    return DEV_OK;
}

int ism330_fifo_word(const dev_bus_t* bus, ism330_fifo_word_t* out) {
    if (!bus || !out) {
        return DEV_ERR_PARAM;
    }
    const uint8_t tx[8] = {(uint8_t)(SPI_READ | REG_FIFO_DATA_OUT_TAG)};
    uint8_t rx[8];
    if (bus->xfer(bus->ctx, tx, rx, sizeof(tx)) != DEV_OK) {
        return DEV_ERR_BUS;
    }
    /* TAG_SENSOR[7:3], TAG_CNT[2:1], TAG_PARITY[0] (Table 158, p.85) */
    out->tag = (uint8_t)(rx[1] >> 3);
    out->cnt = (uint8_t)((rx[1] >> 1) & 0x03U);
    for (int i = 0; i < 3; ++i) {
        out->xyz[i] = le16(&rx[2 + 2 * i]);
    }
    return DEV_OK;
}

int ism330_fifo_burst(const dev_bus_t* bus, ism330_fifo_word_t* out,
                      uint16_t n) {
    if (!bus || !out || n > ISM330_BURST_MAX) {
        return DEV_ERR_PARAM;
    }
    if (n == 0U) {
        return DEV_OK;
    }
    /* Static: 225 bytes each is a lot of a task stack; one caller (the
     * sensors task) at a time. */
    static uint8_t tx[1U + 7U * ISM330_BURST_MAX];
    static uint8_t rx[1U + 7U * ISM330_BURST_MAX];
    tx[0] = (uint8_t)(SPI_READ | REG_FIFO_DATA_OUT_TAG);
    uint16_t len = (uint16_t)(1U + 7U * n);
    if (bus->xfer(bus->ctx, tx, rx, len) != DEV_OK) {
        return DEV_ERR_BUS;
    }
    for (uint16_t k = 0; k < n; ++k) {
        const uint8_t* w = &rx[1U + 7U * k];
        out[k].tag = (uint8_t)(w[0] >> 3);
        out[k].cnt = (uint8_t)((w[0] >> 1) & 0x03U);
        for (int i = 0; i < 3; ++i) {
            out[k].xyz[i] = le16(&w[1 + 2 * i]);
        }
    }
    return DEV_OK;
}

int ism330_read_temp(const dev_bus_t* bus, int16_t* out) {
    if (!bus || !out) {
        return DEV_ERR_PARAM;
    }
    const uint8_t tx[3] = {(uint8_t)(SPI_READ | REG_OUT_TEMP_L), 0, 0};
    uint8_t rx[3];
    if (bus->xfer(bus->ctx, tx, rx, sizeof(tx)) != DEV_OK) {
        return DEV_ERR_BUS;
    }
    *out = le16(&rx[1]);
    return DEV_OK;
}
