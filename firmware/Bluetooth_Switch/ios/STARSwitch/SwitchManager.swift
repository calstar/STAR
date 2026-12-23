// Owns CoreBluetooth: scanning for switches, connecting, and reconnecting.
// Everything runs on the main queue, so the UI can read it directly.
import CoreBluetooth
import Foundation
import Observation
import SwitchProtocol

struct Discovered: Identifiable {
    let peripheral: CBPeripheral
    var name: String
    var rssi: Int
    var id: UUID { peripheral.identifier }
}

@Observable
final class SwitchManager: NSObject, CBCentralManagerDelegate {
    private(set) var bluetoothState: CBManagerState = .unknown
    private(set) var switches: [SwitchDevice] = []
    private(set) var discovered: [UUID: Discovered] = [:]
    private(set) var scanning = false

    @ObservationIgnored private var central: CBCentralManager!
    @ObservationIgnored private let serviceUUID = CBUUID(string: SwitchUUID.service)
    /// Switches added on this phone, reconnected at launch. A switch keeps its
    /// output whatever the phone does, so remembering it is only a convenience.
    @ObservationIgnored private let savedKey = "savedSwitches"

    override init() {
        super.init()
        central = CBCentralManager(delegate: self, queue: nil)
    }

    // MARK: - Scanning

    func startScan() {
        discovered = [:]
        guard central.state == .poweredOn else { return }
        // Duplicates on, so the signal strength in the list stays current.
        central.scanForPeripherals(
            withServices: [serviceUUID], options: [CBCentralManagerScanOptionAllowDuplicatesKey: true])
        scanning = true
    }

    func stopScan() {
        if central.state == .poweredOn { central.stopScan() }
        scanning = false
    }

    /// Switches seen by the scan that aren't already added, strongest first.
    var newSwitches: [Discovered] {
        let added = Set(switches.map(\.id))
        return discovered.values.filter { !added.contains($0.id) }.sorted { $0.rssi > $1.rssi }
    }

    // MARK: - Adding and forgetting

    func add(_ d: Discovered) {
        guard !switches.contains(where: { $0.id == d.id }) else { return }
        let sw = SwitchDevice(peripheral: d.peripheral, name: d.name)
        switches.append(sw)
        connect(sw)
        save()
    }

    /// Drops the link only. The switch's output is not touched.
    func forget(_ sw: SwitchDevice) {
        sw.forgotten = true
        central.cancelPeripheralConnection(sw.peripheral)
        switches.removeAll { $0.id == sw.id }
        save()
    }

    private func connect(_ sw: SwitchDevice) {
        guard central.state == .poweredOn, !sw.forgotten else { return }
        sw.willConnect()
        // A CoreBluetooth connect never times out: if the switch is out of
        // range it completes whenever the switch comes back.
        central.connect(sw.peripheral)
    }

    private func save() {
        UserDefaults.standard.set(
            switches.map { ["id": $0.id.uuidString, "name": $0.name] }, forKey: savedKey)
    }

    private func restoreSaved() {
        guard switches.isEmpty,
            let saved = UserDefaults.standard.array(forKey: savedKey) as? [[String: String]]
        else { return }
        let ids = saved.compactMap { $0["id"].flatMap(UUID.init(uuidString:)) }
        for p in central.retrievePeripherals(withIdentifiers: ids) {
            let name = saved.first { $0["id"] == p.identifier.uuidString }?["name"] ?? p.name ?? namePrefix
            switches.append(SwitchDevice(peripheral: p, name: name))
        }
    }

    private func device(_ p: CBPeripheral) -> SwitchDevice? { switches.first { $0.id == p.identifier } }

    // MARK: - CBCentralManagerDelegate

    func centralManagerDidUpdateState(_ central: CBCentralManager) {
        bluetoothState = central.state
        if central.state == .poweredOn {
            restoreSaved()
            switches.forEach(connect)
            if scanning { startScan() }
        } else {
            switches.forEach { $0.didDisconnect() }
        }
    }

    func centralManager(
        _ central: CBCentralManager, didDiscover peripheral: CBPeripheral,
        advertisementData: [String: Any], rssi RSSI: NSNumber
    ) {
        // The full name (STAR-Switch-XXXX) is in the scan response, which comes after
        // the first advertisement: never let a packet without it erase it.
        let name = advertisementData[CBAdvertisementDataLocalNameKey] as? String ?? peripheral.name
            ?? discovered[peripheral.identifier]?.name ?? namePrefix
        let rssi = RSSI.intValue
        guard rssi != 127 else { return }  // 127 = "not available"
        discovered[peripheral.identifier] = Discovered(peripheral: peripheral, name: name, rssi: rssi)
    }

    func centralManager(_ central: CBCentralManager, didConnect peripheral: CBPeripheral) {
        device(peripheral)?.didConnect()
    }

    func centralManager(_ central: CBCentralManager, didFailToConnect peripheral: CBPeripheral, error: Error?) {
        guard let sw = device(peripheral) else { return }
        sw.didDisconnect()
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in self?.connect(sw) }
    }

    func centralManager(
        _ central: CBCentralManager, didDisconnectPeripheral peripheral: CBPeripheral, error: Error?
    ) {
        guard let sw = device(peripheral) else { return }
        sw.didDisconnect()
        connect(sw)  // the output is untouched; just get the link back
    }
}
