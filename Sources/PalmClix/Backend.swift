import Foundation

/// How the helper ended (spec §2.4: exit code 0 = success, 1 = error).
struct BackendExit: Equatable {
    /// The exit code, or the signal number when a signal ended the helper.
    let status: Int32
    /// true when the helper died from a signal (a crash, or killed by the system).
    let crashed: Bool

    var succeeded: Bool { !crashed && status == 0 }

    /// "exited with code 1", "crashed (signal 11, SIGSEGV)"
    var description: String {
        guard crashed else { return "exited with code \(status)" }
        return "crashed (signal \(status)" + (Self.signalNames[status].map { ", \($0)" } ?? "") + ")"
    }

    private static let signalNames: [Int32: String] = [
        SIGHUP: "SIGHUP", SIGINT: "SIGINT", SIGILL: "SIGILL", SIGTRAP: "SIGTRAP", SIGABRT: "SIGABRT",
        SIGFPE: "SIGFPE", SIGKILL: "SIGKILL", SIGBUS: "SIGBUS", SIGSEGV: "SIGSEGV", SIGPIPE: "SIGPIPE",
        SIGTERM: "SIGTERM"
    ]

    /// The best explanation of an unsuccessful run: the helper's `error` event, the
    /// manifest's `error`, else how the helper ended plus its last stderr line.
    func failureReason(errorEvent: String?, manifestError: String?, lastDiagnostic: String?) -> String {
        if let errorEvent, !errorEvent.isEmpty { return errorEvent }
        if let manifestError, !manifestError.isEmpty { return manifestError }
        let ending = "The USB helper \(description)."
        guard let lastDiagnostic, !lastDiagnostic.isEmpty else { return ending }
        return ending + "\n" + lastDiagnostic
    }
}

/// Runs the USB/photo helper (palmclix.py or its PyInstaller build). stdout and
/// stderr are read line by line on background threads and handed to the main
/// thread in order; `onExit` arrives on the main thread after every line.
final class BackendProcess {
    private let process = Process()
    private(set) var commandLine: String

    init(executable: URL, arguments: [String], workingDirectory: URL?) {
        process.executableURL = executable
        process.arguments = arguments
        if let workingDirectory { process.currentDirectoryURL = workingDirectory }
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONUNBUFFERED"] = "1"
        environment["PYTHONIOENCODING"] = "utf-8"
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        process.environment = environment
        commandLine = ([executable.path] + arguments).map { $0.contains(" ") ? "\"\($0)\"" : $0 }.joined(separator: " ")
    }

    var isRunning: Bool { process.isRunning }

    func start(onLine: @escaping (_ line: String, _ fromStdout: Bool) -> Void,
               onExit: @escaping (_ exit: BackendExit) -> Void) throws {
        let stdoutPipe = Pipe()
        let stderrPipe = Pipe()
        process.standardOutput = stdoutPipe
        process.standardError = stderrPipe
        process.standardInput = FileHandle.nullDevice
        try process.run()

        let readers = DispatchGroup()
        for (pipe, fromStdout) in [(stdoutPipe, true), (stderrPipe, false)] {
            readers.enter()
            DispatchQueue.global(qos: .userInitiated).async {
                LineReader.readLines(from: pipe.fileHandleForReading.fileDescriptor) { line in
                    DispatchQueue.main.async { onLine(line, fromStdout) }
                }
                withExtendedLifetime(pipe) {}
                readers.leave()
            }
        }
        let process = self.process
        DispatchQueue.global(qos: .utility).async {
            readers.wait()
            process.waitUntilExit()
            let exit = BackendExit(status: process.terminationStatus,
                                   crashed: process.terminationReason == .uncaughtSignal)
            DispatchQueue.main.async { onExit(exit) }
        }
    }
}

enum LineReader {
    /// Blocking read until EOF; every complete line (without its newline) goes to `onLine`.
    static func readLines(from descriptor: Int32, onLine: (String) -> Void) {
        var pending = [UInt8]()
        var chunk = [UInt8](repeating: 0, count: 65_536)
        while true {
            let count = chunk.withUnsafeMutableBytes { read(descriptor, $0.baseAddress, $0.count) }
            if count > 0 {
                pending.append(contentsOf: chunk[0..<count])
                var start = 0
                while let newline = pending[start...].firstIndex(of: 10) {
                    onLine(decode(pending[start..<newline]))
                    start = newline + 1
                }
                if start > 0 { pending.removeFirst(start) }
            } else if count < 0 && errno == EINTR {
                continue
            } else {
                break
            }
        }
        if !pending.isEmpty { onLine(decode(pending[...])) }
    }

    private static func decode(_ bytes: ArraySlice<UInt8>) -> String {
        var line = String(decoding: bytes, as: UTF8.self)
        if line.hasSuffix("\r") { line.removeLast() }
        return line
    }
}

/// One `PALMCLIX_EVENT {json}` line (spec §2.4).
struct BackendEvent {
    static let prefix = "PALMCLIX_EVENT "

    let name: String
    let payload: [String: Any]

    static func parse(_ line: String) -> BackendEvent? {
        guard line.hasPrefix(prefix),
              let data = String(line.dropFirst(prefix.count)).data(using: .utf8),
              let payload = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let name = payload["event"] as? String else { return nil }
        return BackendEvent(name: name, payload: payload)
    }

    func int(_ key: String) -> Int? { SessionManifest.integer(payload[key]) }
    func string(_ key: String) -> String? { payload[key] as? String }
    func bool(_ key: String) -> Bool? { payload[key] as? Bool }
}

/// Progress-bar fraction per event (spec §3.5).
enum ProgressModel {
    static func fraction(for event: BackendEvent) -> Double? {
        switch event.name {
        case "metadata":
            return 0.03
        case "catalog":
            return 0.07
        case "chunk":
            guard let completed = event.int("completed_bytes"), let total = event.int("total_bytes"), total > 0 else {
                return 0.07
            }
            return 0.07 + 0.73 * min(1, max(0, Double(completed) / Double(total)))
        case "photo":
            guard let k = event.int("index"), let m = event.int("total"), m > 0 else { return 0.80 }
            return 0.80 + 0.20 * min(1, max(0, Double(k) / Double(m)))
        case "done":
            return 1.0
        default:
            return nil
        }
    }
}

/// Camera presence via system_profiler (no USB traffic to the camera).
enum USBProbe {
    /// Blocking; call off the main thread.
    static func cameraStatus() -> String {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/sbin/system_profiler")
        process.arguments = ["-json", "SPUSBDataType"]
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = FileHandle.nullDevice
        do {
            try process.run()
            let content = pipe.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            guard process.terminationStatus == 0,
                  let object = try? JSONSerialization.jsonObject(with: content) else {
                return "USB detection unavailable"
            }
            return containsCamera(object) ? "PalmClix connected — 2770:9120" : "PalmClix not connected"
        } catch {
            return "USB detection unavailable"
        }
    }

    static func containsCamera(_ object: Any) -> Bool {
        if let dictionary = object as? [String: Any] {
            let vendor = String(describing: dictionary["vendor_id"] ?? "").lowercased()
            let product = String(describing: dictionary["product_id"] ?? "").lowercased()
            if vendor.contains("0x2770") && product.contains("0x9120") { return true }
            return dictionary.values.contains(where: containsCamera)
        }
        if let array = object as? [Any] { return array.contains(where: containsCamera) }
        return false
    }
}
