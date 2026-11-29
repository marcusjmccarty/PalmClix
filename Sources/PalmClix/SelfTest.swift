import AppKit

final class TestLog {
    private(set) var passed = 0
    private(set) var failed = 0

    func check(_ condition: Bool, _ name: String, _ detail: @autoclosure () -> String = "") {
        if condition {
            passed += 1
            print("PASS  \(name)")
        } else {
            failed += 1
            let extra = detail()
            print("FAIL  \(name)" + (extra.isEmpty ? "" : " — \(extra)"))
        }
    }

    func info(_ text: String) { print("INFO  \(text)") }
}

/// `--self-test [--session DIR]`: built-in assertions (no XCTest without Xcode).
/// Self-contained: it synthesises its own session in the temporary folder, so
/// it also runs from a moved PalmClix.app. Never touches USB, the backend, the
/// real library, or UserDefaults other than the `$PALMCLIX_DEFAULTS_SUITE` test
/// suite (whose touched keys it restores).
enum SelfTest {
    static func run(sessionDirectory: String?) -> Int32 {
        HiddenModes.prepareHeadlessAppKit()
        let log = TestLog()
        let fm = FileManager.default
        let scratch = fm.temporaryDirectory.appendingPathComponent("PalmClix self-test \(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: scratch) }
        do {
            try fm.createDirectory(at: scratch, withIntermediateDirectories: true)
        } catch {
            print("FAIL  cannot create \(scratch.path): \(error.localizedDescription)")
            return 1
        }

        toneTables(log)
        saveNames(log)
        bmpEncoder(log)
        gallerySelection(log)
        backendEvents(log)
        sessionIDs(log)
        let synthetic = synthesizedSession(log, in: scratch)
        libraryHousekeeping(log, in: scratch)
        var fixtureStore: PhotoStore?
        if let sessionDirectory {
            fixtureStore = fixtureSession(log, URL(fileURLWithPath: (sessionDirectory as NSString).expandingTildeInPath, isDirectory: true))
        }
        exports(log, in: scratch)
        artwork(log)
        movedApp(log, in: scratch)
        toolTips(log)
        imageProcessDialog(log)
        settingsAndLegacyDefaults(log)
        performance(log, store: fixtureStore ?? synthetic)

        print("\(log.failed == 0 ? "SELF-TEST PASSED" : "SELF-TEST FAILED"): \(log.passed) passed, \(log.failed) failed")
        return log.failed == 0 ? 0 : 1
    }

    // MARK: Tone tables (spec §1.3)

    static func toneTables(_ log: TestLog) {
        let c100 = ToneMath.table(brightness: 0, contrast: 100)
        log.check(c100[63] == 0 && c100[64] == 0 && c100[100] == 72 && c100[191] == 254 && c100[192] == 255,
                  "LUT b=0 c=+100: T[63]=0 T[64]=0 T[100]=72 T[191]=254 T[192]=255",
                  "\(c100[63]) \(c100[64]) \(c100[100]) \(c100[191]) \(c100[192])")
        log.check(ToneMath.contrastGain(100) == 2.0, "contrast c=+100 → g = 2.0 exactly", "\(ToneMath.contrastGain(100))")
        let tiny = ToneMath.contrastGain(-100)
        log.check(tiny > 2.2e-8 && tiny < 2.3e-8, "contrast c=−100 → g ≈ 2.235e-8 (not 0)", "\(tiny)")
        log.check(ToneMath.table(brightness: 0, contrast: -100).allSatisfy { $0 == 128 }, "LUT c=−100: every entry 128")
        let b50 = ToneMath.table(brightness: 50, contrast: 0)
        log.check(b50[0] == 50 && b50[204] == 254 && b50[205] == 255, "LUT b=+50 c=0: T[0]=50 T[205]=255")
        let bMinus = ToneMath.table(brightness: -100, contrast: 0)
        log.check(bMinus[100] == 0 && bMinus[101] == 1 && bMinus[255] == 155, "LUT b=−100 c=0")
        log.check(ToneMath.table(brightness: 0, contrast: 0) == ToneMath.identity, "LUT 0/0 is the identity")
        log.check(ToneMath.contrastLUT(gain: 0).allSatisfy { $0 == 127 }, "contrast g == 0 → every entry 127")
        let cMinus50 = ToneMath.contrastLUT(-50)
        log.check(cMinus50[0] == 64 && cMinus50[100] == 114 && cMinus50[255] == 191, "LUT c=−50 (g=0.5, f=64)",
                  "\(cMinus50[0]) \(cMinus50[100]) \(cMinus50[255])")
        let c37 = ToneMath.contrastLUT(37)
        log.check(c37[33] == 0 && c37[34] == 0 && c37[35] == 1 && c37[200] == 227 && c37[221] == 255 && c37[222] == 255,
                  "LUT c=+37 (k=34)", "\(c37[33]) \(c37[34]) \(c37[35]) \(c37[200]) \(c37[221]) \(c37[222])")
        let lc = ToneMath.contrastLUT(100)
        let both = ToneMath.table(brightness: 50, contrast: 100)
        log.check(both[0] == lc[50] && both[50] == lc[100] && both[220] == lc[255], "brightness is applied before contrast")
        log.check(ToneMath.table(brightness: 500, contrast: -500) == ToneMath.table(brightness: 100, contrast: -100),
                  "out-of-range settings clamp to ±100")
        var monotonic = true
        for b in HiddenModes.lutSample {
            for c in HiddenModes.lutSample {
                let t = ToneMath.table(brightness: b, contrast: c)
                if zip(t, t.dropFirst()).contains(where: { $0 > $1 }) { monotonic = false }
            }
        }
        log.check(monotonic, "all 64 --dump-luts tables are non-decreasing")

        // Every byte value through every sample table: Accelerate look-up == the plain definition.
        var ramp = [UInt8](repeating: 255, count: 256 * 4)
        for value in 0..<256 {
            ramp[value * 4] = UInt8(value)
            ramp[value * 4 + 1] = UInt8(255 - value)
            ramp[value * 4 + 2] = UInt8((value * 7) & 255)
        }
        let image = RGBXImage(width: 64, height: 4, pixels: ramp, colorSpace: ImageOps.sRGB)
        var identical = true
        for b in HiddenModes.lutSample {
            for c in HiddenModes.lutSample {
                let table = ToneMath.table(brightness: b, contrast: c)
                if ImageOps.apply(table, to: image).pixels != ImageOps.applyPerByte(table, to: ramp) { identical = false }
            }
        }
        log.check(identical, "table applied to R,G,B only (X = 255), identical to the per-byte definition")
    }

    // MARK: Save names

    static func saveNames(_ log: TestLog) {
        let cases: [(String, Int, String, String)] = [
            ("holiday", 1, "bmp", "holiday001.bmp"),
            ("PalmClix 2026-11-28", 1, "png", "PalmClix 2026-11-28 001.png"),
            ("trip_", 12, "jpg", "trip_ 012.jpg"),
            ("Party 2", 7, "png", "Party 2 007.png"),
            ("Été", 3, "png", "Été003.png"),
            ("x", 1000, "png", "x1000.png")
        ]
        for (base, number, ext, expected) in cases {
            let name = SaveNaming.fileName(base: base, number: number, fileExtension: ext)
            log.check(name == expected, "save name \(expected)", name)
        }
        log.check(SaveNaming.separator(after: "abc") == "" && SaveNaming.separator(after: "abc1") == " "
                  && SaveNaming.separator(after: "abc)") == " " && SaveNaming.separator(after: "") == " ",
                  "separator: none after a letter, a space otherwise")
        log.check(SaveNaming.baseName(fromPanelName: "  holiday.PNG ") == "holiday", "typed .png is removed from the name")
        log.check(SaveNaming.baseName(fromPanelName: "PalmClix 2026-11-28") == "PalmClix 2026-11-28", "default name is kept")
        log.check(SaveNaming.baseName(fromPanelName: ".bmp") == ".bmp", "a bare extension is not emptied")
        var parts = DateComponents()
        parts.year = 2026; parts.month = 11; parts.day = 28; parts.hour = 21; parts.minute = 5
        let date = Calendar(identifier: .gregorian).date(from: parts) ?? Date()
        log.check(SaveNaming.defaultName(for: date) == "PalmClix 2026-11-28", "default Save name", SaveNaming.defaultName(for: date))
    }

    // MARK: BMP encoder

    static func bmpEncoder(_ log: TestLog) {
        let myDSCHeader: [UInt8] = [0x42, 0x4d, 0x36, 0x10, 0x0e, 0x00, 0, 0, 0, 0, 0x36, 0, 0, 0, 0x28, 0, 0, 0,
                                    0x80, 0x02, 0, 0, 0xe0, 0x01, 0, 0, 0x01, 0, 0x18, 0, 0, 0, 0, 0,
                                    0x00, 0x10, 0x0e, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
        for (width, height) in [(640, 480), (322, 240)] {
            let image = gradient(width: width, height: height)
            let data = [UInt8](ImageOps.encodeBMP(image))
            let row = (width * 3 + 3) & ~3
            let expected = 54 + row * height
            log.check(data.count == expected, "BMP \(width)x\(height) is \(expected) bytes", "got \(data.count)")
            guard data.count == expected else { continue }
            func u32(_ o: Int) -> Int { Int(data[o]) | Int(data[o + 1]) << 8 | Int(data[o + 2]) << 16 | Int(data[o + 3]) << 24 }
            func u16(_ o: Int) -> Int { Int(data[o]) | Int(data[o + 1]) << 8 }
            let header = data[0] == 0x42 && data[1] == 0x4d && u32(2) == expected && u32(6) == 0 && u32(10) == 54
                && u32(14) == 40 && u32(18) == width && u32(22) == height && u16(26) == 1 && u16(28) == 24
                && u32(30) == 0 && u32(34) == row * height && u32(38) == 0 && u32(42) == 0 && u32(46) == 0 && u32(50) == 0
            log.check(header, "BMP \(width)x\(height) header (BI_RGB, 24 bpp, bottom-up)")
            // File row 0 is the image's bottom row, pixels stored B, G, R.
            func source(_ x: Int, _ y: Int) -> (UInt8, UInt8, UInt8) {
                let o = (y * width + x) * 4
                return (image.pixels[o], image.pixels[o + 1], image.pixels[o + 2])
            }
            let bottomLeft = source(0, height - 1)
            let topRight = source(width - 1, 0)
            let lastPixel = 54 + (height - 1) * row + (width - 1) * 3
            log.check(data[54] == bottomLeft.2 && data[55] == bottomLeft.1 && data[56] == bottomLeft.0
                      && data[lastPixel] == topRight.2 && data[lastPixel + 1] == topRight.1 && data[lastPixel + 2] == topRight.0,
                      "BMP \(width)x\(height) pixel order (bottom-up BGR)")
            let padding = row - width * 3
            let zeroPadding = (0..<height).allSatisfy { y in (0..<padding).allSatisfy { data[54 + y * row + width * 3 + $0] == 0 } }
            log.check(zeroPadding, "BMP \(width)x\(height) row padding (\(padding) byte(s)) is zero")
            if width == 640 {
                log.check(Array(data.prefix(54)) == myDSCHeader, "BMP 640x480 header is byte-identical to MyDSC's")
            }
        }
    }

    // MARK: Gallery pages, SelectAll toggle, unsaved count

    static func gallerySelection(_ log: TestLog) {
        log.check([0, 1, 12, 13, 26].map { GalleryMath.pageCount(photoCount: $0) } == [0, 1, 1, 2, 3], "page count (12 per page)")
        var selection = GalleryMath.togglePage([], page: 0, photoCount: 26)
        log.check(selection == Set(0..<12), "SelectAll selects only the current page")
        selection = GalleryMath.togglePage(selection, page: 0, photoCount: 26)
        log.check(selection.isEmpty, "SelectAll on a fully selected page deselects it")
        selection = GalleryMath.togglePage([3, 20], page: 0, photoCount: 26)
        log.check(selection == Set(0..<12).union([20]), "partly selected page → whole page; other pages untouched")
        selection = GalleryMath.togglePage(selection, page: 2, photoCount: 26)
        log.check(selection == Set(0..<12).union([20, 24, 25]), "last (partial) page selects its 2 photos")
        selection = GalleryMath.togglePage(selection, page: 2, photoCount: 26)
        log.check(selection == Set(0..<12).union([20]), "last page toggles off without touching the others")
        log.check(GalleryMath.togglePage([1], page: 5, photoCount: 26) == [1] && GalleryMath.togglePage([], page: 0, photoCount: 0).isEmpty,
                  "SelectAll on an empty page does nothing")

        let records = (1...10).map { record(number: $0) }
        log.check(AppState().unsavedCount(of: records) == 10, "unsaved: nothing saved → 10")
        log.check(AppState(saved: ["P001", "P003"]).unsavedCount(of: records) == 8, "unsaved: P001, P003 saved → 8")
        log.check(AppState(saved: Set(records.map(\.id)).union(["P999"])).unsavedCount(of: records) == 0,
                  "unsaved: all saved (plus an unknown id) → 0")
        log.check(StatusText.gallery(photoCount: 10, unsaved: 8) == "10 photos • 8 not saved yet"
                  && StatusText.gallery(photoCount: 1, unsaved: 0) == "1 photo • all saved"
                  && StatusText.gallery(photoCount: 0, unsaved: 0) == StatusText.emptyGallery, "gallery status wording")
    }

    // MARK: Backend events → progress

    static func backendEvents(_ log: TestLog) {
        func fraction(_ json: String) -> Double? {
            BackendEvent.parse(BackendEvent.prefix + json).flatMap { ProgressModel.fraction(for: $0) }
        }
        func near(_ a: Double?, _ b: Double) -> Bool { a.map { abs($0 - b) < 1e-9 } ?? false }
        log.check(near(fraction(#"{"event":"metadata","model_id":"09 05 01 19"}"#), 0.03), "metadata → 0.03")
        log.check(near(fraction(#"{"event":"catalog","entries":10,"photos":10,"skipped_slots":1,"unsupported_stop":false,"total_bytes":3072000,"markers":["0x56"]}"#), 0.07),
                  "catalog → 0.07")
        log.check(near(fraction(#"{"event":"chunk","entry":5,"total_entries":10,"completed_bytes":1536000,"total_bytes":3072000}"#), 0.07 + 0.73 * 0.5),
                  "chunk half way → 0.435")
        log.check(near(fraction(#"{"event":"photo","index":5,"total":10,"id":"P005"}"#), 0.9), "photo 5/10 → 0.90")
        log.check(near(fraction(#"{"event":"done","photos":10,"entries":10,"output":"/x"}"#), 1.0), "done → 1.0")
        log.check(fraction(#"{"event":"stage","stage":"transfer"}"#) == nil, "stage leaves the bar alone")
        let warning = BackendEvent.parse(#"PALMCLIX_EVENT {"event":"warning","message":"slot 1 skipped"}"#)
        log.check(warning?.name == "warning" && warning?.string("message") == "slot 1 skipped", "warning event parsed")
        log.check(BackendEvent.parse("Reading catalog…") == nil && BackendEvent.parse("PALMCLIX_EVENT {broken") == nil
                  && BackendEvent.parse(#"PALMCLIX_EVENT {"no_event":1}"#) == nil, "non-event lines are diagnostics")
        var lines: [String] = []
        let pipe = Pipe()
        let text = "first\r\nPALMCLIX_EVENT {\"event\":\"done\"}\nlast without newline"
        pipe.fileHandleForWriting.write(text.data(using: .utf8)!)
        try? pipe.fileHandleForWriting.close()
        LineReader.readLines(from: pipe.fileHandleForReading.fileDescriptor) { lines.append($0) }
        log.check(lines == ["first", "PALMCLIX_EVENT {\"event\":\"done\"}", "last without newline"], "line reader splits output", "\(lines)")

        // The whole runner (pipes, reader threads, main-queue delivery, exit status) with /bin/sh as a stand-in helper.
        func runShell(_ script: String) -> (received: [(String, Bool)], exit: BackendExit?, linesAtExit: Int) {
            let runner = BackendProcess(executable: URL(fileURLWithPath: "/bin/sh"), arguments: ["-c", script], workingDirectory: nil)
            var received: [(String, Bool)] = []
            var ended: BackendExit?
            var linesAtExit = -1
            do {
                try runner.start(onLine: { line, fromStdout in received.append((line, fromStdout)) },
                                 onExit: { exit in ended = exit; linesAtExit = received.count })
                let deadline = Date(timeIntervalSinceNow: 10)
                while ended == nil && Date() < deadline {
                    RunLoop.main.run(mode: .default, before: Date(timeIntervalSinceNow: 0.02))
                }
            } catch {
                log.check(false, "backend runner starts", error.localizedDescription)
            }
            return (received, ended, linesAtExit)
        }
        let script = #"echo 'PALMCLIX_EVENT {"event":"metadata","model_id":"09 05 01 19"}'; echo diagnostics >&2; printf 'PALMCLIX_EVENT {"event":"done","photos":0}'; exit 3"#
        let run = runShell(script)
        let events = run.received.filter { $0.1 }.compactMap { BackendEvent.parse($0.0)?.name }
        log.check(run.exit == BackendExit(status: 3, crashed: false) && run.linesAtExit == 3 && events == ["metadata", "done"]
                  && run.received.contains { $0.0 == "diagnostics" && !$0.1 },
                  "backend runner: stdout events, stderr diagnostics, then the exit status",
                  "exit \(String(describing: run.exit)), \(run.received)")
        // A helper killed by a signal is a crash, not "exit code 9".
        let killed = runShell("echo 'Traceback: last words' >&2; kill -KILL $$")
        log.check(killed.exit == BackendExit(status: SIGKILL, crashed: true) && !killed.exit!.succeeded
                  && killed.exit!.description == "crashed (signal 9, SIGKILL)",
                  "backend runner: a signal death is reported as a crash", "\(String(describing: killed.exit))")
        let crash = BackendExit(status: SIGSEGV, crashed: true)
        log.check(crash.failureReason(errorEvent: nil, manifestError: nil, lastDiagnostic: "MemoryError")
                  == "The USB helper crashed (signal 11, SIGSEGV).\nMemoryError"
                  && BackendExit(status: 2, crashed: false).failureReason(errorEvent: nil, manifestError: nil, lastDiagnostic: nil)
                  == "The USB helper exited with code 2."
                  && crash.failureReason(errorEvent: nil, manifestError: "USB timeout", lastDiagnostic: "x") == "USB timeout"
                  && crash.failureReason(errorEvent: "Camera not found", manifestError: "USB timeout", lastDiagnostic: "x") == "Camera not found",
                  "failure text: error event, then manifest error, then how the helper ended + its last stderr line")
    }

    // MARK: Session ids

    static func sessionIDs(_ log: TestLog) {
        var parts = DateComponents()
        parts.year = 2026; parts.month = 11; parts.day = 28; parts.hour = 13; parts.minute = 5; parts.second = 9
        let date = Calendar(identifier: .gregorian).date(from: parts) ?? Date()
        let id = SessionLibrary.makeSessionID(date: date)
        log.check(SessionLibrary.isValidSessionID(id) && id.hasPrefix("2026-11-28_13-05-09_") && id.count == 26,
                  "session id yyyy-MM-dd_HH-mm-ss_<6 hex>", id)
        log.check(!SessionLibrary.isValidSessionID("../2026-11-28_13-05-09_abcdef")
                  && !SessionLibrary.isValidSessionID("2026-11-28_13-05-09_ABCDEF")
                  && !SessionLibrary.isValidSessionID("2026-11-28_13-05-09_abcdef.partial"), "malformed session ids are refused")
        let library = SessionLibrary(root: URL(fileURLWithPath: "/tmp/lib", isDirectory: true))
        log.check(library.stagingFolder(for: id).path == "/tmp/lib/Sessions/\(id).partial"
                  && library.folder(for: id).path == "/tmp/lib/Sessions/\(id)", "staging Sessions/<id>.partial → Sessions/<id>")
    }

    // MARK: A synthesised 13-photo session (2 pages, one clip frame)

    @discardableResult
    static func synthesizedSession(_ log: TestLog, in scratch: URL) -> PhotoStore {
        let fm = FileManager.default
        let session = scratch.appendingPathComponent("Sessions/2026-11-28_20-00-00_abc123", isDirectory: true)
        let photosFolder = session.appendingPathComponent("photos", isDirectory: true)
        let store = PhotoStore()
        do {
            try fm.createDirectory(at: photosFolder, withIntermediateDirectories: true)
            var photoRecords: [[String: Any]] = []
            for number in 1...13 {
                let id = String(format: "P%03d", number)
                let clip = number == 13
                let (width, height) = clip ? (32, 24) : (64, 48)
                let hq = gradient(width: width, height: height, seed: number)
                let hs = gradient(width: width, height: height, seed: number + 100)
                try ImageOps.encoded(hq, as: .png).write(to: photosFolder.appendingPathComponent("\(id)_hq.png"))
                try ImageOps.encoded(hs, as: .png).write(to: photosFolder.appendingPathComponent("\(id)_hs.png"))
                photoRecords.append(["id": id, "number": number, "entry": number, "frame": 1,
                                     "kind": clip ? "clip-frame" : "still", "width": width, "height": height,
                                     "compressed": false, "hq": "photos/\(id)_hq.png", "hs": "photos/\(id)_hs.png"])
            }
            photoRecords.append(["id": "P014", "hq": "photos/P014_hq.png", "hs": "photos/P014_hs.png"])   // files missing
            photoRecords.append(["id": "P015", "hq": "../escape.png", "hs": "/etc/hosts"])                 // outside the session
            let manifest: [String: Any] = [
                "schema": "palmclix-session/2", "app_version": "2.0.0", "created_utc": "2026-11-28T20:00:00+00:00",
                "source": "replay", "camera_usb_id": "2770:9120", "model_id": "09 05 01 19", "complete": true,
                "error": NSNull(), "catalog_records": 30,
                "skipped_slots": [["slot": 1, "marker": "0x01", "record_hex": "01 0a 80"]],
                "unsupported_stop": ["slot": 16, "marker": "0x5a", "remaining_records": 14],
                "entries": [], "photos": photoRecords,
                "decode_failures": [["entry": 14, "frame": 1, "error": "bad data"]], "recovery_probe": NSNull()
            ]
            try JSONSerialization.data(withJSONObject: manifest, options: .prettyPrinted)
                .write(to: session.appendingPathComponent("manifest.json"))

            let loaded = try SessionManifest.load(from: session)
            log.check(loaded.photos.count == 13 && loaded.photos.map(\.id) == (1...13).map { String(format: "P%03d", $0) },
                      "synthetic session: 13 photos in manifest order", "\(loaded.photos.map(\.id))")
            log.check(loaded.droppedPhotos == ["P014", "P015"], "records with missing or escaping files are ignored", "\(loaded.droppedPhotos)")
            log.check(loaded.photos[12].isClipFrame && !loaded.photos[0].isClipFrame, "clip-frame kind recognised")
            log.check(loaded.skippedSlots == [SkippedSlot(slot: 1, marker: "0x01")]
                      && loaded.unsupportedStop == UnsupportedStop(slot: 16, marker: "0x5a", remainingRecords: 14)
                      && loaded.decodeFailures.count == 1 && loaded.complete && loaded.error == nil,
                      "skipped_slots / unsupported_stop / decode_failures parsed")
            log.check(loaded.createdDate == Date(timeIntervalSince1970: 1_795_896_000), "created_utc parsed",
                      "\(String(describing: loaded.createdDate))")

            log.check(AppState.load(from: session).saved.isEmpty, "no app_state.json → nothing saved")
            store.open(loaded, appState: AppState.load(from: session), synchronously: true)
            log.check(store.unsavedCount == 13, "unsaved count 13 before saving")
            try store.markSaved(["P001", "P003"])
            let reread = AppState.load(from: session)
            log.check(reread.saved == ["P001", "P003"] && reread.unsavedCount(of: loaded.photos) == 11,
                      "app_state.json {\"saved\": [...]} round trip → 11 unsaved")
            log.check(store.thumbnailsLoaded == 13, "13 thumbnail bases decoded")
            let thumb = store.thumbnail(at: 0)
            log.check(thumb?.width == PhotoStore.thumbnailWidth && thumb?.height == PhotoStore.thumbnailHeight, "thumbnails are 138x100")
            let full = store.processedFullImage(at: 12)
            log.check(full?.width == 32 && full?.height == 24, "full-resolution clip frame 32x24")
            let base = store.fullBase(at: 0, highQuality: true)
            log.check(base?.pixels == gradient(width: 64, height: 48, seed: 1).pixels, "HQ base decodes bit-exact")
            let speed = store.fullBase(at: 0, highQuality: false)
            log.check(speed?.pixels == gradient(width: 64, height: 48, seed: 101).pixels, "HS base decodes bit-exact")

            for (contents, label) in [("{ not json", "corrupt manifest"), (#"{"schema":"palmclix-session/1","photos":[]}"#, "wrong schema")] {
                let bad = scratch.appendingPathComponent("bad-\(label.count)", isDirectory: true)
                try fm.createDirectory(at: bad, withIntermediateDirectories: true)
                try contents.write(to: bad.appendingPathComponent("manifest.json"), atomically: true, encoding: .utf8)
                log.check((try? SessionManifest.load(from: bad)) == nil, "\(label) → empty gallery")
            }
            log.check((try? SessionManifest.load(from: scratch.appendingPathComponent("missing"))) == nil, "missing session → empty gallery")
        } catch {
            log.check(false, "synthetic session", error.localizedDescription)
        }
        return store
    }

    // MARK: The whole library: what a new download replaces, the fallback at launch

    static func libraryHousekeeping(_ log: TestLog, in scratch: URL) {
        let fm = FileManager.default
        let library = SessionLibrary(root: scratch.appendingPathComponent("Library", isDirectory: true))
        func make(_ id: String, staging: Bool = false, photos: Int = 0, saved: Set<String> = [], failures: Int = 0,
                  recovery: Bool = false, manifest: String? = nil, withManifest: Bool = true) throws -> URL {
            let folder = staging ? library.stagingFolder(for: id) : library.folder(for: id)
            try fm.createDirectory(at: folder.appendingPathComponent("photos", isDirectory: true), withIntermediateDirectories: true)
            var records: [[String: Any]] = []
            for number in stride(from: 1, through: photos, by: 1) {
                let photo = String(format: "P%03d", number)
                try Data([0]).write(to: folder.appendingPathComponent("photos/\(photo)_hq.png"))
                records.append(["id": photo, "number": number, "hq": "photos/\(photo)_hq.png", "hs": "photos/\(photo)_hq.png"])
            }
            var probe: Any = NSNull()
            if recovery {
                try fm.createDirectory(at: folder.appendingPathComponent("recovery", isDirectory: true), withIntermediateDirectories: true)
                try Data([0]).write(to: folder.appendingPathComponent("recovery/EXPERIMENTAL_extra_stream.pgm"))
                probe = ["status": "unverified-candidate-saved", "candidate_path": "recovery/EXPERIMENTAL_extra_stream.pgm"]
            }
            let failed = (0..<failures).map { ["entry": 90 + $0, "frame": 1, "error": "bad data"] as [String: Any] }
            let body: [String: Any] = ["schema": "palmclix-session/2", "complete": true, "photos": records,
                                       "decode_failures": failed, "recovery_probe": probe]
            if withManifest {
                let data = try manifest.map { Data($0.utf8) } ?? JSONSerialization.data(withJSONObject: body)
                try data.write(to: folder.appendingPathComponent("manifest.json"))
            }
            if !saved.isEmpty { try AppState(saved: saved).write(to: folder) }
            return folder
        }
        /// A crash two days ago: nothing in the folder has changed since.
        func age(_ folder: URL) throws {
            let old: [FileAttributeKey: Any] = [.modificationDate: Date(timeIntervalSinceNow: -2 * 86_400)]
            let walker = fm.enumerator(at: folder, includingPropertiesForKeys: nil)
            while let item = walker?.nextObject() as? URL { try fm.setAttributes(old, ofItemAtPath: item.path) }
            try fm.setAttributes(old, ofItemAtPath: folder.path)
        }
        do {
            let currentID = "2026-11-27_10-00-00_aaaaaa"
            let current = try make(currentID, photos: 3, saved: ["P001"], failures: 1, recovery: true)
            let allSaved = try make("2026-11-26_09-00-00_bbbbbb", photos: 2, saved: ["P001", "P002"])
            let lost = try make("2026-11-25_08-00-00_cccccc", photos: 2)
            let unreadable = try make("2026-11-24_07-00-00_dddddd", manifest: "{ not json")
            let crashed = try make("2026-11-23_06-00-00_eeeeee", staging: true, withManifest: false)
            let crashedWithPhotos = try make("2026-11-22_05-00-00_abcdef", staging: true, photos: 2)
            let inUse = try make("2026-11-28_12-00-00_ffffff", staging: true, withManifest: false)
            let foreign = library.sessionsFolder.appendingPathComponent("My notes", isDirectory: true)
            try fm.createDirectory(at: foreign, withIntermediateDirectories: true)
            try Data().write(to: library.sessionsFolder.appendingPathComponent(".DS_Store"))
            try age(crashed)
            try age(crashedWithPhotos)

            log.check(library.managedFolders().map(\.url.lastPathComponent)
                      == [crashedWithPhotos, crashed, unreadable, lost, allSaved, current, inUse].map(\.lastPathComponent),
                      "library: only <id> and <id>.partial folders are PalmClix's", "\(library.managedFolders().map(\.id))")
            let manifest = try SessionManifest.load(from: current)
            log.check(manifest.recoveryCandidate?.lastPathComponent == "EXPERIMENTAL_extra_stream.pgm", "manifest: Recovery Lab candidate found")
            let plan = library.replacementPlan(currentID: currentID, current: manifest, currentState: AppState.load(from: current))
            log.check(plan.folders == [crashedWithPhotos, crashed, unreadable, lost, allSaved, current],
                      "replace: the current session and every left-over folder, except a staging folder in use and foreign files",
                      "\(plan.folders.map(\.lastPathComponent))")
            log.check(plan.unsavedPhotos == 2 && plan.hiddenUnsavedPhotos == 4 && plan.undecodedPhotos == 1
                      && plan.recoveryStreams == 1 && plan.unreadableFolders == 1 && plan.needsConsent && plan.hasHiddenData,
                      "replace: counts unsaved, hidden unsaved, undecodable, Recovery Lab and unreadable data", "\(plan)")
            log.check(plan.revealable == [crashedWithPhotos, unreadable, lost, current],
                      "replace: Show in Finder offers exactly the folders with data the gallery does not show",
                      "\(plan.revealable.map(\.lastPathComponent))")
            let text = ReplacePrompt.message(for: plan, demo: false)
            log.check(text == "2 photo(s) downloaded earlier haven't been saved yet. Downloading again replaces them with the photos now on the camera.\n\nIt also deletes 4 unsaved photos from earlier downloads, the raw camera data of 1 photo that could not be decoded, an unverified Recovery Lab stream and 1 earlier download folder that PalmClix cannot open, which PalmClix does not show. Click Show in Finder to keep a copy first.",
                      "replace question names everything it deletes", text)
            var plain = ReplacementPlan()
            plain.unsavedPhotos = 3
            log.check(ReplacePrompt.message(for: plain, demo: false)
                      == "3 photo(s) downloaded earlier haven't been saved yet. Downloading again replaces them with the photos now on the camera."
                      && ReplacePrompt.message(for: plain, demo: true)
                      == "3 photo(s) downloaded earlier haven't been saved yet. Downloading again replaces them with the offline demo photos."
                      && !plain.hasHiddenData && !ReplacementPlan().needsConsent,
                      "replace question: spec §3.6.1 wording; the demo names the demo photos")
            var undecodedOnly = ReplacementPlan()
            undecodedOnly.undecodedPhotos = 2
            log.check(undecodedOnly.needsConsent && ReplacePrompt.message(for: undecodedOnly, demo: false)
                      == "Downloading again deletes the raw camera data of 2 photos that could not be decoded, which PalmClix does not show. Click Show in Finder to keep a copy first.",
                      "replace question when every visible photo is saved but raw data would be lost")

            log.check(library.newestSession()?.id == currentID
                      && library.newestSession(excluding: currentID)?.id == "2026-11-26_09-00-00_bbbbbb",
                      "launch fallback: the newest session that opens (staging folders never)")

            let newSession = try make("2026-11-28_13-00-00_123456", photos: 1, saved: ["P001"])
            let removal = library.remove(plan.folders + [newSession], keeping: newSession)
            log.check(library.managedFolders().map(\.url) == [inUse, newSession] && fm.fileExists(atPath: foreign.path)
                      && removal.count == plan.folders.count && removal.allSatisfy { $0.hasPrefix("Removed") },
                      "adopting a download removes exactly the planned folders", removal.joined(separator: "; "))
            let quiet = library.replacementPlan(currentID: nil, current: nil, currentState: AppState())
            log.check(quiet.folders == [newSession] && !quiet.needsConsent,
                      "fully saved folders are replaced without a question")
        } catch {
            log.check(false, "library housekeeping", error.localizedDescription)
        }

        log.check(StatusText.downloadResult(photos: 0, skipped: 0, leftOnCamera: 19, undecoded: 0) == "No photos could be downloaded • 19 left on camera"
                  && StatusText.downloadResult(photos: 0, skipped: 0, leftOnCamera: nil, undecoded: 2) == "No photos could be downloaded"
                  && StatusText.downloadResult(photos: 0, skipped: 1, leftOnCamera: nil, undecoded: 0) == "No photos on the camera, 1 skipped"
                  && StatusText.downloadResult(photos: 7, skipped: 1, leftOnCamera: 19, undecoded: 0) == "Downloaded 7 photos, 1 skipped • 19 left on camera",
                  "download result wording")
    }

    // MARK: The fixture session given with --session

    static func fixtureSession(_ log: TestLog, _ directory: URL) -> PhotoStore? {
        let manifest: SessionManifest
        do {
            manifest = try SessionManifest.load(from: directory)
        } catch {
            log.check(false, "load fixture session \(directory.path)", error.localizedDescription)
            return nil
        }
        let photos = manifest.photos
        log.check(!photos.isEmpty && manifest.droppedPhotos.isEmpty, "fixture: \(photos.count) photos load, none dropped")
        log.check(photos.map(\.number) == Array(1...photos.count), "fixture: photos in gallery order")
        let clipFrames = photos.filter(\.isClipFrame)
        log.info("fixture: \(photos.count) photos, \(clipFrames.count) clip frame(s), \(manifest.skippedSlots.count) skipped slot(s), unsupported stop: \(manifest.unsupportedStop.map { "slot \($0.slot)" } ?? "none")")
        let store = PhotoStore()
        store.open(manifest, appState: AppState.load(from: directory), synchronously: true)
        log.check(store.thumbnailsLoaded == photos.count && store.loadErrors.isEmpty, "fixture: every base decodes",
                  store.loadErrors.joined(separator: "; "))
        log.check(store.unsavedCount == AppState.load(from: directory).unsavedCount(of: photos), "fixture: unsaved count")
        var sizesMatch = true
        for index in photos.indices {
            guard let base = store.fullBase(at: index, highQuality: true) else { sizesMatch = false; continue }
            if photos[index].width > 0 && (base.width != photos[index].width || base.height != photos[index].height) { sizesMatch = false }
        }
        log.check(sizesMatch, "fixture: decoded sizes match the manifest")
        if let clip = photos.firstIndex(where: \.isClipFrame) {
            log.info("fixture: photo \(clip + 1) is a \(photos[clip].width)x\(photos[clip].height) clip frame (AVI badge)")
        }
        // The two decode paths must agree byte for byte (no colour management on the bases).
        if let first = photos.first,
           let direct = try? ImageOps.decode(url: first.hq),
           let drawn = try? ImageOps.decode(url: first.hq, allowDirectCopy: false) {
            log.check(direct.pixels == drawn.pixels, "fixture: PNG bytes identical through ImageIO copy and CoreGraphics")
        } else {
            log.check(false, "fixture: decode \(photos.first?.hq.lastPathComponent ?? "first photo")")
        }
        return store
    }

    // MARK: Save / Transfer encoders

    static func exports(_ log: TestLog, in scratch: URL) {
        let fm = FileManager.default
        let folder = scratch.appendingPathComponent("Saved Photos", isDirectory: true)
        do {
            try fm.createDirectory(at: folder, withIntermediateDirectories: true)
            let base = gradient(width: 322, height: 240, seed: 7)
            let source = folder.appendingPathComponent("base.png")
            try ImageOps.encoded(base, as: .png).write(to: source)
            let table = ToneMath.table(brightness: 40, contrast: 30)
            let processed = ImageOps.apply(table, to: base)
            for (format, settingsTable, expected) in [(SaveFormat.png, ToneMath.identity, base), (.png, table, processed),
                                                      (.bmp, ToneMath.identity, base), (.bmp, table, processed)] {
                let target = folder.appendingPathComponent("out \(settingsTable == table ? "40-30" : "0-0").\(format.fileExtension)")
                try ExportRunner.write(ExportItem(photoID: "P001", source: source, fallbackSource: source, target: target),
                                       format: format, table: settingsTable)
                let back = try ImageOps.decode(url: target)
                log.check(back.pixels == expected.pixels, "\(format.rawValue.uppercased()) save at \(settingsTable == table ? "40/30" : "0/0") is bit-exact")
            }
            let jpeg = folder.appendingPathComponent("out.jpg")
            try ExportRunner.write(ExportItem(photoID: "P001", source: source, fallbackSource: source, target: jpeg),
                                   format: .jpeg, table: table)
            let decoded = try ImageOps.decode(url: jpeg)
            log.check(decoded.width == 322 && decoded.height == 240, "JPEG save decodes at 322x240")
            let missing = folder.appendingPathComponent("missing_hq.png")
            try ExportRunner.write(ExportItem(photoID: "P001", source: missing, fallbackSource: source,
                                              target: folder.appendingPathComponent("fallback.png")),
                                   format: .png, table: ToneMath.identity)
            log.check(fm.fileExists(atPath: folder.appendingPathComponent("fallback.png").path), "missing base falls back to the other quality")
        } catch {
            log.check(false, "Save encoders", error.localizedDescription)
        }
    }

    // MARK: Artwork and portability (resolved from the bundle, or the source folder in development)

    static func artwork(_ log: TestLog) {
        let missing = Artwork.shared.preload(artworkNames)
        log.check(missing.isEmpty, "all \(artworkNames.count) artwork images load", "missing: \(missing.joined(separator: ", "))")
        log.info("artwork folder: \(AppPaths.assetsFolder.path)")
        let main = Artwork.shared.image("MainShaped")
        log.check(main?.size == cameraSize, "MainShaped is 538x480")

        // Inside PalmClix.app everything must come from the bundle itself, never from the source folder.
        func canonical(_ url: URL) -> String { url.standardizedFileURL.resolvingSymlinksInPath().path }
        let resources = AppPaths.resourcesFolder.map(canonical)
        func embedded(_ url: URL) -> Bool { resources.map { canonical(url).hasPrefix($0 + "/") } ?? false }
        let insideApp = AppPaths.isInsideApp
        switch AppPaths.backendCommand([]) {
        case .success(let command):
            log.info("USB/photo helper: \(command.executable.path)" + (embedded(command.executable) ? " (embedded)" : " (development)"))
            if insideApp { log.check(embedded(command.executable), "the app uses its embedded USB/photo helper") }
        case .failure(let problem):
            log.info("USB/photo helper unavailable: \(problem.title)")
            if insideApp { log.check(false, "the app uses its embedded USB/photo helper", problem.title) }
        }
        let demo = AppPaths.demoCapture
        log.info("offline demo recording: \(demo?.path ?? "missing")")
        if insideApp {
            log.check(demo.map(embedded) == true && demo?.lastPathComponent == AppPaths.demoFileName,
                      "the offline demo recording (Demo/\(AppPaths.demoFileName)) is embedded")
            log.check(embedded(AppPaths.assetsFolder), "the artwork is embedded")
        }
    }

    // MARK: A PalmClix.app moved while open

    static func movedApp(_ log: TestLog, in scratch: URL) {
        let fm = FileManager.default
        let app = scratch.appendingPathComponent("Before/PalmClix.app", isDirectory: true)
        let resources = app.appendingPathComponent("Contents/Resources", isDirectory: true)
        let moved = scratch.appendingPathComponent("After Move/PalmClix copy.app", isDirectory: true)
        do {
            try fm.createDirectory(at: resources, withIntermediateDirectories: true)
            try Data("x".utf8).write(to: resources.appendingPathComponent("marker"))
            let tracked = TrackedFolder(resources)
            try fm.createDirectory(at: moved.deletingLastPathComponent(), withIntermediateDirectories: true)
            try fm.moveItem(at: app, to: moved)
            let found = tracked.current
            log.check(found.map { fm.fileExists(atPath: $0.appendingPathComponent("marker").path) } == true
                      && found?.path.hasSuffix("After Move/PalmClix copy.app/Contents/Resources") == true,
                      "an app moved while open still finds its Resources folder", found?.path ?? "nil")
            try fm.removeItem(at: moved)
            log.check(tracked.current == nil, "an app deleted while open reports its files as gone")
        } catch {
            log.check(false, "moved-app tracking", error.localizedDescription)
        }
        log.info("resources folder now: \(AppPaths.resourcesFolder?.path ?? "missing")" + (AppPaths.isInsideApp ? " (PalmClix.app)" : ""))
    }

    // MARK: Button tooltips (spec §1.4)

    static func toolTips(_ log: TestLog) {
        let canvas = CameraCanvas(frame: NSRect(origin: .zero, size: cameraSize))
        let window = NSWindow(contentRect: canvas.bounds, styleMask: [.borderless], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = canvas
        let tips = canvas.trackingAreas.filter { $0.owner !== canvas }
        // AppKit calls updateTrackingAreas by itself when the geometry changes; it is also called directly.
        window.setContentSize(NSSize(width: cameraSize.width, height: cameraSize.height + 1))
        window.setContentSize(cameraSize)
        RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.05))
        canvas.updateTrackingAreas()
        canvas.updateTrackingAreas()
        let after = canvas.trackingAreas
        let survived = tips.allSatisfy { tip in after.contains { $0 === tip } }
        let own = after.filter { $0.owner === canvas }.count
        log.check(tips.count == artworkButtons.count && survived && own == 1,
                  "tooltips: all \(artworkButtons.count) button tooltips survive updateTrackingAreas (one hover area)",
                  "\(tips.count) tooltip areas, survived: \(survived), hover areas: \(own)")
        let texts = artworkButtons.map {
            canvas.view(canvas, stringForToolTip: 0, point: NSPoint(x: $0.rect.midX, y: $0.rect.midY), userData: nil)
        }
        log.check(texts == artworkButtons.map { artworkToolTips[$0.name] ?? "?" }, "tooltips: original wording + Mac shortcut", "\(texts)")
        window.contentView = nil
    }

    // MARK: Image Process dialog

    static func imageProcessDialog(_ log: TestLog) {
        let dialog = ImageProcessDialog(settings: ToneSettings(brightness: 25, contrast: 10, highQuality: true))
        typealias L = ImageProcessDialog.Layout
        log.check(dialog.window.title == "ImageProcess" && dialog.content.frame.size == NSSize(width: 340, height: 276)
                  && dialog.content.isFlipped, "dialog: \"ImageProcess\", flipped 340x276 client area")
        let frames: [(NSView, NSRect)] = [
            (dialog.groupBox, L.groupBox), (dialog.brightnessLabel, L.brightnessLabel), (dialog.brightnessValue, L.brightnessValue),
            (dialog.brightnessSlider, L.brightnessSlider), (dialog.contrastLabel, L.contrastLabel), (dialog.contrastValue, L.contrastValue),
            (dialog.contrastSlider, L.contrastSlider), (dialog.qualityBox, L.qualityBox), (dialog.highQualityRadio, L.highQualityRadio),
            (dialog.highSpeedRadio, L.highSpeedRadio), (dialog.defaultButton, L.defaultButton), (dialog.okButton, L.okButton)
        ]
        log.check(frames.allSatisfy { $0.0.frame == $0.1 && $0.0.superview === dialog.content }, "dialog: controls at the spec §1.2 rectangles")
        log.check(dialog.groupBox.title == "ImageProcess" && dialog.qualityBox.titlePosition == .noTitle, "dialog: titled group box + untitled inner box")
        let sliders: [NSSlider] = [dialog.brightnessSlider, dialog.contrastSlider]
        let slidersOK = sliders.allSatisfy { (slider: NSSlider) -> Bool in
            let range = slider.minValue == -100.0 && slider.maxValue == 100.0
            return range && slider.numberOfTickMarks == 0 && slider.isContinuous
        }
        log.check(slidersOK, "dialog: sliders −100…+100, continuous, no tick marks")
        let screen = NSRect(x: 0, y: 0, width: 1440, height: 900), size = NSSize(width: 340, height: 304)
        let right = ImageProcessDialog.origin(for: size, beside: NSRect(x: 451, y: 316, width: 538, height: 480), in: screen)
        let left = ImageProcessDialog.origin(for: size, beside: NSRect(x: 890, y: 316, width: 538, height: 480), in: screen)
        let centred = ImageProcessDialog.origin(for: size, beside: NSRect(x: 0, y: 0, width: 538, height: 480),
                                                in: NSRect(x: 0, y: 0, width: 600, height: 500))
        log.check(right.x == 997 && left.x == 542 && centred == NSPoint(x: 99, y: 88),
                  "dialog: opens beside the camera window (right, else left, else centred)", "\(right) \(left) \(centred)")
        log.check(dialog.brightnessValue.stringValue == "25" && dialog.contrastValue.stringValue == "10"
                  && dialog.highQualityRadio.state == .on && dialog.highSpeedRadio.state == .off, "dialog: shows 25 / 10 / High Quality")
        log.check(dialog.okButton.keyEquivalent == "\r" && dialog.okButton.title == "OK" && dialog.defaultButton.title == "Default",
                  "dialog: OK is the default button")
        let widest = ("-100" as NSString).size(withAttributes: [.font: ImageProcessDialog.readoutFont]).width
        log.check(widest + 4 <= L.brightnessValue.width, "dialog: \"-100\" fits the 30 px readout", "\(widest) pt")

        var previews: [ToneSettings] = []
        dialog.onPreview = { previews.append($0) }
        dialog.brightnessSlider.integerValue = -37
        _ = dialog.brightnessSlider.sendAction(dialog.brightnessSlider.action, to: dialog.brightnessSlider.target)
        dialog.highSpeedRadio.performClick(nil)
        log.check(previews.last == ToneSettings(brightness: -37, contrast: 10, highQuality: false)
                  && dialog.brightnessValue.stringValue == "-37" && dialog.highQualityRadio.state == .off,
                  "dialog: slider and radio preview live", "\(previews)")
        dialog.defaultButton.performClick(nil)
        log.check(previews.last == .neutral && dialog.brightnessValue.stringValue == "0" && dialog.contrastValue.stringValue == "0"
                  && dialog.highQualityRadio.state == .on, "dialog: Default → 0 / 0 / High Quality (preview only)")
    }

    // MARK: Settings and 1.x defaults clean-up (only in the $PALMCLIX_DEFAULTS_SUITE test suite)

    static func settingsAndLegacyDefaults(_ log: TestLog) {
        guard let suite = ProcessInfo.processInfo.environment["PALMCLIX_DEFAULTS_SUITE"], !suite.isEmpty,
              let defaults = UserDefaults(suiteName: suite) else {
            log.info("defaults checks skipped (set PALMCLIX_DEFAULTS_SUITE to a test suite to run them)")
            return
        }
        let keys = LegacyDefaults.removedKeys + [LegacyDefaults.formatKey, SaveFormat.defaultsKey,
                                                ToneSettings.brightnessKey, ToneSettings.contrastKey, ToneSettings.qualityKey]
        let previous = keys.map { defaults.object(forKey: $0) }
        defer {
            for (key, value) in zip(keys, previous) {
                if let value { defaults.set(value, forKey: key) } else { defaults.removeObject(forKey: key) }
            }
        }
        for key in keys { defaults.removeObject(forKey: key) }
        log.check(ToneSettings.load(from: defaults) == .neutral, "settings default to 0 / 0 / High Quality")
        let chosen = ToneSettings(brightness: 25, contrast: -10, highQuality: false)
        chosen.save(to: defaults)
        log.check(ToneSettings.load(from: defaults) == chosen && defaults.integer(forKey: ToneSettings.qualityKey) == 0,
                  "settings round trip (PalmClixQuality 0 = High Speed)")

        defaults.set("/Users/someone/Desktop", forKey: "PalmClixImportParent")
        defaults.set("/old/import", forKey: "PalmClixLastImport")
        defaults.set("legacy", forKey: "PalmClixColorProfile")
        defaults.set("/old/capture.pcap", forKey: "PalmClixDemoCapture")
        defaults.set("both", forKey: LegacyDefaults.formatKey)
        LegacyDefaults.migrate(defaults)
        log.check(LegacyDefaults.removedKeys.contains("PalmClixDemoCapture")
                  && LegacyDefaults.removedKeys.allSatisfy { defaults.object(forKey: $0) == nil } && defaults.object(forKey: LegacyDefaults.formatKey) == nil,
                  "1.x keys removed (1.0 import settings, 1.1.0 PalmClixDemoCapture)")
        log.check(defaults.string(forKey: SaveFormat.defaultsKey) == "png", "1.0 format \"both\" → Save format png")
        defaults.removeObject(forKey: SaveFormat.defaultsKey)
        defaults.set("jpeg", forKey: LegacyDefaults.formatKey)
        LegacyDefaults.migrate(defaults)
        log.check(SaveFormat.load(from: defaults) == .jpeg, "1.0 format \"jpeg\" → Save format jpeg")
        defaults.set("bmp", forKey: SaveFormat.defaultsKey)
        defaults.set("png", forKey: LegacyDefaults.formatKey)
        LegacyDefaults.migrate(defaults)
        log.check(SaveFormat.load(from: defaults) == .bmp && defaults.object(forKey: LegacyDefaults.formatKey) == nil,
                  "an existing Save format wins over the 1.0 one")
    }

    // MARK: Slider-drag cost (release build)

    /// On a CI runner (environment variable CI set, as on GitHub Actions) the timings
    /// below are only reported: shared virtual machines are too noisy for limits.
    static var timingsAreInformational: Bool {
        let value = (ProcessInfo.processInfo.environment["CI"] ?? "").lowercased()
        return !value.isEmpty && value != "0" && value != "false"
    }

    static func checkTiming(_ log: TestLog, _ condition: Bool, _ name: String, _ detail: String) {
        if timingsAreInformational {
            log.info("\(name): \(detail) (\(condition ? "within" : "over") the limit; not enforced on CI)")
        } else {
            log.check(condition, name, detail)
        }
    }

    /// Reports what one slider step costs. The bounds are deliberately loose
    /// (they only catch a pathological regression, not a busy machine).
    static func performance(_ log: TestLog, store: PhotoStore) {
        let visible = Array(0..<min(12, store.photos.count))
        guard !visible.isEmpty else { return }
        // One slider step = the tone table applied to the 12 visible 138×100 thumbnail bases.
        let bases = (0..<12).map { gradient(width: PhotoStore.thumbnailWidth, height: PhotoStore.thumbnailHeight, seed: $0) }
        let steps = 200
        var start = DispatchTime.now().uptimeNanoseconds
        for step in 0..<steps {
            let table = ToneMath.table(brightness: step % 201 - 100, contrast: (step * 7) % 201 - 100)
            for base in bases { _ = ImageOps.cgImage(ImageOps.apply(table, to: base)) }
        }
        let perStep = Double(DispatchTime.now().uptimeNanoseconds - start) / Double(steps) / 1_000_000
        log.info(String(format: "slider step, 12 thumbnails re-processed: %.3f ms", perStep))
        checkTiming(log, perStep < 16.7, "12 thumbnails re-process within one 60 Hz frame", String(format: "%.3f ms", perStep))

        let canvas = HiddenModes.makeCanvas(store: store)
        func retinaRep(_ rect: NSRect) -> NSBitmapImageRep? {
            let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(rect.width * 2), pixelsHigh: Int(rect.height * 2),
                                       bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                       colorSpaceName: .calibratedRGB, bytesPerRow: 0, bitsPerPixel: 0)
            rep?.size = rect.size
            return rep
        }
        func timeFrames(_ rect: NSRect, changing: Bool) -> Double {
            guard let rep = retinaRep(rect) else { return .infinity }
            let frames = 40
            let begin = DispatchTime.now().uptimeNanoseconds
            for frame in 0..<frames {
                if changing { store.previewSettings = ToneSettings(brightness: frame * 5 - 100, contrast: 30, highQuality: true) }
                canvas.cacheDisplay(in: rect, to: rep)
            }
            return Double(DispatchTime.now().uptimeNanoseconds - begin) / Double(frames) / 1_000_000
        }
        let whole = timeFrames(canvas.bounds, changing: false)
        let gallery = timeFrames(CameraCanvas.galleryRect, changing: true)
        log.info(String(format: "Retina redraw of the whole camera window: %.2f ms; of the photo area with new settings (%d photos): %.2f ms",
                        whole, visible.count, gallery))
        checkTiming(log, gallery < 33, "slider-drag redraw (photo area, re-process + draw) keeps up with the slider",
                    String(format: "%.2f ms", gallery))

        if let index = visible.first, store.fullBase(at: index, highQuality: true) != nil {
            start = DispatchTime.now().uptimeNanoseconds
            for step in 0..<20 {
                store.previewSettings = ToneSettings(brightness: step, contrast: 30, highQuality: true)
                _ = store.processedFullImage(at: index)
            }
            let full = Double(DispatchTime.now().uptimeNanoseconds - start) / 20 / 1_000_000
            log.info(String(format: "Close-Up re-process of photo %d (%dx%d): %.2f ms", index + 1,
                            store.photos[index].width, store.photos[index].height, full))
        }
        store.previewSettings = .neutral
    }

    // MARK: Helpers

    static func gradient(width: Int, height: Int, seed: Int = 0) -> RGBXImage {
        var pixels = [UInt8](repeating: 255, count: width * height * 4)
        for y in 0..<height {
            for x in 0..<width {
                let o = (y * width + x) * 4
                pixels[o] = UInt8((x * 3 + seed) & 255)
                pixels[o + 1] = UInt8((y * 5 + seed * 7) & 255)
                pixels[o + 2] = UInt8((x + y + seed * 13) & 255)
            }
        }
        return RGBXImage(width: width, height: height, pixels: pixels, colorSpace: ImageOps.sRGB)
    }

    static func record(number: Int) -> PhotoRecord {
        let url = URL(fileURLWithPath: "/nonexistent/P\(number).png")
        return PhotoRecord(id: String(format: "P%03d", number), number: number, entry: number, frame: 1, kind: "still",
                           width: 640, height: 480, compressed: false, hq: url, hs: url)
    }
}
