// cd ios/SwitchProtocol && swift test   (needs a host C++ compiler)
// Same checks as web/test/protocol.test.mjs: the decoder is held against the
// firmware's C StatusPacket and ble_link.cpp, not against itself.
import Foundation
import XCTest

@testable import SwitchProtocol

private let firmwareDir = URL(fileURLWithPath: #filePath)
    .deletingLastPathComponent()  // SwitchProtocolTests
    .deletingLastPathComponent()  // Tests
    .deletingLastPathComponent()  // SwitchProtocol
    .deletingLastPathComponent()  // ios
    .deletingLastPathComponent()  // Bluetooth_Switch

/// Compiles web/test/pack_status.cpp against include/status.h and returns the bytes it writes.
private func packedStatus() throws -> Data {
    let exe = FileManager.default.temporaryDirectory.appendingPathComponent("pack-\(UUID().uuidString)")
    let cc = Process()
    cc.executableURL = URL(fileURLWithPath: "/usr/bin/env")
    cc.arguments = [
        "c++", "-std=c++17", "-I", firmwareDir.appendingPathComponent("include").path,
        firmwareDir.appendingPathComponent("web/test/pack_status.cpp").path, "-o", exe.path,
    ]
    try cc.run()
    cc.waitUntilExit()
    XCTAssertEqual(cc.terminationStatus, 0, "c++ failed")

    let run = Process()
    let out = Pipe()
    run.executableURL = exe
    run.standardOutput = out
    try run.run()
    let bytes = out.fileHandleForReading.readDataToEndOfFile()
    run.waitUntilExit()
    return bytes
}

final class SwitchProtocolTests: XCTestCase {
    func testDecodesTheCStruct() throws {
        let bytes = try packedStatus()
        XCTAssertEqual(bytes.count, statusLength)
        let s = try decodeStatus(bytes)
        XCTAssertEqual(
            s,
            SwitchStatus(
                version: 1, output: true, sense: 3, flags: 15, supply_mV: 8412, current_mA: -123,
                power_mW: 1035, sense_mV: 2471, uptime_s: 0x0102_0304, resetReason: 9))
        XCTAssertTrue(s.inaOk && s.readingValid && s.restored && s.noBattery)
        XCTAssertEqual(resetReasonName(s.resetReason), "brownout")
    }

    func testVerdicts() throws {
        var s = try decodeStatus(packedStatus())
        XCTAssertEqual(senseVerdict(s).level, .bad)  // armed with no battery
        var off = s
        off.output = false
        XCTAssertEqual(senseVerdict(off).level, .warn)
        off.sense = Sense.loadPresent.rawValue
        XCTAssertTrue(senseVerdict(off).text.contains("No battery"))  // beats "load present"

        s.flags &= ~StatusFlag.noBattery
        XCTAssertEqual(senseVerdict(s).level, .ok)
        var armedOpen = s
        armedOpen.sense = Sense.open.rawValue
        XCTAssertEqual(senseVerdict(armedOpen).level, .bad)

        var disarmed = s
        disarmed.output = false
        XCTAssertEqual(senseVerdict(disarmed).level, .bad)  // disarmed but live: stuck on
        disarmed.sense = Sense.loadPresent.rawValue
        XCTAssertEqual(senseVerdict(disarmed).text, "Disarmed")
        disarmed.sense = Sense.open.rawValue
        XCTAssertEqual(senseVerdict(disarmed).text, "Disarmed")  // no load is not a warning
    }

    func testRefusesWhatItCantRead() throws {
        var bad = try packedStatus()
        bad[0] = 2
        XCTAssertThrowsError(try decodeStatus(bad)) { XCTAssertEqual($0 as? ProtocolError, .badStatusVersion(2)) }
        XCTAssertThrowsError(try decodeStatus(Data(count: 16))) {
            XCTAssertEqual($0 as? ProtocolError, .badStatusLength(16))
        }
    }

    func testUUIDsMatchTheFirmware() throws {
        let src = try String(contentsOf: firmwareDir.appendingPathComponent("src/ble_link.cpp"), encoding: .utf8)
        for u in [SwitchUUID.service, SwitchUUID.output, SwitchUUID.status, SwitchUUID.firmware] {
            XCTAssertTrue(src.contains("\"\(u)\""), u)
        }
        let status = try String(contentsOf: firmwareDir.appendingPathComponent("include/status.h"), encoding: .utf8)
        XCTAssertTrue(status.contains("STATUS_VERSION = \(statusVersion);"))
    }

    func testFirmwareDigest() throws {
        let h = Data((0..<32).map { UInt8($0 * 8 + 1) })
        let hex = try digestHex(h)
        XCTAssertEqual(hex, h.map { String(format: "%02x", $0) }.joined())
        XCTAssertNotNil(hex.range(of: "^[0-9a-f]{64}$", options: .regularExpression))
        XCTAssertThrowsError(try digestHex(Data(count: 31))) { XCTAssertEqual($0 as? ProtocolError, .badDigestLength(31)) }
        XCTAssertTrue(registryURL("ab").absoluteString.hasSuffix("/firmware-registry/Bluetooth_Switch/ab.json"))

        let ci = try String(
            contentsOf: firmwareDir.appendingPathComponent("../../.github/workflows/firmware-ci.yml"), encoding: .utf8)
        XCTAssertNotNil(
            ci.range(of: "board: \(registryBoard),\\s+project: Bluetooth_Switch", options: .regularExpression))
    }

    func testLoadIndicatorAndUptime() {
        XCTAssertEqual(loadIndicator(nil).state, .unknown)
        XCTAssertEqual(formatUptime(42), "42s")
        XCTAssertEqual(formatUptime(125), "2m 5s")
        XCTAssertEqual(formatUptime(3725), "1h 2m")
    }
}
