// swift-tools-version: 5.9
import PackageDescription

// PalmClix for Mac 2.0 — one plain executable target, Swift 5 language mode.
//
// Portability: the artwork in Sources/PalmClix/Assets is deliberately NOT a
// SwiftPM resource. SwiftPM's generated `Bundle.module` accessor hard-codes the
// absolute path of the .build folder and crashes once the app is moved, so
// build_app.sh copies Assets/ into PalmClix.app/Contents/Resources/Assets and
// the app looks there (see AppPaths.swift).
//
// The exclude list is static on purpose. SwiftPM caches the evaluated manifest
// by its text (~/Library/Caches/org.swift.swiftpm), so a list computed from the
// file system goes stale when folders are added or removed later. It matches the
// 2.0 source tree, which no longer has the Sources/PalmClix/Backend copy of the
// Python helper (the helper lives at the package root, see build_app.sh).
let package = Package(
    name: "PalmClixMac",
    platforms: [.macOS(.v12)],
    products: [.executable(name: "PalmClixMac", targets: ["PalmClixMac"])],
    targets: [
        .executableTarget(
            name: "PalmClixMac",
            path: "Sources/PalmClix",
            exclude: ["Assets"]
        )
    ]
)
