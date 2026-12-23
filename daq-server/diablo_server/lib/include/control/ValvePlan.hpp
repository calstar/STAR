#pragma once

#include <charconv>
#include <cstdint>
#include <map>
#include <string>

namespace sequencer {

/**
 * A per-run override of what one state's actuator column does to one valve.
 *
 * Feed-system characterization changes valve timing between shots (trim the LOX/fuel lead, or
 * flow one tank at a time). The delays CSV is config, frozen for a session, so a plan rides on the
 * TRANSITION command instead and is never stored. Roles the plan does not name follow the CSVs.
 * SequencerService accepts one only for a gui_settable hold state, which the burn never is.
 */
struct ValveOverride {
    /** Command CLOSED on entry whatever the column says. A plan can only move a valve towards
     *  shut, never open one the column closes. */
    bool hold_shut = false;
    /** ms after state entry before this valve is commanded. An explicit 0 cancels a CSV stagger
     *  (an absent role keeps it). Ignored when hold_shut. */
    uint32_t delay_ms = 0;
};

/** role name -> what this run does with it. */
using ValvePlan = std::map<std::string, ValveOverride>;

/** The override for `role`, or null when there is no plan or it does not name the role. */
inline const ValveOverride* findOverride(const ValvePlan* plan, const std::string& role) {
    if (!plan)
        return nullptr;
    const auto it = plan->find(role);
    return it == plan->end() ? nullptr : &it->second;
}

/** Wire ceiling only, so a garbage frame is rejected at parse time. The real limit is the hold
 *  window, enforced by SequencerService. */
inline constexpr uint32_t kMaxValveDelayMs = 60000;

/**
 * Parse `<role>=<ms|shut>[,<role>=<ms|shut>...]`. Role names may contain spaces but not ',' or
 * '='. Strict: anything malformed is refused (false, `error` set) and `out` is left untouched, so
 * a bad frame moves nothing.
 */
inline bool parseValvePlan(const std::string& text, ValvePlan& out, std::string* error = nullptr) {
    auto fail = [&](const std::string& why) {
        if (error)
            *error = why;
        return false;
    };
    auto trim = [](const std::string& s) {
        const size_t a = s.find_first_not_of(" \t\r\n");
        if (a == std::string::npos)
            return std::string();
        const size_t b = s.find_last_not_of(" \t\r\n");
        return s.substr(a, b - a + 1);
    };

    ValvePlan plan;
    size_t pos = 0;
    while (pos <= text.size()) {
        const size_t comma = text.find(',', pos);
        const std::string field =
            trim(comma == std::string::npos ? text.substr(pos) : text.substr(pos, comma - pos));
        if (field.empty())
            return fail("empty entry in valve plan");

        const size_t eq = field.rfind('=');
        if (eq == std::string::npos || eq == 0)
            return fail("valve plan entry is not <valve>=<ms|shut>");
        const std::string role = trim(field.substr(0, eq));
        const std::string value = trim(field.substr(eq + 1));
        if (role.empty())
            return fail("valve plan entry with no valve name");
        if (plan.count(role))
            return fail("valve \"" + role + "\" appears twice in the valve plan");

        ValveOverride ov;
        if (value == "shut") {
            ov.hold_shut = true;
        } else {
            // Digits only, like parseHoldMs (atoi("1e3") is 1). Zero is allowed: it cancels a
            // stagger.
            if (value.empty())
                return fail("valve \"" + role + "\" has no delay");
            uint64_t v = 0;
            const char* first = value.data();
            const char* last = value.data() + value.size();
            const auto res = std::from_chars(first, last, v);
            if (res.ec != std::errc() || res.ptr != last)
                return fail("valve \"" + role + "\" has a non-numeric delay");
            if (v > kMaxValveDelayMs)
                return fail("valve \"" + role + "\" delay exceeds " +
                            std::to_string(kMaxValveDelayMs) + " ms");
            ov.delay_ms = static_cast<uint32_t>(v);
        }
        plan.emplace(role, ov);

        if (comma == std::string::npos)
            break;
        pos = comma + 1;
    }

    if (plan.empty())
        return fail("empty valve plan");
    out = std::move(plan);
    return true;
}

}  // namespace sequencer
