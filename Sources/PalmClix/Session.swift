import Foundation

// MARK: - manifest.json (schema palmclix-session/2, written by palmclix.py)

struct PhotoRecord: Equatable {
    let id: String
    let number: Int
    let entry: Int
    let frame: Int
    /// "still" or "clip-frame"
    let kind: String
    let width: Int
    let height: Int
    let compressed: Bool
    /// High Quality base (VNG demosaic).
    let hq: URL
    /// High Speed base (bilinear demosaic).
    let hs: URL

    var isClipFrame: Bool { kind == "clip-frame" }
    func base(highQuality: Bool) -> URL { highQuality ? hq : hs }
}

struct SkippedSlot: Equatable {
    let slot: Int
    let marker: String
}

struct UnsupportedStop: Equatable {
    let slot: Int
    let marker: String
    let remainingRecords: Int
}

struct DecodeFailure: Equatable {
    let entry: Int
    let frame: Int
    let message: String
}

enum SessionError: LocalizedError {
    case unreadable(String)
    case invalid(String)

    var errorDescription: String? {
        switch self {
        case .unreadable(let detail), .invalid(let detail): return detail
        }
    }
}

struct SessionManifest {
    static let schemaID = "palmclix-session/2"
    static let fileName = "manifest.json"

    let directory: URL
    let createdUTC: String?
    let source: String
    let modelID: String?
    let complete: Bool
    let error: String?
    let catalogRecords: Int
    let skippedSlots: [SkippedSlot]
    let unsupportedStop: UnsupportedStop?
    let entryCount: Int
    /// Gallery order (catalog order; clip frames in frame order).
    let photos: [PhotoRecord]
    let decodeFailures: [DecodeFailure]
    /// Photo records ignored because they were malformed or their files are missing.
    let droppedPhotos: [String]
    /// The unverified Recovery Lab stream kept in recovery/, if the probe saved one.
    let recoveryCandidate: URL?

    var createdDate: Date? {
        guard let text = createdUTC else { return nil }
        let parser = ISO8601DateFormatter()
        parser.formatOptions = [.withInternetDateTime]
        if let date = parser.date(from: text) { return date }
        parser.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return parser.date(from: text)
    }

    static func load(from directory: URL) throws -> SessionManifest {
        let url = directory.appendingPathComponent(fileName)
        let data: Data
        do {
            data = try Data(contentsOf: url)
        } catch {
            throw SessionError.unreadable("\(fileName) could not be read in \(directory.lastPathComponent): \(error.localizedDescription)")
        }
        guard let root = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            throw SessionError.invalid("\(fileName) in \(directory.lastPathComponent) is not valid JSON.")
        }
        guard (root["schema"] as? String) == schemaID else {
            throw SessionError.invalid("\(fileName) in \(directory.lastPathComponent) is not a \(schemaID) manifest.")
        }
        guard let rawPhotos = root["photos"] as? [Any] else {
            throw SessionError.invalid("\(fileName) in \(directory.lastPathComponent) has no photo list.")
        }

        let fm = FileManager.default
        var photos: [PhotoRecord] = []
        var dropped: [String] = []
        var seen = Set<String>()
        for (position, raw) in rawPhotos.enumerated() {
            guard let record = raw as? [String: Any],
                  let id = record["id"] as? String, !id.isEmpty, !seen.contains(id) else {
                dropped.append("#\(position + 1)")
                continue
            }
            let hq = resolve(record["hq"], in: directory)
            let hs = resolve(record["hs"], in: directory)
            let hqExists = hq.map { fm.fileExists(atPath: $0.path) } ?? false
            let hsExists = hs.map { fm.fileExists(atPath: $0.path) } ?? false
            guard hqExists || hsExists, let anyBase = hqExists ? hq : hs else {
                dropped.append(id)
                continue
            }
            seen.insert(id)
            photos.append(PhotoRecord(
                id: id,
                number: integer(record["number"]) ?? (position + 1),
                entry: integer(record["entry"]) ?? 0,
                frame: integer(record["frame"]) ?? 1,
                kind: record["kind"] as? String ?? "still",
                width: integer(record["width"]) ?? 0,
                height: integer(record["height"]) ?? 0,
                compressed: record["compressed"] as? Bool ?? false,
                hq: hqExists ? hq! : anyBase,
                hs: hsExists ? hs! : anyBase))
        }

        let skipped = (root["skipped_slots"] as? [Any] ?? []).compactMap { item -> SkippedSlot? in
            guard let slot = item as? [String: Any] else { return nil }
            return SkippedSlot(slot: integer(slot["slot"]) ?? 0, marker: slot["marker"] as? String ?? "?")
        }
        var stop: UnsupportedStop?
        if let raw = root["unsupported_stop"] as? [String: Any] {
            stop = UnsupportedStop(slot: integer(raw["slot"]) ?? 0,
                                   marker: raw["marker"] as? String ?? "?",
                                   remainingRecords: integer(raw["remaining_records"]) ?? 0)
        }
        let failures = (root["decode_failures"] as? [Any] ?? []).compactMap { item -> DecodeFailure? in
            guard let failure = item as? [String: Any] else { return nil }
            return DecodeFailure(entry: integer(failure["entry"]) ?? 0,
                                 frame: integer(failure["frame"]) ?? 0,
                                 message: failure["error"] as? String ?? "unknown error")
        }
        var candidate: URL?
        if let probe = root["recovery_probe"] as? [String: Any],
           let path = resolve(probe["candidate_path"], in: directory), fm.fileExists(atPath: path.path) {
            candidate = path
        }
        return SessionManifest(
            directory: directory,
            createdUTC: root["created_utc"] as? String,
            source: root["source"] as? String ?? "camera",
            modelID: root["model_id"] as? String,
            complete: root["complete"] as? Bool ?? false,
            error: root["error"] as? String,
            catalogRecords: integer(root["catalog_records"]) ?? 0,
            skippedSlots: skipped,
            unsupportedStop: stop,
            entryCount: (root["entries"] as? [Any])?.count ?? 0,
            photos: photos,
            decodeFailures: failures,
            droppedPhotos: dropped,
            recoveryCandidate: candidate)
    }

    /// Resolves a manifest-relative path, refusing anything that could leave the session folder.
    static func resolve(_ value: Any?, in directory: URL) -> URL? {
        guard let relative = value as? String, !relative.isEmpty, !relative.hasPrefix("/"), !relative.hasPrefix("~") else {
            return nil
        }
        let components = relative.split(separator: "/", omittingEmptySubsequences: true)
        guard !components.isEmpty, !components.contains(where: { $0 == ".." || $0 == "." }) else { return nil }
        return components.reduce(directory) { $0.appendingPathComponent(String($1)) }
    }

    static func integer(_ value: Any?) -> Int? {
        if let number = value as? NSNumber { return number.intValue }
        if let text = value as? String { return Int(text) }
        return nil
    }
}

// MARK: - Per-session app state (Sessions/<id>/app_state.json)

struct AppState: Equatable {
    static let fileName = "app_state.json"

    /// Photo ids already written by Save.
    var saved: Set<String> = []

    static func load(from directory: URL) -> AppState {
        guard let data = try? Data(contentsOf: directory.appendingPathComponent(fileName)),
              let root = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let list = root["saved"] as? [Any] else { return AppState() }
        return AppState(saved: Set(list.compactMap { $0 as? String }))
    }

    func write(to directory: URL) throws {
        let data = try JSONSerialization.data(withJSONObject: ["saved": saved.sorted()], options: [.prettyPrinted, .sortedKeys])
        try data.write(to: directory.appendingPathComponent(Self.fileName), options: .atomic)
    }

    func unsavedCount(of photos: [PhotoRecord]) -> Int {
        photos.reduce(0) { $0 + (saved.contains($1.id) ? 0 : 1) }
    }
}

// MARK: - The library (~/Library/Application Support/PalmClix)

struct SessionLibrary {
    static let currentSessionKey = "PalmClixCurrentSession"
    static let stagingSuffix = ".partial"

    let root: URL

    var sessionsFolder: URL { root.appendingPathComponent("Sessions", isDirectory: true) }
    /// Where a download's diagnostics go when it produced no session to keep them in.
    var failedDownloadLog: URL { root.appendingPathComponent("last_failed_download.log") }

    func folder(for id: String) -> URL { sessionsFolder.appendingPathComponent(id, isDirectory: true) }
    func stagingFolder(for id: String) -> URL { sessionsFolder.appendingPathComponent(id + Self.stagingSuffix, isDirectory: true) }

    /// `yyyy-MM-dd_HH-mm-ss_<6 hex>` in local time.
    static func makeSessionID(date: Date = Date()) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = .current
        formatter.dateFormat = "yyyy-MM-dd_HH-mm-ss"
        return formatter.string(from: date) + "_" + String(format: "%06x", UInt32.random(in: 0...0xFF_FFFF))
    }

    static func isValidSessionID(_ id: String) -> Bool {
        id.range(of: #"^[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}-[0-9]{2}_[0-9a-f]{6}$"#, options: .regularExpression) != nil
    }

    // MARK: Every folder of the library, not only the current session

    /// A staging folder changed this recently may belong to a download that is still
    /// running (in another copy of PalmClix), so it is left alone.
    static let stagingInUseInterval: TimeInterval = 3600

    /// The folders PalmClix created in Sessions/ (`<id>` and `<id>.partial`), oldest first.
    /// Nothing else in Sessions/ is ever touched.
    func managedFolders() -> [LibraryFolder] {
        guard let names = try? FileManager.default.contentsOfDirectory(atPath: sessionsFolder.path) else { return [] }
        return names.sorted().compactMap { name in
            let isStaging = name.hasSuffix(Self.stagingSuffix)
            let id = isStaging ? String(name.dropLast(Self.stagingSuffix.count)) : name
            let url = sessionsFolder.appendingPathComponent(name, isDirectory: true)
            guard Self.isValidSessionID(id), AppPaths.isDirectory(url) else { return nil }
            return LibraryFolder(url: url, id: id, isStaging: isStaging)
        }
    }

    /// The newest session (not a staging folder) whose manifest loads, other than `excluded`.
    func newestSession(excluding excluded: String? = nil) -> (id: String, manifest: SessionManifest)? {
        for folder in managedFolders().reversed() where !folder.isStaging && folder.id != excluded {
            if let manifest = try? SessionManifest.load(from: folder.url) { return (folder.id, manifest) }
        }
        return nil
    }

    /// The newest modification date of a folder or of anything inside it.
    static func lastModified(_ folder: URL) -> Date {
        let keys: [URLResourceKey] = [.contentModificationDateKey]
        var newest = (try? folder.resourceValues(forKeys: Set(keys)).contentModificationDate) ?? .distantPast
        let walker = FileManager.default.enumerator(at: folder, includingPropertiesForKeys: keys, options: [],
                                                    errorHandler: { _, _ in true })
        while let url = walker?.nextObject() as? URL {
            if let date = try? url.resourceValues(forKeys: Set(keys)).contentModificationDate, date > newest {
                newest = date
            }
        }
        return newest
    }

    /// What a new download would delete once it has produced its own session.
    /// `current` / `currentState` are the open session as the gallery shows it.
    func replacementPlan(currentID: String?, current: SessionManifest?, currentState: AppState,
                         now: Date = Date()) -> ReplacementPlan {
        var plan = ReplacementPlan()
        for folder in managedFolders() {
            if folder.isStaging && now.timeIntervalSince(Self.lastModified(folder.url)) < Self.stagingInUseInterval {
                continue
            }
            plan.folders.append(folder.url)
            let isCurrent = !folder.isStaging && folder.id == currentID && current != nil
            guard let manifest = isCurrent ? current : (try? SessionManifest.load(from: folder.url)) else {
                // A staging folder without a manifest is a download that never finished:
                // the failed-download path deletes those anyway (spec §3.6.4).
                if !folder.isStaging {
                    plan.unreadableFolders += 1
                    plan.revealable.append(folder.url)
                }
                continue
            }
            let unsaved = (isCurrent ? currentState : AppState.load(from: folder.url)).unsavedCount(of: manifest.photos)
            let undecoded = manifest.decodeFailures.count
            let recovery = manifest.recoveryCandidate == nil ? 0 : 1
            if isCurrent {
                plan.unsavedPhotos += unsaved
            } else if unsaved > 0 {
                plan.hiddenUnsavedPhotos += unsaved
                plan.hiddenUnsavedFolders += 1
            }
            plan.undecodedPhotos += undecoded
            plan.recoveryStreams += recovery
            if (!isCurrent && unsaved > 0) || undecoded > 0 || recovery > 0 { plan.revealable.append(folder.url) }
        }
        return plan
    }

    /// Deletes the folders a new download replaced (never `kept`); one log line per folder.
    func remove(_ folders: [URL], keeping kept: URL) -> [String] {
        let fm = FileManager.default
        var log: [String] = []
        for folder in folders where folder.standardizedFileURL.path != kept.standardizedFileURL.path {
            guard fm.fileExists(atPath: folder.path) else { continue }
            do {
                try fm.removeItem(at: folder)
                log.append("Removed the earlier session folder \(folder.lastPathComponent)")
            } catch {
                log.append("Could not remove \(folder.lastPathComponent): \(error.localizedDescription)")
            }
        }
        return log
    }
}

struct LibraryFolder: Equatable {
    let url: URL
    /// The session id (without `.partial`).
    let id: String
    /// A `<id>.partial` folder: a download that has not finished (or never will).
    let isStaging: Bool
}

/// What a new download deletes once it has produced its own session: the current
/// session and every other folder left in the library, such as a session the app
/// lost track of or a download interrupted by a crash.
struct ReplacementPlan: Equatable {
    var folders: [URL] = []
    /// Photos in the gallery that were never saved.
    var unsavedPhotos = 0
    /// Unsaved photos of earlier downloads that the gallery does not show, and how many folders hold them.
    var hiddenUnsavedPhotos = 0
    var hiddenUnsavedFolders = 0
    /// Photos that could not be decoded; their raw camera data is kept in the session.
    var undecodedPhotos = 0
    /// Unverified Recovery Lab streams.
    var recoveryStreams = 0
    /// Earlier download folders whose manifest cannot be read.
    var unreadableFolders = 0
    /// The folders that hold something the gallery does not show (for Show in Finder).
    var revealable: [URL] = []

    var hasHiddenData: Bool { hiddenUnsavedPhotos + undecodedPhotos + recoveryStreams + unreadableFolders > 0 }
    var needsConsent: Bool { unsavedPhotos > 0 || hasHiddenData }
}

/// The question asked before a download deletes anything not saved (spec §3.6.1).
enum ReplacePrompt {
    static let title = "Replace the photos in PalmClix?"

    static func message(for plan: ReplacementPlan, demo: Bool) -> String {
        var text = ""
        if plan.unsavedPhotos > 0 {
            text = "\(plan.unsavedPhotos) photo(s) downloaded earlier haven't been saved yet. Downloading again replaces them with "
                + (demo ? "the offline demo photos." : "the photos now on the camera.")
        }
        var hidden: [String] = []
        if plan.hiddenUnsavedPhotos > 0 {
            hidden.append(StatusText.count(plan.hiddenUnsavedPhotos, "unsaved photo")
                          + (plan.hiddenUnsavedFolders > 1 ? " from earlier downloads" : " from an earlier download"))
        }
        if plan.undecodedPhotos > 0 {
            hidden.append("the raw camera data of " + StatusText.count(plan.undecodedPhotos, "photo") + " that could not be decoded")
        }
        if plan.recoveryStreams > 0 {
            hidden.append(plan.recoveryStreams == 1 ? "an unverified Recovery Lab stream"
                                                    : "\(plan.recoveryStreams) unverified Recovery Lab streams")
        }
        if plan.unreadableFolders > 0 {
            hidden.append(StatusText.count(plan.unreadableFolders, "earlier download folder") + " that PalmClix cannot open")
        }
        if !hidden.isEmpty {
            let lead = text.isEmpty ? "Downloading again deletes " : "\n\nIt also deletes "
            text += lead + listing(hidden) + ", which PalmClix does not show. Click Show in Finder to keep a copy first."
        }
        return text
    }

    /// "a", "a and b", "a, b and c"
    static func listing(_ items: [String]) -> String {
        guard items.count > 1, let last = items.last else { return items.first ?? "" }
        return items.dropLast().joined(separator: ", ") + " and " + last
    }
}

// MARK: - Gallery pages and selection

enum GalleryMath {
    static let photosPerPage = 12

    static func pageCount(photoCount: Int) -> Int {
        photoCount <= 0 ? 0 : (photoCount + photosPerPage - 1) / photosPerPage
    }

    static func indices(onPage page: Int, photoCount: Int) -> Range<Int> {
        let start = max(0, page) * photosPerPage
        guard start < photoCount else { return start..<start }
        return start..<min(photoCount, start + photosPerPage)
    }

    static func isPageFullySelected(_ selection: Set<Int>, page: Int, photoCount: Int) -> Bool {
        let range = indices(onPage: page, photoCount: photoCount)
        return !range.isEmpty && range.allSatisfy { selection.contains($0) }
    }

    /// The SelectAll button: toggles the photos of the CURRENT page only.
    static func togglePage(_ selection: Set<Int>, page: Int, photoCount: Int) -> Set<Int> {
        let range = indices(onPage: page, photoCount: photoCount)
        guard !range.isEmpty else { return selection }
        if isPageFullySelected(selection, page: page, photoCount: photoCount) {
            return selection.subtracting(range)
        }
        return selection.union(range)
    }
}

// MARK: - Save names ("holiday001.bmp", "PalmClix 2026-11-28 001.png")

enum SaveNaming {
    private static let imageExtensions = [".png", ".jpg", ".jpeg", ".bmp"]

    /// The name typed in the Save dialog, trimmed, without an image extension the user may have added.
    static func baseName(fromPanelName name: String) -> String {
        var base = name.trimmingCharacters(in: .whitespacesAndNewlines)
        let lower = base.lowercased()
        if let suffix = imageExtensions.first(where: { lower.hasSuffix($0) && lower.count > $0.count }) {
            base = String(base.dropLast(suffix.count)).trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return base
    }

    /// "" when the name ends in a letter, otherwise a space.
    static func separator(after base: String) -> String {
        (base.last?.isLetter ?? false) ? "" : " "
    }

    static func fileName(base: String, number: Int, fileExtension: String) -> String {
        base + separator(after: base) + String(format: "%03d", number) + "." + fileExtension
    }

    static func defaultName(for date: Date) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = .current
        formatter.dateFormat = "yyyy-MM-dd"
        return "PalmClix " + formatter.string(from: date)
    }
}

// MARK: - 1.x settings clean-up

enum LegacyDefaults {
    /// 1.0 import settings, and the demo recording 1.1.0 asked for in an Open panel.
    static let removedKeys = ["PalmClixImportParent", "PalmClixLastImport", "PalmClixColorProfile", "PalmClixDemoCapture"]
    static let formatKey = "PalmClixFormat"

    /// Removes the 1.x keys; a 1.0 output format ("png"/"jpeg"; "both" → "png")
    /// becomes the initial Save format unless one is already set.
    static func migrate(_ defaults: UserDefaults) {
        for key in removedKeys { defaults.removeObject(forKey: key) }
        if defaults.object(forKey: formatKey) != nil {
            if defaults.string(forKey: SaveFormat.defaultsKey) == nil {
                let legacy = (defaults.string(forKey: formatKey) ?? "png").lowercased()
                defaults.set(legacy == "jpeg" ? SaveFormat.jpeg.rawValue : SaveFormat.png.rawValue,
                             forKey: SaveFormat.defaultsKey)
            }
            defaults.removeObject(forKey: formatKey)
        }
    }
}

// MARK: - Shared status-line wording

enum StatusText {
    static let ready = "Ready — connect PalmClix"
    static let emptyGallery = "Download →"

    static func count(_ n: Int, _ singular: String, _ plural: String? = nil) -> String {
        n == 1 ? "1 \(singular)" : "\(n) \(plural ?? singular + "s")"
    }

    /// The progress line while idle: how many photos are in the app and how many still need saving.
    static func gallery(photoCount: Int, unsaved: Int) -> String {
        guard photoCount > 0 else { return emptyGallery }
        let photos = count(photoCount, "photo")
        return unsaved == 0 ? "\(photos) • all saved" : "\(photos) • \(unsaved) not saved yet"
    }

    /// The visor line after a download finished: "Downloaded 7 photos, 1 skipped • 19 left on camera".
    static func downloadResult(photos: Int, skipped: Int, leftOnCamera: Int?, undecoded: Int) -> String {
        var status: String
        if photos > 0 {
            status = "Downloaded " + count(photos, "photo")
        } else {
            // Nothing arrived although the camera holds photos PalmClix could not read.
            status = leftOnCamera != nil || undecoded > 0 ? "No photos could be downloaded" : "No photos on the camera"
        }
        if skipped > 0 { status += ", \(skipped) skipped" }
        if let leftOnCamera { status += " • \(leftOnCamera) left on camera" }
        return status
    }
}
