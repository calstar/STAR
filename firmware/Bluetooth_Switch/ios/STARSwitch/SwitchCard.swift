// One switch's card, laid out like the web client's.
import SwiftUI
import SwitchProtocol

struct SwitchCard: View {
    @Environment(SwitchManager.self) private var manager
    let device: SwitchDevice

    @State private var confirming: Bool?  // the output being confirmed
    @State private var failure: String?

    var body: some View {
        // Redraw every second so "no update" appears when notifications stop.
        TimelineView(.periodic(from: .now, by: 1)) { ctx in
            card(stale: device.isStale(at: ctx.date))
        }
        .alert(
            confirming.map { "\($0 ? "Arm" : "Disarm") \(device.name)?" } ?? "",
            isPresented: Binding(get: { confirming != nil }, set: { if !$0 { confirming = nil } }),
            presenting: confirming
        ) { on in
            Button(on ? "Arm" : "Disarm", role: on ? .destructive : nil) { send(on) }
            Button("Cancel", role: .cancel) {}
        } message: { on in
            Text(
                on
                    ? "This powers the load. It stays on until someone disarms; closing this app or losing Bluetooth will not disarm."
                    : "This cuts power to the load. Anything it powers, such as an altimeter, turns off immediately.")
        }
        .alert(
            "Switch", isPresented: Binding(get: { failure != nil }, set: { if !$0 { failure = nil } })
        ) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(failure ?? "")
        }
        .sensoryFeedback(.impact(weight: .heavy), trigger: device.output)
    }

    private func send(_ on: Bool) {
        Task { failure = await device.requestOutput(on) }
    }

    @ViewBuilder
    private func card(stale: Bool) -> some View {
        let s = device.current
        let live = device.link == .connected
        let down = !live || stale

        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text(device.name).font(.headline)
                Spacer()
                Text(linkText(stale: stale)).font(.footnote).foregroundStyle(down ? Palette.warn : Palette.dim)
            }

            HStack {
                pill(s, live: live)
                Spacer()
                loadToggle(s)
            }

            verdictBox(s)

            HStack(spacing: 8) {
                let valid = s.map { $0.inaOk && $0.readingValid } ?? false
                metric("Battery", valid ? String(format: "%.2f V", Double(s!.supply_mV) / 1000) : "—")
                metric("Current", valid ? "\(s!.current_mA) mA" : "—")
                metric("Power", valid ? String(format: "%.2f W", Double(s!.power_mW) / 1000) : "—")
            }

            if let s { metaLine(s) }
            if let fw = device.firmware { firmwareLine(fw) }

            HStack(spacing: 10) {
                actionButton(on: true, s: s)
                actionButton(on: false, s: s)
            }

            Button("Disconnect from this phone") { manager.forget(device) }
                .font(.footnote)
                .foregroundStyle(Palette.dim)
                .frame(maxWidth: .infinity)
        }
        .padding(16)
        .background(Palette.card, in: RoundedRectangle(cornerRadius: 14))
        .overlay(RoundedRectangle(cornerRadius: 14).stroke(down ? Palette.warn : Palette.line))
    }

    private func linkText(stale: Bool) -> String {
        switch device.link {
        case .connecting: return "connecting…"
        case .reconnecting: return "reconnecting…"
        case .connected: return stale ? "no update" : "connected"
        }
    }

    private func pill(_ s: SwitchStatus?, live: Bool) -> some View {
        let text = s.map { ($0.output ? "ARMED" : "DISARMED") + (live ? "" : " (last seen)") } ?? "—"
        return Text(text)
            .font(.system(size: live ? 26 : 18, weight: .bold))
            .padding(.horizontal, 16).padding(.vertical, 6)
            .background(s == nil ? Palette.line : s!.output ? Palette.bad : Palette.off, in: Capsule())
            .foregroundStyle(s == nil ? Palette.dim : .white)
    }

    /// Read-only indicator drawn as a toggle: green/right = output live, red/left = not.
    private func loadToggle(_ s: SwitchStatus?) -> some View {
        let (text, state) = loadIndicator(s)
        return HStack(spacing: 10) {
            Text(text).font(.subheadline)
            ZStack(alignment: state == .yes ? .trailing : state == .no ? .leading : .center) {
                Capsule().fill(state == .yes ? Palette.on : state == .no ? Palette.bad : Palette.line)
                Circle().fill(state == .unknown ? Palette.dim : .white).padding(3)
            }
            .frame(width: 50, height: 28)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(text)
    }

    /// Only speaks up for problems; the toggle covers the rest.
    @ViewBuilder
    private func verdictBox(_ s: SwitchStatus?) -> some View {
        if let err = device.statusError {
            verdictText(err, .bad)
        } else if let s {
            let v = senseVerdict(s)
            if v.level == .bad || s.noBattery { verdictText(v.text, v.level) }
        }
    }

    private func verdictText(_ text: String, _ level: Level) -> some View {
        Text(text)
            .font(.subheadline.weight(.semibold))
            .foregroundStyle(level == .warn ? Color(hex: 0x1A1300) : .white)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 12).padding(.vertical, 10)
            .background(level == .ok ? Palette.on : level == .warn ? Palette.warn : Palette.bad,
                        in: RoundedRectangle(cornerRadius: 8))
    }

    private func metric(_ k: String, _ v: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(k).font(.caption).foregroundStyle(Palette.dim)
            Text(v).font(.body.monospacedDigit())
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(8)
        .background(Color.white.opacity(0.03), in: RoundedRectangle(cornerRadius: 8))
    }

    private func metaLine(_ s: SwitchStatus) -> some View {
        var t = Text("up \(formatUptime(s.uptime_s)) · last boot: \(resetReasonName(s.resetReason))")
        func flag(_ f: String) -> Text { Text(" · ") + Text(f).foregroundColor(Palette.warn) }
        if !s.inaOk { t = t + flag("INA260 missing") }
        if s.noBattery { t = t + flag("no battery") }
        if s.restored { t = t + flag("armed state restored after MCU reset") }
        return t.font(.caption).foregroundStyle(Palette.dim)
    }

    private func firmwareLine(_ fw: SwitchDevice.Firmware) -> some View {
        let detail = Text(fw.text).foregroundColor(fw.flagged ? Palette.warn : Palette.dim)
        let line = fw.hex.map { Text("firmware \($0.prefix(12)) · ") + detail } ?? detail
        return line.font(.caption).foregroundStyle(Palette.dim)
            .textSelection(.enabled)  // long-press to copy the full line
    }

    private func actionButton(on: Bool, s: SwitchStatus?) -> some View {
        let waiting = device.busy == (on ? .arming : .disarming)
        let label = waiting ? (on ? "Arming…" : "Disarming…") : (on ? "Arm" : "Disarm")
        let disabled = !device.canWrite || device.output == on
        return Button { confirming = on } label: {
            Text(label).font(.title3.weight(.semibold)).frame(maxWidth: .infinity).padding(.vertical, 14)
        }
        .buttonStyle(.plain)
        .foregroundStyle(.white)
        .background(on ? Palette.bad : Palette.on, in: RoundedRectangle(cornerRadius: 10))
        .opacity(disabled ? 0.4 : 1)
        .disabled(disabled)
    }
}
