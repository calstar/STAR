import SwiftUI

@main
struct STARSwitchApp: App {
    @State private var manager = SwitchManager()

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environment(manager)
                .preferredColorScheme(.dark)
        }
    }
}

/// The web client's palette, so the app and the page read the same at the pad.
enum Palette {
    static let bg = Color(hex: 0x111418)
    static let card = Color(hex: 0x1B2027)
    static let line = Color(hex: 0x2C333D)
    static let dim = Color(hex: 0x8A94A3)
    static let on = Color(hex: 0x2FB36B)  // green: safe / disarmed / ok
    static let off = Color(hex: 0x59626F)
    static let warn = Color(hex: 0xE0A526)
    static let bad = Color(hex: 0xE5484D)  // red: armed is the hazardous state, like the LED
    static let accent = Color(hex: 0x4C8DFF)
}

extension Color {
    init(hex: UInt32) {
        self.init(
            red: Double((hex >> 16) & 0xFF) / 255, green: Double((hex >> 8) & 0xFF) / 255,
            blue: Double(hex & 0xFF) / 255)
    }
}
