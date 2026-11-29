import Foundation

/// A folder found again after it has been moved or renamed on its volume.
///
/// `Bundle.main` keeps the path the app was launched from, so a PalmClix.app
/// dragged to another folder while it is open would otherwise look for its
/// helper, demo recording and artwork in the old place. A bookmark records the
/// folder's identity, not only its path.
struct TrackedFolder {
    let original: URL
    private let bookmark: Data?

    init(_ url: URL) {
        original = url
        bookmark = try? url.bookmarkData(options: [], includingResourceValuesForKeys: nil, relativeTo: nil)
    }

    /// Where the folder is now, or nil once it no longer exists.
    var current: URL? {
        if let bookmark {
            var stale = false
            if let url = try? URL(resolvingBookmarkData: bookmark, options: [.withoutUI, .withoutMounting],
                                  relativeTo: nil, bookmarkDataIsStale: &stale),
               AppPaths.isDirectory(url) {
                return url
            }
        }
        return AppPaths.isDirectory(original) ? original : nil
    }
}

/// Where PalmClix finds its own files and keeps its library.
///
/// A built PalmClix.app finds everything inside its own bundle
/// (Contents/Resources/Assets, BackendRuntime, Demo), so it can be dragged
/// anywhere, even while it is open. The source-checkout fallbacks only serve the
/// bare development binary built into `.build/` of a checkout and are never used
/// inside an .app; nothing depends on Homebrew. The checkout is found when the
/// program runs, not recorded when it is compiled (no `#filePath`), so the app
/// does not carry the path of the folder it was built in; build_app.sh also
/// strips the debug map, which would, and checks the bundle for that path.
enum AppPaths {
    /// Running as PalmClix.app: every file must then come from the bundle itself.
    static let isInsideApp = Bundle.main.bundleURL.pathExtension == "app"

    static func isDirectory(_ url: URL) -> Bool {
        var directory: ObjCBool = false
        return FileManager.default.fileExists(atPath: url.path, isDirectory: &directory) && directory.boolValue
    }

    /// The source checkout of a bare development binary (development fallback only):
    /// the nearest folder holding Package.swift and Sources/PalmClix above the
    /// executable (`swift build` writes it to `<checkout>/.build/<configuration>/`),
    /// else above the current directory. nil inside PalmClix.app.
    static let packageRoot: URL? = {
        guard !isInsideApp else { return nil }
        let fm = FileManager.default
        let starts = [Bundle.main.executableURL?.resolvingSymlinksInPath().deletingLastPathComponent(),
                      URL(fileURLWithPath: fm.currentDirectoryPath, isDirectory: true)]
        for start in starts.compactMap({ $0?.standardizedFileURL }) {
            var folder = start
            for _ in 0..<64 {
                if fm.fileExists(atPath: folder.appendingPathComponent("Package.swift").path),
                   isDirectory(folder.appendingPathComponent("Sources/PalmClix", isDirectory: true)) {
                    return folder
                }
                if folder.path == "/" { break }
                folder = folder.deletingLastPathComponent()
            }
        }
        return nil
    }()

    /// Sources/PalmClix of that checkout (development fallback only).
    static var sourceFolder: URL? { packageRoot?.appendingPathComponent("Sources/PalmClix", isDirectory: true) }

    /// Contents/Resources (the executable's folder for the bare development binary), recorded at launch.
    private static let launchResources: TrackedFolder? = Bundle.main.resourceURL.map(TrackedFolder.init)

    /// Records where the app's resources are. main.swift calls this first, before the app could be moved.
    static func rememberLaunchLocation() {
        _ = launchResources
    }

    /// Contents/Resources wherever the app is now; nil when the app was deleted
    /// (or moved to another disk) while open.
    static var resourcesFolder: URL? { launchResources?.current }

    static let movedWhileOpen = BackendUnavailable(
        title: "PalmClix was moved or deleted while open",
        detail: "PalmClix can no longer find its own files. Quit PalmClix and open it again.")

    // MARK: Artwork

    /// `Contents/Resources/Assets` of the app; for the development binary
    /// `Bundle.main.resourceURL/Assets`, or `Sources/PalmClix/Assets` when that is absent.
    static var assetsFolder: URL {
        if let resources = resourcesFolder {
            let bundled = resources.appendingPathComponent("Assets", isDirectory: true)
            if isInsideApp || isDirectory(bundled) { return bundled }
        } else if isInsideApp, let launched = Bundle.main.resourceURL {
            return launched.appendingPathComponent("Assets", isDirectory: true)
        }
        if let source = sourceFolder { return source.appendingPathComponent("Assets", isDirectory: true) }
        return (resourcesFolder ?? Bundle.main.bundleURL).appendingPathComponent("Assets", isDirectory: true)
    }

    static func asset(named name: String) -> URL {
        assetsFolder.appendingPathComponent(name + ".png")
    }

    // MARK: USB / photo backend

    struct BackendUnavailable: Error, Equatable {
        let title: String
        let detail: String
    }

    /// The embedded PyInstaller helper, or (development binary only) `$PALMCLIX_PYTHON`
    /// or `<package root>/.venv/bin/python` running `<package root>/palmclix.py`.
    static func backendCommand(_ arguments: [String]) -> Result<(executable: URL, arguments: [String]), BackendUnavailable> {
        let fm = FileManager.default
        let resources = resourcesFolder
        if let helper = resources?.appendingPathComponent("BackendRuntime/palmclix_backend"),
           fm.isExecutableFile(atPath: helper.path) {
            return .success((helper, arguments))
        }
        if isInsideApp {
            guard resources != nil else { return .failure(movedWhileOpen) }
            return .failure(BackendUnavailable(
                title: "USB helper missing",
                detail: "This copy of PalmClix.app is incomplete: Contents/Resources/BackendRuntime/palmclix_backend is missing. Build the app again with ./build_app.sh."))
        }
        guard let root = packageRoot else {
            return .failure(BackendUnavailable(
                title: "USB helper missing",
                detail: "This PalmClix program is neither inside PalmClix.app nor in a PalmClix source folder, so it has no USB helper. Build the app with ./build_app.sh."))
        }
        let python: URL
        if let custom = ProcessInfo.processInfo.environment["PALMCLIX_PYTHON"], !custom.isEmpty {
            python = URL(fileURLWithPath: (custom as NSString).expandingTildeInPath)
        } else {
            python = root.appendingPathComponent(".venv/bin/python")
        }
        let script = root.appendingPathComponent("palmclix.py")
        guard fm.isExecutableFile(atPath: python.path) else {
            return .failure(BackendUnavailable(
                title: "Python setup needed",
                detail: "This copy of PalmClix has no embedded USB helper. When running from source, run ./setup_mac.sh first; for a portable app, run ./build_app.sh once on this Mac."))
        }
        guard fm.fileExists(atPath: script.path) else {
            return .failure(BackendUnavailable(
                title: "Backend missing",
                detail: "The USB helper palmclix.py could not be found next to the PalmClix sources."))
        }
        return .success((python, [script.path] + arguments))
    }

    /// File name of the offline demo recording inside `Contents/Resources/Demo`.
    static let demoFileName = "demo_capture.pcap"

    /// The camera session replayed by File ▸ Download Offline Demo. build_app.sh
    /// embeds it as `Contents/Resources/Demo/demo_capture.pcap`: a synthetic test-card
    /// recording made by tools/make_synthetic_captures.py. The bare development binary
    /// uses `$PALMCLIX_DEMO_CAPTURE`, else the demo build_app.sh generated in
    /// `<package root>/.build-app-work/synthetic/demo.pcap`.
    static func demoRecording() -> Result<URL, BackendUnavailable> {
        let fm = FileManager.default
        let resources = resourcesFolder
        if let bundled = resources?.appendingPathComponent("Demo/\(demoFileName)"),
           fm.fileExists(atPath: bundled.path) {
            return .success(bundled)
        }
        if isInsideApp {
            return .failure(resources == nil ? movedWhileOpen : BackendUnavailable(
                title: "Offline demo unavailable",
                detail: "This copy of PalmClix.app has no demo recording (Contents/Resources/Demo/\(demoFileName)). Build the app again with ./build_app.sh."))
        }
        if let custom = ProcessInfo.processInfo.environment["PALMCLIX_DEMO_CAPTURE"], !custom.isEmpty {
            let chosen = URL(fileURLWithPath: (custom as NSString).expandingTildeInPath)
            if fm.fileExists(atPath: chosen.path) { return .success(chosen) }
        }
        if let generated = packageRoot?.appendingPathComponent(".build-app-work/synthetic/demo.pcap"),
           fm.fileExists(atPath: generated.path) {
            return .success(generated)
        }
        return .failure(BackendUnavailable(
            title: "Offline demo unavailable",
            detail: "No demo recording was found. Run ./build_app.sh once (it generates the demo recording), or set PALMCLIX_DEMO_CAPTURE to a recorded .pcap file."))
    }

    static var demoCapture: URL? { try? demoRecording().get() }

    // MARK: Library and settings (test hooks: PALMCLIX_LIBRARY_ROOT, PALMCLIX_DEFAULTS_SUITE)

    /// `~/Library/Application Support/PalmClix`, or `$PALMCLIX_LIBRARY_ROOT`.
    static var libraryRoot: URL {
        if let custom = ProcessInfo.processInfo.environment["PALMCLIX_LIBRARY_ROOT"], !custom.isEmpty {
            return URL(fileURLWithPath: (custom as NSString).expandingTildeInPath, isDirectory: true)
        }
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support", isDirectory: true)
        return base.appendingPathComponent("PalmClix", isDirectory: true)
    }

    /// `UserDefaults.standard`, or the suite named by `$PALMCLIX_DEFAULTS_SUITE`.
    static let defaults: UserDefaults = {
        if let suite = ProcessInfo.processInfo.environment["PALMCLIX_DEFAULTS_SUITE"], !suite.isEmpty,
           let custom = UserDefaults(suiteName: suite) {
            return custom
        }
        return UserDefaults.standard
    }()

    static var picturesFolder: URL {
        FileManager.default.urls(for: .picturesDirectory, in: .userDomainMask).first
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Pictures", isDirectory: true)
    }
}
