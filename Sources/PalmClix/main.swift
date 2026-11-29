import AppKit

// PalmClix for Mac 2.0 — entry point.
//
// Hidden verification modes (no window, no activation, no USB, no backend):
//   --dump-luts                                print the original tone tables as JSON
//   --render-snapshots DIR [--session DIR]     render the interface to PNG files
//   --self-test [--session DIR]                run the built-in assertions
let launchArguments = Array(CommandLine.arguments.dropFirst())
// First of all: where the bundle is, so a PalmClix.app moved while open still finds its files.
AppPaths.rememberLaunchLocation()

func launchArgument(after flag: String) -> String? {
    guard let index = launchArguments.firstIndex(of: flag), index + 1 < launchArguments.count else { return nil }
    return launchArguments[index + 1]
}

if launchArguments.contains("--dump-luts") {
    HiddenModes.dumpLUTs()
    exit(0)
}
if launchArguments.contains("--render-snapshots") {
    guard let output = launchArgument(after: "--render-snapshots") else {
        fputs("usage: PalmClixMac --render-snapshots OUTPUT_DIR [--session SESSION_DIR]\n", stderr)
        exit(2)
    }
    exit(HiddenModes.renderSnapshots(outputDirectory: output, sessionDirectory: launchArgument(after: "--session")))
}
if launchArguments.contains("--self-test") {
    exit(SelfTest.run(sessionDirectory: launchArgument(after: "--session")))
}

let application = NSApplication.shared
let controller = AppController()
application.delegate = controller
application.setActivationPolicy(.regular)
application.run()
