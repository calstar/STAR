#ifndef STAR_FC_CONFIG_H
#define STAR_FC_CONFIG_H

/*
 * The board's settings (Test-GUI/FlightComputer-GUI/PROTOCOL.md §5): the 18
 * fields, their blob, the checks and the flash records. No I/O.
 * Defaults are what the firmware did with constants before this file, so a
 * board with nothing saved behaves exactly as before.
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Blob: header 4 + fields 48 + CRC-32 4. Record: "FCCF", sequence, blob,
 * padded to two 32-byte flash words (8 + 56 = 64: full). Version 2 (43 B,
 * no detection fields) is still read: its detection fields get defaults. */
#define FC_CONFIG_VERSION 3U
#define FC_CONFIG_SIZE 56U
#define FC_CONFIG_V2_SIZE 43U
#define FC_CONFIG_RECORD 64U
#define FC_CONFIG_MAGIC 0x46434346UL

typedef struct {
    uint32_t radio_freq_hz;
    uint8_t radio_sf;
    uint32_t radio_bw_hz;
    uint8_t radio_cr; /* 5..8 = 4/5..4/8 */
    int8_t radio_tx_dbm;
    uint16_t radio_preamble;
    uint16_t radio_sync_word;
    uint16_t hb_self_test_ms; /* stored only: self-test sends nothing yet */
    uint16_t hb_idle_ms;
    uint16_t hb_flight_ms; /* telemetry period once armed, >= 50 ms, and
                            * the frame <= 80 % of it on air */
    uint16_t gnss_rate_ms;
    uint8_t gnss_dyn_model;
    uint8_t gnss_constellations;
    uint16_t imu_odr_hz;
    uint8_t imu_accel_fs_g;
    uint16_t imu_gyro_fs_dps;
    uint16_t highg_odr_hz;
    uint16_t baro_osr;
    uint8_t role; /* FC_ROLE_*: read at boot; a change applies after a reboot */
    /* Launch/apogee/landing detection (flight_detect.h), recorded only. */
    uint16_t det_launch_mg;     /* launch: |accel| at least this ... */
    uint16_t det_launch_ms;     /* ... for this long */
    uint16_t det_launch_alt_m;  /* launch (barometer): this far above the pad */
    uint16_t det_apogee_min_ms; /* apogee: not before this after launch */
    uint8_t det_apogee_drop_m;  /* apogee: this far below the peak ... */
    uint16_t det_apogee_hold_ms; /* ... for this long */
    uint8_t det_landing_band_m;  /* landing: within +- this ... */
    uint8_t det_landing_still_s; /* ... for this long */
} fc_config_t;

#define FC_ROLE_TRANSMITTER 0U /* the flight computer */
#define FC_ROLE_RECEIVER 1U    /* the ground station */

fc_config_t fc_config_defaults(void);

/* 0 if every field is one the firmware can run, else the first bad field's
 * id (1..27, PROTOCOL.md order). */
uint8_t fc_config_check(const fc_config_t* c);

/* LoRa time on air of a `payload`-byte packet at c's modulation, us. */
uint32_t fc_config_time_on_air_us(const fc_config_t* c, uint8_t payload);

/* After the rocket hears the first frame of the ground's Un-arm pair, how
 * long the second may still be on the air (wake preamble + frame + 250 ms
 * margin): Idle holds its first heartbeat that long (idle_enter_quiet). */
uint32_t fc_config_unarm_quiet_ms(const fc_config_t* c);

void fc_config_pack(const fc_config_t* c, uint8_t out[FC_CONFIG_SIZE]);
/* Same settings. Never memcmp the struct: its padding bytes are garbage. */
bool fc_config_equal(const fc_config_t* a, const fc_config_t* b);
/* false: wrong length, version, size or CRC (values not checked). `len` may
 * be longer than the blob (a flash record's padding). A version 2 blob is
 * read with the detection fields at their defaults. */
bool fc_config_unpack(const uint8_t* blob, size_t len, fc_config_t* out);

/* Flash records: magic, sequence, blob. One record per FC_CONFIG_RECORD
 * bytes; an erased (0xFF) slot ends the list. */
void fc_config_record(const fc_config_t* c, uint32_t sequence,
                      uint8_t out[FC_CONFIG_RECORD]);
/* The valid record with the highest sequence in `sector`; false if none.
 * `slot_ok(i)` (may be NULL) says slot i can be read safely. *next_slot is
 * the first erased slot, or the slot count if the sector is full. */
bool fc_config_find(const uint8_t* sector, size_t size,
                    bool (*slot_ok)(size_t slot), fc_config_t* out,
                    uint32_t* sequence, size_t* next_slot);

#ifdef __cplusplus
}
#endif
#endif
