#pragma once

// What the SK6805 shows, as a pure function of the switch's state and time, so
// the pattern can be tested on the host (test/host/led_pattern_test.cpp).
//
// Pure red, green and blue only: the SK6805 mixes poorly, so amber reads as
// red-and-green. The colour says which state the switch is in, and the number
// of blinks at the start of each 2 s frame says which variant of it:
//
//   GREEN  disarmed, battery present (ready to arm)   1 dim blink
//   BLUE   disarmed, no battery on J1-3               1 dim blink
//   RED    ARMED, output live                         1 blink
//   RED    ARMED, restored after an MCU reset         2 blinks
//   RED    FAULT: armed but VOUT not live,            fast flicker, 5 Hz
//          or disarmed but live (stuck on)
//   BLUE   INA260 missing                             2 short blips late in the frame,
//                                                     on top of the above
//   events (one 250 ms flash, override the frame):
//          phone connected                            bright blue
//          arm / disarm command                       bright red / bright green

#include <stdint.h>

#include "status.h"

namespace led {

struct Rgb {
    uint8_t r, g, b;
    bool operator==(const Rgb &o) const { return r == o.r && g == o.g && b == o.b; }
};

constexpr Rgb OFF{0, 0, 0};
constexpr Rgb DIM_GREEN{0, 10, 0};
constexpr Rgb RED{60, 0, 0};
constexpr Rgb BLUE{0, 0, 40};
constexpr Rgb DIM_BLUE{0, 0, 12};
constexpr Rgb FLASH_RED{160, 0, 0};
constexpr Rgb FLASH_GREEN{0, 140, 0};

constexpr uint32_t EVENT_MS = 250;  // connect blip and command flash

enum class Mode : uint8_t { DisarmedNoBattery, Disarmed, DisarmedUnknown, Armed, Fault };

struct Inputs {
    bool armed;
    Sense sense;        // Unknown while the sense line settles after a switch
    bool restored;      // armed state re-applied after an MCU reset
    bool inaOk;
    uint32_t sinceCommandMs;  // since the last arm/disarm; large if none
    uint32_t sinceConnectMs;  // since a phone last connected; large if none
    bool noBattery = false;   // J1-3 reads below the battery-present threshold
};

// Armed with no battery is left to the sense line: VOUT can't be live, so it
// reads as a fault.
inline Mode mode(const Inputs &in) {
    if (!in.armed && in.noBattery) return Mode::DisarmedNoBattery;
    if (in.sense == Sense::Unknown) return in.armed ? Mode::Armed : Mode::DisarmedUnknown;
    if (in.armed) return in.sense == Sense::Live ? Mode::Armed : Mode::Fault;
    if (in.sense == Sense::Live) return Mode::Fault;
    return Mode::Disarmed;  // continuity can't see through the bridge board, so it isn't shown
}

// Counted blinks: blink k (0-based) is on for BLINK_ON_MS starting at
// k * BLINK_PERIOD_MS into the frame. Three fit before the INA260 blips.
constexpr uint32_t FRAME_MS = 2000;
constexpr uint32_t BLINK_ON_MS = 150;
constexpr uint32_t BLINK_PERIOD_MS = 400;

inline bool blinkOn(uint32_t tf, uint32_t count) {
    return tf < count * BLINK_PERIOD_MS && tf % BLINK_PERIOD_MS < BLINK_ON_MS;
}

inline Rgb color(const Inputs &in, uint32_t nowMs) {
    if (in.sinceCommandMs < EVENT_MS) return in.armed ? FLASH_RED : FLASH_GREEN;
    if (in.sinceConnectMs < EVENT_MS) return BLUE;

    const uint32_t tf = nowMs % FRAME_MS;
    const Mode m = mode(in);

    if (m == Mode::Fault) return (nowMs / 100) % 2 ? OFF : RED;

    // INA260 missing: two short blue blips in the quiet end of the frame, so they
    // never merge with the counted blinks.
    if (!in.inaOk && ((tf >= 1500 && tf < 1560) || (tf >= 1750 && tf < 1810))) return BLUE;

    switch (m) {
        case Mode::Armed:
            return blinkOn(tf, in.restored ? 2 : 1) ? RED : OFF;
        case Mode::DisarmedNoBattery:
            return blinkOn(tf, 1) ? DIM_BLUE : OFF;
        case Mode::Disarmed:
            return blinkOn(tf, 1) ? DIM_GREEN : OFF;
        default:
            return OFF;  // settling: say nothing rather than guess
    }
}

}  // namespace led
