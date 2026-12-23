// swift-tools-version:5.9
// The BLE contract with the switch firmware, kept apart from the app so
// `swift test` can check it against the C StatusPacket without a simulator.
import PackageDescription

let package = Package(
    name: "SwitchProtocol",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [.library(name: "SwitchProtocol", targets: ["SwitchProtocol"])],
    targets: [
        .target(name: "SwitchProtocol"),
        .testTarget(name: "SwitchProtocolTests", dependencies: ["SwitchProtocol"]),
    ]
)
