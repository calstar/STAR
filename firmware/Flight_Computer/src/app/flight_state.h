#ifndef STAR_FLIGHT_STATE_H
#define STAR_FLIGHT_STATE_H

/*
 * The flight computer's top-level states, as drawn in Flight_computer.drawio:
 *
 *   power on -> SELF_TEST -(done)-> IDLE -(Arm)-> ARMED -(launch)-> LAUNCHED
 *                                     ^             |                  |
 *                                     +--(Abort)----+            (apogee)
 *                                                                      v
 *                                                                  RECOVERY
 *
 * This file is only the transition table: which event moves which state
 * where. It does no I/O and owns no timers, so it runs unchanged on a laptop
 * (tests/emmc) and on the board. sensors_task raises LAUNCH_DETECTED when
 * flight_detect.c sees a launch: from then on no command from the ground can
 * stop the log. Nothing raises APOGEE_DETECTED: apogee and landing are only
 * recorded (REC_EVENT), so the board stays LAUNCHED until power-off.
 */

#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    FLIGHT_SELF_TEST = 0,
    FLIGHT_IDLE,
    FLIGHT_ARMED,
    FLIGHT_LAUNCHED,
    FLIGHT_RECOVERY,
    FLIGHT_STATE_COUNT
} flight_state_t;

typedef enum {
    FLIGHT_EV_SELF_TEST_DONE = 0,
    FLIGHT_EV_ARM,
    FLIGHT_EV_ABORT,
    FLIGHT_EV_LAUNCH_DETECTED,
    FLIGHT_EV_APOGEE_DETECTED,
    FLIGHT_EVENT_COUNT
} flight_event_t;

/*
 * The state after `event` arrives in `state`. An event the diagram does not
 * draw from that state leaves it unchanged: Abort after launch is ignored,
 * Arm while armed is ignored. An out-of-range state or event also returns
 * `state` unchanged.
 */
flight_state_t flight_state_next(flight_state_t state, flight_event_t event);

/*
 * Whether the eMMC flight log records in this state. It starts at ARMED, not
 * LAUNCHED, so the pad and the launch itself are in the log. ARMED, LAUNCHED
 * and RECOVERY record; SELF_TEST and IDLE leave the eMMC untouched.
 */
bool flight_state_logs_to_emmc(flight_state_t state);

/* Upper-case name for logs and the ground station ("ARMED"); "?" if bad. */
const char* flight_state_name(flight_state_t state);

#ifdef __cplusplus
}
#endif
#endif
