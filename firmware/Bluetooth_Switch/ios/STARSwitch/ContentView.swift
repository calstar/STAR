import CoreBluetooth
import SwiftUI

struct ContentView: View {
    @Environment(SwitchManager.self) private var manager
    @State private var showingScan = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 14) {
                    if let problem = bluetoothProblem {
                        Notice(text: problem, bad: true)
                    } else if manager.switches.isEmpty {
                        Notice(
                            text: "No switch connected. Power the board, then tap Connect switch and pick a STAR-Switch-XXXX.",
                            bad: false)
                    }
                    ForEach(manager.switches) { SwitchCard(device: $0) }
                }
                .padding(16)
            }
            .background(Palette.bg)
            .navigationTitle("STAR Switch")
            .toolbar {
                ToolbarItem(placement: .primaryAction) {
                    Button("Connect switch") { showingScan = true }
                        .disabled(manager.bluetoothState != .poweredOn)
                }
            }
            .sheet(isPresented: $showingScan) { ScanSheet() }
        }
        // Keep the screen on while the app is open: you are usually watching the pad.
        .onAppear { UIApplication.shared.isIdleTimerDisabled = true }
        .onDisappear { UIApplication.shared.isIdleTimerDisabled = false }
    }

    private var bluetoothProblem: String? {
        switch manager.bluetoothState {
        case .poweredOff: return "Bluetooth is off. Turn it on in Control Center or Settings."
        case .unauthorized: return "STAR Switch isn't allowed to use Bluetooth. Allow it in Settings › STAR Switch."
        case .unsupported: return "This device has no Bluetooth LE (the simulator doesn't). Run it on an iPhone."
        default: return nil
        }
    }
}

struct Notice: View {
    let text: String
    let bad: Bool

    var body: some View {
        Text(text)
            .foregroundStyle(bad ? .primary : Palette.dim)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(14)
            .background(Palette.card, in: RoundedRectangle(cornerRadius: 12))
            .overlay(RoundedRectangle(cornerRadius: 12).stroke(bad ? Palette.bad : Palette.line))
    }
}

/// Lists switches in range; tapping one adds it and connects.
struct ScanSheet: View {
    @Environment(SwitchManager.self) private var manager
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                if manager.newSwitches.isEmpty {
                    HStack(spacing: 10) {
                        ProgressView()
                        Text("Looking for switches…").foregroundStyle(Palette.dim)
                    }
                }
                ForEach(manager.newSwitches) { d in
                    Button {
                        manager.add(d)
                        dismiss()
                    } label: {
                        HStack {
                            Text(d.name).font(.body.weight(.semibold))
                            Spacer()
                            SignalBars(rssi: d.rssi)
                            Text("\(d.rssi) dBm").font(.caption.monospacedDigit()).foregroundStyle(Palette.dim)
                        }
                    }
                }
            }
            .navigationTitle("Connect switch")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } } }
        }
        .onAppear { manager.startScan() }
        .onDisappear { manager.stopScan() }
    }
}

struct SignalBars: View {
    let rssi: Int
    private var bars: Int { rssi > -60 ? 4 : rssi > -70 ? 3 : rssi > -80 ? 2 : 1 }

    var body: some View {
        HStack(alignment: .bottom, spacing: 2) {
            ForEach(1...4, id: \.self) { i in
                RoundedRectangle(cornerRadius: 1)
                    .fill(i <= bars ? Color.primary : Palette.line)
                    .frame(width: 4, height: CGFloat(4 + i * 3))
            }
        }
    }
}
