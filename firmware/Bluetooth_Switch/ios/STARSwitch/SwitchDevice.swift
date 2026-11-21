// One switch: its GATT characteristics, the last state it reported, and the
// arm/disarm command. Mirrors the Switch class in web/index.html.
import CoreBluetooth
import Foundation
import Observation
import SwitchProtocol

@Observable
final class SwitchDevice: NSObject, CBPeripheralDelegate, Identifiable {
    enum Link { case connecting, connected, reconnecting }
    enum Busy { case arming, disarming }

    struct Firmware {
        var hex: String?
        var text: String
        var flagged: Bool
    }

    static let staleAfter: TimeInterval = 6  // status notifies every 2 s while connected
    static let confirmTimeout: TimeInterval = 5  // reads take ~1 s at the board's 300-400 ms interval

    let peripheral: CBPeripheral
    /// The GATT name once connected (the board's own STAR-Switch-XXXX), so a
    /// switch added before its scan response arrived still gets its suffix.
    private(set) var name: String
    var id: UUID { peripheral.identifier }

    private(set) var link: Link = .connecting
    private(set) var status: SwitchStatus?
    /// Only ever set from a value the board sent, so the UI never shows a state
    /// the switch hasn't reported.
    private(set) var output: Bool?
    private(set) var statusAt: Date?
    private(set) var statusError: String?
    private(set) var firmware: Firmware?
    private(set) var busy: Busy?
    @ObservationIgnored var forgotten = false

    @ObservationIgnored private var outputChr: CBCharacteristic?
    @ObservationIgnored private var writeError: Error?

    init(peripheral: CBPeripheral, name: String) {
        self.peripheral = peripheral
        self.name = name
        super.init()
        peripheral.delegate = self
    }

    /// The status with the latest Output notification folded in.
    var current: SwitchStatus? {
        guard var s = status else { return nil }
        if let output { s.output = output }
        return s
    }

    func isStale(at now: Date) -> Bool {
        guard link == .connected, let statusAt else { return false }
        return now.timeIntervalSince(statusAt) > Self.staleAfter
    }

    var canWrite: Bool { link == .connected && busy == nil && outputChr != nil && output != nil }

    // MARK: - Link, called by SwitchManager

    func willConnect() {
        if link != .connected { link = status == nil ? .connecting : .reconnecting }
    }

    func didConnect() {
        peripheral.delegate = self
        if let n = peripheral.name, n.hasPrefix(namePrefix) { name = n }
        peripheral.discoverServices([CBUUID(string: SwitchUUID.service)])
    }

    func didDisconnect() {
        outputChr = nil
        link = .reconnecting
    }

    // MARK: - Arm / disarm

    /// Writes the output and waits until the board reports it. Returns an error
    /// message for the user, or nil once the switch has confirmed.
    @MainActor
    func requestOutput(_ on: Bool) async -> String? {
        guard let chr = outputChr else { return "\(name) is not connected." }
        busy = on ? .arming : .disarming
        defer { busy = nil }
        writeError = nil
        peripheral.writeValue(Data([on ? 1 : 0]), for: chr, type: .withResponse)

        // The firmware notifies Output after it has switched; a read every
        // second covers a missed notification.
        let start = Date()
        var lastRead = start
        while Date().timeIntervalSince(start) < Self.confirmTimeout {
            if let writeError { return "Could not \(on ? "arm" : "disarm") \(name): \(writeError.localizedDescription)" }
            if output == on { return nil }
            if Date().timeIntervalSince(lastRead) >= 1, let c = outputChr {
                peripheral.readValue(for: c)
                lastRead = Date()
            }
            try? await Task.sleep(for: .milliseconds(100))
        }
        return "\(name) did not confirm it \(on ? "armed" : "disarmed"). Check the state shown before trying again."
    }

    // MARK: - CBPeripheralDelegate

    func peripheralDidUpdateName(_ peripheral: CBPeripheral) {
        if let n = peripheral.name, n.hasPrefix(namePrefix) { name = n }
    }

    func peripheral(_ peripheral: CBPeripheral, didDiscoverServices error: Error?) {
        guard let svc = peripheral.services?.first(where: { $0.uuid == CBUUID(string: SwitchUUID.service) }) else {
            statusError = "This device has no STAR switch service."
            return
        }
        peripheral.discoverCharacteristics(
            [SwitchUUID.output, SwitchUUID.status, SwitchUUID.firmware].map { CBUUID(string: $0) }, for: svc)
    }

    func peripheral(_ peripheral: CBPeripheral, didDiscoverCharacteristicsFor service: CBService, error: Error?) {
        let chrs = service.characteristics ?? []
        func find(_ u: String) -> CBCharacteristic? { chrs.first { $0.uuid == CBUUID(string: u) } }
        guard let out = find(SwitchUUID.output), let st = find(SwitchUUID.status) else {
            statusError = "Switch is missing its Output or Status characteristic."
            return
        }
        outputChr = out
        peripheral.setNotifyValue(true, for: st)
        peripheral.setNotifyValue(true, for: out)
        peripheral.readValue(for: st)
        peripheral.readValue(for: out)
        if firmware == nil {  // once per board
            if let fw = find(SwitchUUID.firmware) {
                peripheral.readValue(for: fw)
            } else {
                firmware = Firmware(hex: nil, text: "firmware hash not reported (older firmware)", flagged: true)
            }
        }
        link = .connected
    }

    func peripheral(_ peripheral: CBPeripheral, didUpdateValueFor characteristic: CBCharacteristic, error: Error?) {
        guard error == nil, let data = characteristic.value else { return }
        switch characteristic.uuid.uuidString.lowercased() {
        case SwitchUUID.status:
            do {
                let s = try decodeStatus(data)
                status = s
                output = s.output
                statusError = nil
            } catch {
                statusError = error.localizedDescription
            }
            statusAt = Date()
        case SwitchUUID.output:
            if let b = data.first { output = b == 1 }
        case SwitchUUID.firmware:
            lookUpFirmware(data)
        default:
            break
        }
    }

    func peripheral(_ peripheral: CBPeripheral, didWriteValueFor characteristic: CBCharacteristic, error: Error?) {
        if let error { writeError = error }
    }

    // MARK: - Firmware registry

    /// The image SHA-256 the board reports, looked up in CI's firmware registry.
    private func lookUpFirmware(_ data: Data) {
        guard let hex = try? digestHex(data) else {
            firmware = Firmware(hex: nil, text: "firmware hash not reported (older firmware)", flagged: true)
            return
        }
        firmware = Firmware(hex: hex, text: "looking up…", flagged: false)
        Task { @MainActor in
            var req = URLRequest(url: registryURL(hex))
            req.cachePolicy = .reloadIgnoringLocalCacheData
            do {
                let (body, resp) = try await URLSession.shared.data(for: req)
                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                if code == 404 {
                    firmware = Firmware(hex: hex, text: "not a main build (local or PR image)", flagged: true)
                } else if code == 200, let rec = try? JSONDecoder().decode(RegistryRecord.self, from: body) {
                    firmware = Firmware(hex: hex, text: rec.summary, flagged: false)
                } else {
                    firmware = Firmware(hex: hex, text: "registry unreachable (offline?)", flagged: false)
                }
            } catch {
                firmware = Firmware(hex: hex, text: "registry unreachable (offline?)", flagged: false)
            }
        }
    }
}
