// BLE contract with the firmware. Keep in step with src/ble_link.cpp,
// include/status.h and web/protocol.js; the tests check the layout against the
// C struct and the UUIDs against ble_link.cpp.
import Foundation

public enum SwitchUUID {
    public static let service = "53544152-0001-4b8a-9d3e-7a1c2f6b0e10"
    public static let output = "53544152-0002-4b8a-9d3e-7a1c2f6b0e10"  // u8: 1 = ARM, 0 = DISARM
    public static let status = "53544152-0003-4b8a-9d3e-7a1c2f6b0e10"  // StatusPacket, notifies every 2 s
    public static let firmware = "53544152-0004-4b8a-9d3e-7a1c2f6b0e10"  // 32-byte image SHA-256, read-only
}

public let namePrefix = "STAR-Switch"
public let statusVersion: UInt8 = 1
public let statusLength = 17

/// What the continuity/sense divider on VOUT says (`enum class Sense`).
public enum Sense: UInt8 {
    case unknown = 0, loadPresent = 1, open = 2, live = 3
}

public enum StatusFlag {
    public static let inaOk: UInt8 = 1 << 0
    public static let readingValid: UInt8 = 1 << 1
    public static let restored: UInt8 = 1 << 2
    public static let noBattery: UInt8 = 1 << 3
}

public struct SwitchStatus: Equatable {
    public var version: UInt8
    public var output: Bool
    public var sense: UInt8  // raw, so a value this app doesn't know still shows up
    public var flags: UInt8
    public var supply_mV: UInt16
    public var current_mA: Int16
    public var power_mW: UInt16
    public var sense_mV: UInt16
    public var uptime_s: UInt32
    public var resetReason: UInt8

    public var inaOk: Bool { flags & StatusFlag.inaOk != 0 }
    public var readingValid: Bool { flags & StatusFlag.readingValid != 0 }
    public var restored: Bool { flags & StatusFlag.restored != 0 }
    public var noBattery: Bool { flags & StatusFlag.noBattery != 0 }
    public var isLive: Bool { sense == Sense.live.rawValue }
}

public enum ProtocolError: LocalizedError, Equatable {
    case badStatusLength(Int)
    case badStatusVersion(UInt8)
    case badDigestLength(Int)

    public var errorDescription: String? {
        switch self {
        case .badStatusLength(let n): return "status packet is \(n) bytes, expected \(statusLength)"
        case .badStatusVersion(let v): return "status version \(v); this app reads \(statusVersion)"
        case .badDigestLength(let n): return "firmware hash is \(n) bytes, expected 32"
        }
    }
}

/// Raw Status characteristic bytes -> status, or throws on a packet this app can't read.
public func decodeStatus(_ data: Data) throws -> SwitchStatus {
    let b = [UInt8](data)
    guard b.count >= statusLength else { throw ProtocolError.badStatusLength(b.count) }
    guard b[0] == statusVersion else { throw ProtocolError.badStatusVersion(b[0]) }
    func u16(_ i: Int) -> UInt16 { UInt16(b[i]) | UInt16(b[i + 1]) << 8 }
    func u32(_ i: Int) -> UInt32 { UInt32(u16(i)) | UInt32(u16(i + 2)) << 16 }
    return SwitchStatus(
        version: b[0], output: b[1] == 1, sense: b[2], flags: b[3],
        supply_mV: u16(4), current_mA: Int16(bitPattern: u16(6)), power_mW: u16(8),
        sense_mV: u16(10), uptime_s: u32(12), resetReason: b[16])
}

// MARK: - What the status means

public enum Level { case ok, warn, bad }

public struct Verdict: Equatable {
    public let level: Level
    public let text: String
}

/// What the sense line says about the output, given what the output should be.
public func senseVerdict(_ s: SwitchStatus) -> Verdict {
    if s.noBattery {
        return s.output
            ? Verdict(level: .bad, text: "Armed, but no battery is connected, so the load has no power.")
            : Verdict(level: .warn, text: "No battery connected")
    }
    if s.sense == Sense.unknown.rawValue { return Verdict(level: .warn, text: "Sense settling") }
    if s.output {
        return s.isLive
            ? Verdict(level: .ok, text: "Armed: output live")
            : Verdict(level: .bad, text: "Armed, but no power is reaching the output. Check the battery; if it's fine, the switch may be faulty.")
    }
    // Disarmed continuity can't see through the bridge board, so load and open both read as plain disarmed.
    if !s.isLive { return Verdict(level: .ok, text: "Disarmed") }
    return Verdict(level: .bad, text: "Disarmed, but the output still has power. The switch may be stuck on.")
}

public enum LoadState { case yes, no, unknown }

/// Label and state for the read-only "is the output live" toggle.
public func loadIndicator(_ s: SwitchStatus?) -> (text: String, state: LoadState) {
    guard let s, s.sense != Sense.unknown.rawValue else { return ("Load —", .unknown) }
    if s.output { return s.isLive ? ("Output live", .yes) : ("Output not live", .no) }
    if !s.isLive { return ("Output off", .no) }
    return ("Load —", .unknown)  // disarmed but live: the verdict says why
}

// esp_reset_reason_t
private let resetReasons = [
    "unknown", "power-on", "external pin", "software", "panic", "interrupt watchdog",
    "task watchdog", "other watchdog", "deep sleep", "brownout", "SDIO", "USB",
    "JTAG", "eFuse", "power glitch", "CPU lockup",
]

public func resetReasonName(_ r: UInt8) -> String {
    Int(r) < resetReasons.count ? resetReasons[Int(r)] : "reason \(r)"
}

public func formatUptime(_ t: UInt32) -> String {
    let h = t / 3600, m = (t % 3600) / 60, s = t % 60
    return h > 0 ? "\(h)h \(m)m" : m > 0 ? "\(m)m \(s)s" : "\(s)s"
}

// MARK: - Firmware registry

/// CI writes a record per image to the firmware-registry branch, keyed on the
/// digest the board reports (.github/workflows/firmware-ci.yml).
public let registryBoard = "Bluetooth_Switch"

public func registryURL(_ digestHex: String) -> URL {
    URL(string: "https://raw.githubusercontent.com/calstar/STAR/firmware-registry/\(registryBoard)/\(digestHex).json")!
}

/// Raw Firmware characteristic bytes -> lowercase hex, the way the registry names files.
public func digestHex(_ data: Data) throws -> String {
    guard data.count == 32 else { throw ProtocolError.badDigestLength(data.count) }
    return data.map { String(format: "%02x", $0) }.joined()
}

public struct RegistryRecord: Decodable {
    public let commits: [String]?
    public let subject: String?
    public let first_subject: String?

    /// "abcd1234 subject", the way the web page shows it.
    public var summary: String {
        let last = commits?.last ?? ""
        return "\(last.prefix(8)) \(subject ?? first_subject ?? "")".trimmingCharacters(in: .whitespaces)
    }
}
