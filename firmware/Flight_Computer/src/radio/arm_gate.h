/**
 * @file arm_gate.h
 * @brief Decides whether a valid frame is allowed to ARM the rocket or ABORT.
 *
 * Protects against accidents and noise, NOT a deliberate attacker (there is no
 * secret). ARM and ABORT carry the same payload and pass the same rules, so
 * neither a corrupted nor a stray frame can do either:
 *   1. key must equal kArmKey and the next field must equal ~kArmKey
 *   2. target_id must match this rocket
 *   3. sequence must be newer than the last ARM/ABORT accepted (wrap-safe).
 *      The counter is one for all senders: a ground station whose own
 *      counter is behind the last one heard is refused, for both commands,
 *      until it catches up or the rocket reboots.
 *   4. a SECOND valid frame of the same type with seq == first.seq + 1 must
 *      arrive within kArmConfirmWindowMs of the first; only then does
 *      on_frame() return Arm / Abort
 *   Any rejected frame cancels a pending first one.
 *
 * The gate only says whether a command is valid. Whether it is allowed right
 * now (Arm in Idle, Abort only before launch) is the state machine's call
 * (flight_state.h).
 *
 * Time is passed in (now_ms) so tests need no clock. Unsigned subtraction makes
 * a wrapping 32-bit millisecond counter safe.
 */
#ifndef ARM_GATE_H
#define ARM_GATE_H

#include <stdint.h>

#include "frame.h"

namespace radio_link {

/** PLACEHOLDER: lead to choose the real key before flight. */
constexpr uint32_t kArmKey = 0xA5C3965Au;
/** The flight computer's id in an Arm frame (its `target` byte); the ground
 * stations send it, the rocket's Link checks it. Proposal pending review,
 * like the key and window. */
constexpr uint8_t kTargetId = 0x01;
/** Max time between the two frames of a pair. PLACEHOLDER pending review. */
constexpr uint32_t kArmConfirmWindowMs = 2000;

enum class ArmAction : uint8_t {
    None = 0,      // frame is not ARM/ABORT; gate ignores it
    Pending,       // valid first frame; waiting for the confirm
    Arm,           // confirmed: arm now
    Abort,         // confirmed: abort now
    RejectKey,     // key / inverse wrong
    RejectTarget,  // addressed to a different rocket
    RejectStale,   // sequence not newer than last seen
};

class ArmGate {
public:
    explicit ArmGate(uint8_t target_id) : target_id_(target_id) {
    }

    /** Feed one already-validated frame (decode_frame returned Ok). */
    ArmAction on_frame(const Frame& f, uint32_t now_ms);

    /** Call periodically so an unconfirmed frame expires. */
    void tick(uint32_t now_ms);

    /** A first ARM (not ABORT) is waiting for its second. */
    bool arm_pending() const {
        return pending_ && pending_type_ == FrameType::Arm;
    }

private:
    uint8_t target_id_;
    bool have_last_ = false;  // any accepted since boot?
    uint16_t last_seq_ = 0;   // newest accepted sequence
    bool pending_ = false;    // first frame accepted, awaiting confirm
    FrameType pending_type_ = FrameType::Arm;
    uint16_t pending_seq_ = 0;
    uint32_t pending_ms_ = 0;
};

}  // namespace radio_link

#endif  // ARM_GATE_H
