import AppKit

/// Verification hooks (spec §3.10). None of them shows a window, activates the
/// app, touches USB, runs the backend, or writes UserDefaults / the library.
enum HiddenModes {
    static let lutSample = [-100, -50, -1, 0, 1, 37, 50, 100]

    /// `--dump-luts`: `{"b:c": [256 ints of T]}` for every b, c in `lutSample`.
    static func dumpLUTs() {
        var lines: [String] = []
        for b in lutSample {
            for c in lutSample {
                let table = ToneMath.table(brightness: b, contrast: c)
                lines.append("  \"\(b):\(c)\": [" + table.map { String($0) }.joined(separator: ", ") + "]")
            }
        }
        print("{\n" + lines.joined(separator: ",\n") + "\n}")
    }

    /// AppKit for off-screen drawing only: no Dock icon, no menu bar, never activated.
    static func prepareHeadlessAppKit() {
        _ = NSApplication.shared
        NSApp.setActivationPolicy(.prohibited)
    }

    struct RenderError: LocalizedError {
        let errorDescription: String?
    }

    /// Renders a view (and its subviews) to a PNG at `scale` × its point size.
    static func render(_ view: NSView, to url: URL, scale: CGFloat = 2) throws {
        view.layoutSubtreeIfNeeded()
        let size = view.bounds.size
        // sRGB, so colours such as the LCD's RGB(255,100,100) keep their values in the PNG.
        guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil,
                                         pixelsWide: Int((size.width * scale).rounded()),
                                         pixelsHigh: Int((size.height * scale).rounded()),
                                         bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                         colorSpaceName: .calibratedRGB, bytesPerRow: 0, bitsPerPixel: 0)?
                                         .retagging(with: .sRGB) else {
            throw RenderError(errorDescription: "cannot allocate a bitmap for \(url.lastPathComponent)")
        }
        rep.size = size
        view.cacheDisplay(in: view.bounds, to: rep)
        guard let png = rep.representation(using: .png, properties: [:]) else {
            throw RenderError(errorDescription: "cannot encode \(url.lastPathComponent)")
        }
        try png.write(to: url, options: .atomic)
    }

    /// Window/panel background behind a dialog's controls, as it looks on screen.
    final class BackdropView: NSView {
        override var isFlipped: Bool { true }
        override func draw(_ dirtyRect: NSRect) {
            NSColor.windowBackgroundColor.setFill()
            dirtyRect.fill()
        }
    }

    static func onBackdrop(_ view: NSView) -> NSView {
        let backdrop = BackdropView(frame: NSRect(origin: .zero, size: view.frame.size))
        backdrop.appearance = NSAppearance(named: .aqua)
        view.removeFromSuperview()
        view.frame.origin = .zero
        backdrop.addSubview(view)
        return backdrop
    }

    static func makeCanvas(store: PhotoStore) -> CameraCanvas {
        let canvas = CameraCanvas(frame: NSRect(origin: .zero, size: cameraSize))
        canvas.appearance = NSAppearance(named: .aqua)
        canvas.thumbnailProvider = { store.thumbnail(at: $0) }
        canvas.photoCount = store.photos.count
        canvas.clipFrames = Set(store.photos.indices.filter { store.photos[$0].isClipFrame })
        canvas.statusText = StatusText.ready
        canvas.progressText = StatusText.gallery(photoCount: store.photos.count, unsaved: store.unsavedCount)
        return canvas
    }

    /// `--render-snapshots <outdir> [--session <dir>]`
    static func renderSnapshots(outputDirectory: String, sessionDirectory: String?) -> Int32 {
        prepareHeadlessAppKit()
        let output = URL(fileURLWithPath: (outputDirectory as NSString).expandingTildeInPath, isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: output, withIntermediateDirectories: true)
        } catch {
            fputs("render-snapshots: cannot create \(output.path): \(error.localizedDescription)\n", stderr)
            return 1
        }

        // The given session, or (read-only) the current one from the library.
        var manifest: SessionManifest?
        if let sessionDirectory {
            do {
                manifest = try SessionManifest.load(from: URL(fileURLWithPath: (sessionDirectory as NSString).expandingTildeInPath,
                                                              isDirectory: true))
            } catch {
                fputs("render-snapshots: \(error.localizedDescription)\n", stderr)
                return 1
            }
        } else if let id = AppPaths.defaults.string(forKey: SessionLibrary.currentSessionKey),
                  SessionLibrary.isValidSessionID(id) {
            manifest = try? SessionManifest.load(from: SessionLibrary(root: AppPaths.libraryRoot).folder(for: id))
        }
        let store = PhotoStore()
        store.open(manifest, appState: manifest.map { AppState.load(from: $0.directory) } ?? AppState(), synchronously: true)
        let photos = store.photos
        let aqua = NSAppearance(named: .aqua)
        var rendered: [String] = []

        do {
            // main.png: page 1, photos 1 and 3 selected, photo 2 under the mouse.
            let main = makeCanvas(store: store)
            main.selected = Set([0, 2].filter { $0 < photos.count })
            main.hoveredPhoto = photos.count > 1 ? 1 : nil
            try render(main, to: output.appendingPathComponent("main.png"))
            rendered.append("main.png")

            // main_adjusted.png: brightness 40 / contrast 30 on the thumbnails.
            store.previewSettings = ToneSettings(brightness: 40, contrast: 30, highQuality: true)
            let adjusted = makeCanvas(store: store)
            adjusted.progressText = "Brightness 40 • Contrast 30 • High Quality"
            try render(adjusted, to: output.appendingPathComponent("main_adjusted.png"))
            rendered.append("main_adjusted.png")
            store.previewSettings = .neutral

            // main_empty.png: no photos.
            let empty = makeCanvas(store: PhotoStore())
            try render(empty, to: output.appendingPathComponent("main_empty.png"))
            rendered.append("main_empty.png")

            // image_process.png: brightness 25, contrast 10, High Quality.
            let dialog = ImageProcessDialog(settings: ToneSettings(brightness: 25, contrast: 10, highQuality: true))
            dialog.window.appearance = aqua
            print("image_process.png: window “\(dialog.window.title)”, client \(Int(dialog.content.frame.width))x\(Int(dialog.content.frame.height))")
            try render(onBackdrop(dialog.content), to: output.appendingPathComponent("image_process.png"))
            rendered.append("image_process.png")

            // save_accessory.png: as offered with photos 1 and 3 selected.
            let accessory = SaveAccessoryView(hasSelection: !main.selected.isEmpty, format: SaveFormat.load(from: AppPaths.defaults))
            accessory.appearance = aqua
            try render(onBackdrop(accessory), to: output.appendingPathComponent("save_accessory.png"))
            rendered.append("save_accessory.png")

            // closeup.png: photo 1 at 50 % in a window sized for 100 %.
            if !photos.isEmpty {
                let closeUp = CloseUpController()
                closeUp.window.appearance = aqua
                closeUp.photoCount = { photos.count }
                closeUp.imageProvider = { store.processedFullImage(at: $0) }
                closeUp.reload()
                closeUp.window.setContentSize(closeUp.photoView.frame.size)
                closeUp.scrollView.magnification = 0.5
                if let content = closeUp.window.contentView {
                    try render(content, to: output.appendingPathComponent("closeup.png"))
                    rendered.append("closeup.png")
                }
                print("closeup.png: “\(closeUp.window.title)” at \(Int((closeUp.scrollView.magnification * 100).rounded())) %")
            } else {
                print("closeup.png: skipped (no photos in the session)")
            }
        } catch {
            fputs("render-snapshots: \(error.localizedDescription)\n", stderr)
            return 1
        }
        let source = manifest.map { "\($0.directory.path) (\(StatusText.count(photos.count, "photo")))" } ?? "no session"
        print("Rendered \(rendered.joined(separator: ", ")) to \(output.path) from \(source)")
        return 0
    }
}
