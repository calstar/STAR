// Host test for include/led_pattern.h. Plain C++, no framework:
//   c++ -std=c++17 -Iinclude test/host/led_pattern_test.cpp -o /tmp/led && /tmp/led
#include <cstdio>
#include <cstdlib>
#include <initializer_list>

#include "led_pattern.h"

using namespace led;

static int failures = 0;
#define CHECK(cond)                                                    \
    do {                                                               \
        if (!(cond)) {                                                 \
            std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); \
            failures++;                                                \
        }                                                              \
    } while (0)

constexpr uint32_t LONG_AGO = 0xFFFFFFFF;

static Inputs base(bool armed, Sense s) { return {armed, s, false, true, LONG_AGO, LONG_AGO}; }

// How many ms in [from, to) the LED shows `c`.
static int msOf(const Inputs &in, Rgb c, uint32_t from, uint32_t to) {
    int n = 0;
    for (uint32_t t = from; t < to; t++) n += color(in, t) == c;
    return n;
}

// How many separate times in [from, to) the LED turns to `c`.
static int blinks(const Inputs &in, Rgb c, uint32_t from, uint32_t to) {
    int n = 0;
    bool was = false;
    for (uint32_t t = from; t < to; t++) {
        bool is = color(in, t) == c;
        n += is && !was;
        was = is;
    }
    return n;
}

int main() {
    // Modes.
    CHECK(mode(base(true, Sense::Live)) == Mode::Armed);
    CHECK(mode(base(true, Sense::Open)) == Mode::Fault);
    CHECK(mode(base(true, Sense::LoadPresent)) == Mode::Fault);
    CHECK(mode(base(false, Sense::Live)) == Mode::Fault);
    CHECK(mode(base(false, Sense::LoadPresent)) == Mode::Disarmed);
    CHECK(mode(base(false, Sense::Open)) == Mode::Disarmed);
    CHECK(mode(base(true, Sense::Unknown)) == Mode::Armed);  // settling: no false fault

    // Armed: one 150 ms red blink per 2 s frame, nothing else.
    auto armed = base(true, Sense::Live);
    CHECK(blinks(armed, RED, 0, FRAME_MS) == 1);
    CHECK(msOf(armed, RED, 0, 2 * FRAME_MS) == 300);
    CHECK(msOf(armed, OFF, 0, 2 * FRAME_MS) == 2 * FRAME_MS - 300);

    // Restored: two red blinks per frame.
    auto restored = armed;
    restored.restored = true;
    CHECK(blinks(restored, RED, 0, FRAME_MS) == 2);
    CHECK(msOf(restored, RED, 0, FRAME_MS) == 300);
    CHECK(color(restored, 450) == RED);
    CHECK(color(armed, 450) == OFF);

    // Disarmed: one dim green blink per frame, load or not.
    for (Sense s : {Sense::LoadPresent, Sense::Open}) {
        CHECK(blinks(base(false, s), DIM_GREEN, 0, FRAME_MS) == 1);
        CHECK(msOf(base(false, s), DIM_GREEN, 0, 2 * FRAME_MS) == 300);
        CHECK(msOf(base(false, s), OFF, 0, 2 * FRAME_MS) == 2 * FRAME_MS - 300);
    }
    CHECK(msOf(base(false, Sense::Unknown), OFF, 0, FRAME_MS) == (int)FRAME_MS);

    // No battery, disarmed: one dim blue blink per frame, whatever the sense
    // line says, and no green (green means ready to arm).
    for (Sense s : {Sense::Open, Sense::LoadPresent, Sense::Unknown}) {
        auto nb = base(false, s);
        nb.noBattery = true;
        CHECK(mode(nb) == Mode::DisarmedNoBattery);
        CHECK(blinks(nb, DIM_BLUE, 0, FRAME_MS) == 1);
        CHECK(msOf(nb, DIM_BLUE, 0, FRAME_MS) == 150);
        CHECK(msOf(nb, DIM_GREEN, 0, FRAME_MS) == 0);
    }
    // No battery, armed: VOUT can't be live, so it's the fault.
    auto nbArmed = base(true, Sense::LoadPresent);
    nbArmed.noBattery = true;
    CHECK(mode(nbArmed) == Mode::Fault);
    // INA260 missing on top of no battery: both blue patterns, apart.
    auto nbNoIna = base(false, Sense::Open);
    nbNoIna.noBattery = true;
    nbNoIna.inaOk = false;
    CHECK(msOf(nbNoIna, DIM_BLUE, 0, FRAME_MS) == 150);
    CHECK(msOf(nbNoIna, BLUE, 0, FRAME_MS) == 120);

    // Fault: red flicker, switching every 100 ms.
    auto fault = base(true, Sense::Open);
    CHECK(msOf(fault, RED, 0, 1000) == 500);
    CHECK(msOf(fault, OFF, 0, 1000) == 500);
    CHECK(color(fault, 50) == RED && color(fault, 150) == OFF && color(fault, 250) == RED);

    // INA260 missing: two 60 ms blue blips per frame, and they don't cut into the
    // counted blinks, even the restored double.
    auto noIna = armed;
    noIna.inaOk = false;
    CHECK(blinks(noIna, BLUE, 0, FRAME_MS) == 2);
    CHECK(msOf(noIna, BLUE, 0, FRAME_MS) == 120);
    CHECK(msOf(noIna, RED, 0, FRAME_MS) == 150);
    auto noInaRestored = restored;
    noInaRestored.inaOk = false;
    CHECK(blinks(noInaRestored, RED, 0, FRAME_MS) == 2);
    CHECK(blinks(noInaRestored, BLUE, 0, FRAME_MS) == 2);
    auto noInaDisarmed = base(false, Sense::Open);
    noInaDisarmed.inaOk = false;
    CHECK(msOf(noInaDisarmed, BLUE, 0, FRAME_MS) == 120);
    CHECK(msOf(noInaDisarmed, DIM_GREEN, 0, FRAME_MS) == 150);

    // Only pure primaries, anywhere.
    const Inputs all[] = {armed, restored, fault, noIna, noInaDisarmed,
                          base(false, Sense::LoadPresent), base(false, Sense::Open)};
    for (const auto &in : all)
        for (uint32_t t = 0; t < 3000; t++) {
            Rgb c = color(in, t);
            CHECK((c.r != 0) + (c.g != 0) + (c.b != 0) <= 1);
        }

    // Events win over everything, briefly.
    auto cmd = base(true, Sense::Unknown);
    cmd.sinceCommandMs = 0;
    CHECK(color(cmd, 600) == FLASH_RED);
    cmd.armed = false;
    CHECK(color(cmd, 600) == FLASH_GREEN);
    cmd.sinceCommandMs = EVENT_MS;
    CHECK(color(cmd, 600) == OFF);
    auto conn = base(false, Sense::Open);
    conn.sinceConnectMs = 10;
    CHECK(color(conn, 1500) == BLUE);
    auto connFault = fault;
    connFault.sinceConnectMs = 10;
    CHECK(color(connFault, 1500) == BLUE);

    if (failures) {
        std::printf("%d failure(s)\n", failures);
        return EXIT_FAILURE;
    }
    std::printf("led pattern ok\n");
    return 0;
}
