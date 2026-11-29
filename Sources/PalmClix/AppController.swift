import AppKit

/// The PalmClix application: the shaped camera window, the macOS menu bar,
/// downloads into the app's own library, and Save / Transfer / Image Process.
/// USB is handled by the external Python/libusb helper; this UI never sends
/// camera commands itself.
final class AppController: NSObject, NSApplicationDelegate, NSMenuItemValidation {
    static let version = "2.0.0"
    static let lastSavedFolderKey = "PalmClixLastSavedFolder"
    static let saveDirectoryKey = "PalmClixSaveDirectory"

    private enum Activity { case download, saving, transfer, usbCheck }

    private struct DownloadRun {
        let id: String
        let staging: URL
        let demo: Bool
        /// The library folders this download replaces once it has a session (spec §3.6.3).
        let replaces: [URL]
        var warnings: [String] = []
        var lastError: String?
        /// The helper's last stderr line (e.g. the end of a Python traceback).
        var lastDiagnostic: String?
        var recoveryCandidate = false
    }

    private var window: ShapedWindow!
    private var canvas: CameraCanvas!
    private let store = PhotoStore()
    private let defaults = AppPaths.defaults
    private let library = SessionLibrary(root: AppPaths.libraryRoot)
    private var settings = ToneSettings.neutral
    private var currentSessionID: String?
    private var activity: Activity? { didSet { canvas?.busy = activity != nil } }
    private var backend: BackendProcess?
    private var download: DownloadRun?
    /// Advanced forensic read: OFF by default and consumed by the next LIVE download only.
    private var probeNextLiveImport = false
    private var logLines: [String] = []
    private var closeUpController: CloseUpController?
    private var lastSavedFolder: URL?

    private var isBusy: Bool { activity != nil }
    private var isModal: Bool { NSApp.modalWindow != nil }
    private var pageCount: Int { GalleryMath.pageCount(photoCount: store.photos.count) }
    private var galleryLine: String { StatusText.gallery(photoCount: store.photos.count, unsaved: store.unsavedCount) }

    // MARK: - Life cycle

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Keep the Edit menu to PalmClix's own items (volatile registration domain only).
        UserDefaults.standard.register(defaults: ["NSDisabledDictationMenuItem": true,
                                                  "NSDisabledCharacterPaletteMenuItem": true])
        NSWindow.allowsAutomaticWindowTabbing = false
        LegacyDefaults.migrate(defaults)
        settings = ToneSettings.load(from: defaults)
        store.previewSettings = settings
        if let path = defaults.string(forKey: Self.lastSavedFolderKey) {
            lastSavedFolder = URL(fileURLWithPath: path, isDirectory: true)
        }

        canvas = CameraCanvas(frame: NSRect(origin: .zero, size: cameraSize))
        canvas.onButton = { [weak self] in self?.handle($0) }
        canvas.onOpenPhoto = { [weak self] in self?.openCloseUp(at: $0) }
        canvas.thumbnailProvider = { [weak self] in self?.store.thumbnail(at: $0) }
        store.onThumbnailsChanged = { [weak self] in self?.canvas.invalidatePhotos() }

        window = ShapedWindow(contentRect: canvas.bounds, styleMask: [.borderless, .miniaturizable],
                              backing: .buffered, defer: false)
        window.title = "PalmClix"
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = true
        window.isReleasedWhenClosed = false
        window.contentView = canvas
        installMenus()
        appendLog("PalmClix for Mac \(Self.version) · library \(library.root.path)")
        // All artwork in memory now: the window keeps drawing if the app is moved while open.
        let missingArtwork = Artwork.shared.preload(artworkNames)
        if !missingArtwork.isEmpty {
            appendLog("Artwork missing in \(AppPaths.assetsFolder.path): " + missingArtwork.joined(separator: ", "))
        }
        loadCurrentSession()
        window.center()
        window.makeKeyAndOrderFront(nil)
        window.invalidateShadow()
        NSApp.activate(ignoringOtherApps: true)
        if missingArtwork.contains("Main") && missingArtwork.contains("MainShaped") {
            alert("PalmClix is incomplete",
                  "The camera artwork was not found in \(AppPaths.assetsFolder.path). Download or build PalmClix.app again.")
        }
        checkUSB(announce: false)
    }

    /// The camera window has no close box (Exit quits), so closing the Photo
    /// Close-Up must never end the app, whatever state the camera window is in.
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
        return true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        switch activity {
        case .download?:
            alert("Transfer in progress", "Let the camera transfer finish before quitting. Abrupt interruption may leave the camera in an unknown state.")
            return .terminateCancel
        case .saving?, .transfer?:
            alert("Saving in progress", "Wait until PalmClix has finished writing the photos, then quit.")
            return .terminateCancel
        case .usbCheck?, nil:
            return .terminateNow
        }
    }

    // MARK: - Session in the app

    private func loadCurrentSession() {
        var unusable: String?
        if let id = defaults.string(forKey: SessionLibrary.currentSessionKey) {
            if !SessionLibrary.isValidSessionID(id) {
                appendLog("Ignoring malformed current-session id \(id)")
            } else {
                do {
                    openSession(id, try SessionManifest.load(from: library.folder(for: id)))
                    return
                } catch {
                    // Not adopted as current: a later download asks before it deletes this folder.
                    appendLog("Could not open session \(id): \(error.localizedDescription)")
                    unusable = id
                }
            }
        }
        // No usable current session, e.g. the Mac stopped before the newest download
        // was recorded as current: show the newest session left in the library.
        if let newest = library.newestSession(excluding: unusable) {
            defaults.set(newest.id, forKey: SessionLibrary.currentSessionKey)
            openSession(newest.id, newest.manifest)
            appendLog("Opened the newest session in the library instead")
            return
        }
        showSession(nil)
    }

    private func openSession(_ id: String, _ manifest: SessionManifest) {
        currentSessionID = id
        showSession(manifest)
        appendLog("Opened session \(id): \(StatusText.count(manifest.photos.count, "photo")), \(store.unsavedCount) not saved")
        if !manifest.droppedPhotos.isEmpty {
            appendLog("Ignored photo records with missing files: " + manifest.droppedPhotos.joined(separator: ", "))
        }
        let others = library.managedFolders().filter { $0.id != id || $0.isStaging }.count
        if others > 0 {
            appendLog("The library also holds \(StatusText.count(others, "other session folder"))")
        }
    }

    /// Shows a session's photos: page 1, nothing selected.
    private func showSession(_ manifest: SessionManifest?) {
        closeUpController?.close()
        store.open(manifest, appState: manifest.map { AppState.load(from: $0.directory) } ?? AppState())
        canvas.photoCount = store.photos.count
        canvas.clipFrames = Set(store.photos.indices.filter { store.photos[$0].isClipFrame })
        canvas.selected = []
        canvas.page = 0
        canvas.progressText = galleryLine
    }

    // MARK: - Menu bar

    private func item(_ title: String, _ action: Selector, _ key: String = "",
                      _ modifiers: NSEvent.ModifierFlags = [.command], target: AnyObject? = nil) -> NSMenuItem {
        let menuItem = NSMenuItem(title: title, action: action, keyEquivalent: key)
        menuItem.keyEquivalentModifierMask = modifiers
        menuItem.target = target ?? self
        return menuItem
    }

    /// An item sent to the first responder (text fields in panels, otherwise this controller).
    private func responderItem(_ title: String, _ action: Selector, _ key: String,
                               _ modifiers: NSEvent.ModifierFlags = [.command]) -> NSMenuItem {
        let menuItem = NSMenuItem(title: title, action: action, keyEquivalent: key)
        menuItem.keyEquivalentModifierMask = modifiers
        return menuItem
    }

    @discardableResult
    private func addMenu(_ title: String, to bar: NSMenu, _ items: [NSMenuItem]) -> NSMenu {
        let holder = NSMenuItem()
        bar.addItem(holder)
        let menu = NSMenu(title: title)
        items.forEach { menu.addItem($0) }
        holder.submenu = menu
        return menu
    }

    private func installMenus() {
        let bar = NSMenu()
        addMenu("PalmClix", to: bar, [
            item("About PalmClix", #selector(aboutAction(_:))),
            .separator(),
            item("Hide PalmClix", #selector(NSApplication.hide(_:)), "h", target: NSApp),
            item("Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h", [.command, .option], target: NSApp),
            item("Show All", #selector(NSApplication.unhideAllApplications(_:)), target: NSApp),
            .separator(),
            item("Quit PalmClix", #selector(quitAction(_:)), "q")
        ])
        addMenu("File", to: bar, [
            item("Download Photos", #selector(downloadAction(_:)), "d"),
            item("Download Offline Demo", #selector(downloadDemoAction(_:)), "d", [.command, .shift]),
            .separator(),
            item("Save Photos…", #selector(saveAction(_:)), "s"),
            item("Transfer to Preview", #selector(transferAction(_:)), "t"),
            .separator(),
            item("Show Last Saved Folder", #selector(showLastSavedAction(_:)), "r", [.command, .shift])
        ])
        addMenu("Edit", to: bar, [
            // Standard text editing for the Save dialog's name field.
            responderItem("Cut", #selector(NSText.cut(_:)), "x"),
            responderItem("Copy", #selector(NSText.copy(_:)), "c"),
            responderItem("Paste", #selector(NSText.paste(_:)), "v"),
            .separator(),
            // selectAll: selects text in a text field, otherwise every photo.
            responderItem("Select All Photos", #selector(NSText.selectAll(_:)), "a"),
            item("Select Page", #selector(selectPageAction(_:)), "a", [.command, .option]),
            item("Deselect All", #selector(deselectAllAction(_:)), "a", [.command, .shift]),
            .separator(),
            item("Edit Image…", #selector(editImageAction(_:)), "e"),
            item("Photo Close-Up", #selector(closeUpAction(_:)), "y"),
            .separator(),
            item("Copy Diagnostics", #selector(copyDiagnosticsAction(_:)), "c", [.command, .option])
        ])
        addMenu("View", to: bar, [
            item("Zoom In", #selector(zoomInAction(_:)), "="),
            item("Zoom Out", #selector(zoomOutAction(_:)), "-"),
            item("Actual Size", #selector(actualSizeAction(_:)), "0"),
            .separator(),
            item("Show Diagnostics Log", #selector(showLogAction(_:)), "l", [.command, .option])
        ])
        addMenu("Go", to: bar, [
            item("Previous Page", #selector(previousPageAction(_:)), "["),
            item("Next Page", #selector(nextPageAction(_:)), "]"),
            .separator(),
            item("First Page", #selector(firstPageAction(_:)), "[", [.command, .option]),
            item("Last Page", #selector(lastPageAction(_:)), "]", [.command, .option])
        ])
        addMenu("Camera", to: bar, [
            item("Check Camera Connection", #selector(checkCameraAction(_:)), "k"),
            item("Verify USB Access…", #selector(verifyUSBAction(_:))),
            .separator(),
            item("Recovery Lab: Experimental Extra Frame…", #selector(recoveryLabAction(_:)))
        ])
        let windowMenu = addMenu("Window", to: bar, [
            item("Minimize", #selector(minimizeAction(_:)), "m"),
            item("Center on Screen", #selector(centerAction(_:)))
        ])
        NSApp.mainMenu = bar
        NSApp.windowsMenu = windowMenu
    }

    func validateMenuItem(_ menuItem: NSMenuItem) -> Bool {
        guard let action = menuItem.action else { return false }
        let hasPhotos = !store.photos.isEmpty
        switch action {
        case #selector(copyDiagnosticsAction(_:)), #selector(showLogAction(_:)):
            return !logLines.isEmpty && !isModal
        case #selector(downloadAction(_:)), #selector(downloadDemoAction(_:)),
             #selector(verifyUSBAction(_:)), #selector(recoveryLabAction(_:)), #selector(editImageAction(_:)):
            return !isModal && !isBusy
        case #selector(saveAction(_:)), #selector(transferAction(_:)), #selector(NSText.selectAll(_:)):
            return !isModal && !isBusy && hasPhotos
        case #selector(selectPageAction(_:)):
            let full = GalleryMath.isPageFullySelected(canvas.selected, page: canvas.page, photoCount: store.photos.count)
            menuItem.title = full ? "Deselect Page" : "Select Page"
            return !isModal && !isBusy && hasPhotos
        case #selector(deselectAllAction(_:)):
            return !isModal && !isBusy && !canvas.selected.isEmpty
        case #selector(closeUpAction(_:)):
            return !isModal && hasPhotos
        case #selector(zoomInAction(_:)), #selector(zoomOutAction(_:)), #selector(actualSizeAction(_:)):
            return !isModal && closeUpController?.isVisible == true
        case #selector(previousPageAction(_:)), #selector(firstPageAction(_:)):
            return !isModal && !isBusy && canvas.page > 0
        case #selector(nextPageAction(_:)), #selector(lastPageAction(_:)):
            return !isModal && !isBusy && canvas.page < pageCount - 1
        case #selector(showLastSavedAction(_:)):
            return !isModal && lastSavedFolder != nil
        default:
            return !isModal
        }
    }

    /// Works during a transfer too (the About artwork button, like every other one, waits).
    @objc private func aboutAction(_ sender: Any?) { showAbout() }
    @objc private func quitAction(_ sender: Any?) { NSApp.terminate(nil) }
    @objc private func downloadAction(_ sender: Any?) { handle("Download") }
    @objc private func downloadDemoAction(_ sender: Any?) { startDownload(demo: true) }
    @objc private func saveAction(_ sender: Any?) { handle("Save") }
    @objc private func transferAction(_ sender: Any?) { handle("Twain") }
    @objc private func showLastSavedAction(_ sender: Any?) { revealLastSavedFolder() }
    @objc func selectAll(_ sender: Any?) {
        guard !isBusy, !isModal else { return }
        canvas.selected = Set(store.photos.indices)
    }
    @objc private func selectPageAction(_ sender: Any?) { handle("SelectAll") }
    @objc private func deselectAllAction(_ sender: Any?) {
        guard !isBusy, !isModal else { return }
        canvas.selected = []
    }
    @objc private func editImageAction(_ sender: Any?) { handle("ImageAdjust") }
    @objc private func closeUpAction(_ sender: Any?) {
        guard !store.photos.isEmpty, !isModal else { return }
        let firstOnPage = GalleryMath.indices(onPage: canvas.page, photoCount: store.photos.count).first ?? 0
        openCloseUp(at: canvas.selected.min() ?? firstOnPage)
    }
    @objc private func zoomInAction(_ sender: Any?) { closeUpController?.zoomIn() }
    @objc private func zoomOutAction(_ sender: Any?) { closeUpController?.zoomOut() }
    @objc private func actualSizeAction(_ sender: Any?) { closeUpController?.actualSize() }
    @objc private func previousPageAction(_ sender: Any?) { handle("PreviousPage") }
    @objc private func nextPageAction(_ sender: Any?) { handle("NextPage") }
    @objc private func firstPageAction(_ sender: Any?) { if !isBusy { canvas.page = 0 } }
    @objc private func lastPageAction(_ sender: Any?) { if !isBusy { canvas.page = max(0, pageCount - 1) } }
    @objc private func checkCameraAction(_ sender: Any?) { checkUSB(announce: true) }
    @objc private func verifyUSBAction(_ sender: Any?) { verifyUSBAccess() }
    @objc private func recoveryLabAction(_ sender: Any?) { offerRecoveryProbe() }
    @objc private func minimizeAction(_ sender: Any?) {
        if let closeUp = closeUpController, closeUp.window.isKeyWindow {
            closeUp.window.miniaturize(nil)
        } else {
            handle("Minimize")
        }
    }
    @objc private func centerAction(_ sender: Any?) { window.center() }

    @objc private func copyDiagnosticsAction(_ sender: Any?) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(logLines.joined(separator: "\n"), forType: .string)
        if !isBusy { canvas.progressText = "Diagnostics copied to clipboard" }
    }

    @objc private func showLogAction(_ sender: Any?) {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("PalmClix Diagnostics.log")
        do {
            try (logLines.joined(separator: "\n") + "\n").write(to: url, atomically: true, encoding: .utf8)
            NSWorkspace.shared.open(url)
        } catch {
            alert("Could not show log", error.localizedDescription)
        }
    }

    // MARK: - Artwork buttons

    private func handle(_ name: String) {
        if isBusy && name != "Minimize" { return }
        if isModal { return }
        switch name {
        case "Exit":
            NSApp.terminate(nil)
        case "Minimize":
            window.miniaturize(nil)
            // Some macOS versions ignore miniaturize on frameless windows;
            // fall back to hiding the app so the button always does something.
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { [weak self] in
                guard let self = self, !self.window.isMiniaturized, self.window.isVisible else { return }
                NSApp.hide(nil)
            }
        case "About":
            showAbout()
        case "Download":
            startDownload(demo: false)
        case "Save":
            showSavePanel()
        case "Twain":
            transferToPreview()
        case "SelectAll":
            canvas.selected = GalleryMath.togglePage(canvas.selected, page: canvas.page, photoCount: store.photos.count)
        case "ImageAdjust":
            editImage()
        case "PreviousPage":
            canvas.page = max(0, canvas.page - 1)
        case "NextPage":
            canvas.page = min(max(0, pageCount - 1), canvas.page + 1)
        default:
            break
        }
    }

    private func showAbout() {
        let paragraph = NSMutableParagraphStyle()
        paragraph.alignment = .center
        let text = """
            The PalmClix keychain camera software (2002), revived for macOS.
            Download ⌘D · Save ⌘S · Edit Image ⌘E · Transfer to Preview ⌘T
            Downloaded photos stay in PalmClix until a new download replaces them.

            Compressed photos are decoded with a port of libgphoto2's SQ905 \
            decoder (© 2003 Theodore Kilgore, LGPL-2.1-or-later).
            USB access uses libusb (© 2001 Johannes Erdfelt and other libusb \
            authors, LGPL-2.1-or-later).
            Notices and licence texts: NOTICE.md and LICENSES in \
            PalmClix.app/Contents/Resources.
            """
        let credits = NSAttributedString(string: text, attributes: [
            .font: NSFont.systemFont(ofSize: NSFont.smallSystemFontSize),
            .foregroundColor: NSColor.labelColor,
            .paragraphStyle: paragraph
        ])
        NSApp.orderFrontStandardAboutPanel(options: [
            .applicationName: "PalmClix",
            .applicationVersion: Self.version,
            .version: "",
            .credits: credits
        ])
    }

    // MARK: - Image Process

    private func editImage() {
        let dialog = ImageProcessDialog(settings: settings)
        dialog.onPreview = { [weak self] in self?.preview($0) }
        if let chosen = dialog.runModal(over: window) {
            settings = chosen
            settings.save(to: defaults)
            canvas.progressText = "Brightness \(chosen.brightness) • Contrast \(chosen.contrast) • \(chosen.qualityName)"
            appendLog("Image Process: brightness \(chosen.brightness), contrast \(chosen.contrast), \(chosen.qualityName)")
        }
        preview(settings)
        store.commitQuality(highQuality: settings.highQuality)
    }

    /// Live preview on the thumbnails and an open Photo Close-Up.
    private func preview(_ preview: ToneSettings) {
        store.previewSettings = preview
        canvas.invalidatePhotos()
        if let closeUp = closeUpController, closeUp.isOpen { closeUp.reload() }
    }

    // MARK: - Photo Close-Up

    private func closeUp() -> CloseUpController {
        if let existing = closeUpController { return existing }
        let controller = CloseUpController()
        controller.photoCount = { [weak self] in self?.store.photos.count ?? 0 }
        controller.imageProvider = { [weak self] in self?.store.processedFullImage(at: $0) }
        closeUpController = controller
        return controller
    }

    private func openCloseUp(at index: Int) {
        guard store.photos.indices.contains(index), !isModal else { return }
        closeUp().show(index: index)
    }

    // MARK: - Download (stays inside the app until Save)

    private func startDownload(demo: Bool) {
        guard !isBusy, !isModal else { return }
        // Everything this download will replace, including what the gallery cannot show
        // (raw data of undecodable photos, Recovery Lab streams, folders the app lost track of).
        let plan = library.replacementPlan(currentID: currentSessionID, current: store.session, currentState: store.appState)
        if plan.needsConsent {
            let question = NSAlert()
            question.messageText = ReplacePrompt.title
            question.informativeText = ReplacePrompt.message(for: plan, demo: demo)
            question.addButton(withTitle: "Download")
            question.addButton(withTitle: "Cancel")
            if plan.hasHiddenData { question.addButton(withTitle: "Show in Finder") }
            switch question.runModal() {
            case .alertFirstButtonReturn:
                break
            case .alertThirdButtonReturn:
                NSWorkspace.shared.activateFileViewerSelecting(plan.revealable)
                return
            default:
                return
            }
        }

        var arguments: [String]
        if demo {
            switch AppPaths.demoRecording() {
            case .success(let capture): arguments = ["--simulate", capture.path]
            case .failure(let problem):
                alert(problem.title, problem.detail)
                return
            }
        } else {
            arguments = ["--download", "auto", "--i-accept-experimental-usb"]
        }
        let fm = FileManager.default
        var id = SessionLibrary.makeSessionID()
        while fm.fileExists(atPath: library.folder(for: id).path) || fm.fileExists(atPath: library.stagingFolder(for: id).path) {
            id = SessionLibrary.makeSessionID()
        }
        let staging = library.stagingFolder(for: id)
        arguments += ["--json-progress", "--output", staging.path]
        // Consumed only once this live download has really started (below).
        let probe = !demo && probeNextLiveImport
        if probe { arguments += ["--probe-extra-frame", "--i-accept-experimental-probe"] }

        let command: (executable: URL, arguments: [String])
        switch AppPaths.backendCommand(arguments) {
        case .success(let resolved): command = resolved
        case .failure(let problem):
            alert(problem.title, problem.detail)
            return
        }
        do {
            try fm.createDirectory(at: library.sessionsFolder, withIntermediateDirectories: true)
        } catch {
            alert("PalmClix library unavailable", "\(library.sessionsFolder.path)\n\n\(error.localizedDescription)")
            return
        }

        logLines = []
        appendLog("PalmClix for Mac \(Self.version) · " + (demo ? "offline replay" : "live camera download"))
        if probe { appendLog("EXPERIMENTAL RECOVERY PROBE ENABLED for this download only.") }
        let process = BackendProcess(executable: command.executable, arguments: command.arguments,
                                     workingDirectory: library.sessionsFolder)
        appendLog("Command: " + process.commandLine)
        download = DownloadRun(id: id, staging: staging, demo: demo, replaces: plan.folders)
        activity = .download
        canvas.fraction = 0
        canvas.statusText = demo ? "Offline recording replay…" : "Reading PalmClix…"
        canvas.progressText = "Starting transfer…"
        do {
            try process.start(onLine: { [weak self] line, fromStdout in
                self?.handleBackendLine(line, fromStdout: fromStdout)
            }, onExit: { [weak self] exit in
                self?.finishDownload(exit: exit)
            })
            backend = process
            if probe { probeNextLiveImport = false }   // never retained beyond this one live download
        } catch {
            activity = nil
            download = nil
            try? fm.removeItem(at: staging)
            canvas.statusText = "Cannot run the USB helper"
            canvas.progressText = probe ? "Recovery probe still armed for the next live download" : galleryLine
            appendLog("Backend launch failed: " + error.localizedDescription)
            alert("Failed to start the USB helper", error.localizedDescription)
        }
    }

    private func handleBackendLine(_ line: String, fromStdout: Bool) {
        if fromStdout, let event = BackendEvent.parse(line) {
            handleEvent(event)
            return
        }
        let text = line.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        appendLog(text)
        // Skip the bundled helper's own "[PYI-…] Failed to execute script" trailer.
        if !fromStdout, !text.hasPrefix("[PYI-") { download?.lastDiagnostic = text }
    }

    private func handleEvent(_ event: BackendEvent) {
        guard download != nil else { return }
        if let fraction = ProgressModel.fraction(for: event) { canvas.fraction = fraction }
        switch event.name {
        case "metadata":
            let model = event.string("model_id") ?? "unknown"
            canvas.statusText = "Camera model identified"
            canvas.progressText = "Model ID: \(model)"
            appendLog("Model ID: \(model)")
        case "catalog":
            let entries = event.int("entries") ?? 0
            let photos = event.int("photos") ?? 0
            let skipped = event.int("skipped_slots") ?? 0
            let stopped = event.bool("unsupported_stop") ?? false
            var status = "Camera: " + StatusText.count(photos, "photo")
            if skipped > 0 { status += " • \(skipped) skipped" }
            if stopped { status += " • some left on camera" }
            canvas.statusText = status
            canvas.progressText = entries == 0 ? "No supported photos on the camera"
                                               : "Reading \(StatusText.count(entries, "item"))…"
            let markers = (event.payload["markers"] as? [Any])?.compactMap { $0 as? String }.joined(separator: " ") ?? ""
            appendLog("Catalog: \(entries) entries, \(photos) photos, \(skipped) skipped slot(s)"
                      + (stopped ? ", stopped at an unsupported entry" : "")
                      + ", \(event.int("total_bytes") ?? 0) bytes" + (markers.isEmpty ? "" : ", markers \(markers)"))
        case "stage":
            let stage = event.string("stage") ?? ""
            if stage == "decode" {
                canvas.progressText = "Decoding photos…"
                appendLog("USB transfer complete; decoding photos…")
            } else {
                appendLog("Starting USB transfer…")
            }
        case "chunk":
            canvas.progressText = "Receiving photo \(event.int("entry") ?? 0)/\(event.int("total_entries") ?? 0)"
        case "transfer":
            appendLog("Received item \(event.int("index") ?? 0) of \(event.int("total") ?? 0)")
        case "photo":
            canvas.progressText = "Decoding photo \(event.int("index") ?? 0)/\(event.int("total") ?? 0)"
        case "warning":
            let message = event.string("message") ?? "(no details)"
            download?.warnings.append(message)
            appendLog("Warning: " + message)
        case "recovery":
            let state = event.string("status") ?? "unknown"
            if state == "unverified-candidate-saved" { download?.recoveryCandidate = true }
            appendLog("RECOVERY LAB: \(state) · unverified, not part of the normal gallery")
        case "done":
            canvas.progressText = "Download complete"
            appendLog("Done: \(event.int("photos") ?? 0) photo(s) from \(event.int("entries") ?? 0) entr(ies)")
        case "error":
            let message = event.string("message") ?? "Unknown error"
            download?.lastError = message
            canvas.statusText = download?.demo == true ? "Replay error" : "USB error"
            canvas.progressText = message
            appendLog("Error: " + message)
        default:
            appendLog("Event \(event.name)")
        }
    }

    private func finishDownload(exit: BackendExit) {
        backend = nil
        guard let run = download else {
            activity = nil
            return
        }
        download = nil
        activity = nil
        appendLog("USB helper \(exit.description)")
        let staged = try? SessionManifest.load(from: run.staging)
        let failure = exit.failureReason(errorEvent: run.lastError, manifestError: staged?.error,
                                         lastDiagnostic: run.lastDiagnostic)

        if exit.succeeded, staged != nil {
            guard let manifest = adoptStagedSession(run) else { return }
            reportSuccess(manifest, run)
        } else if !exit.succeeded, let staged, !staged.photos.isEmpty {
            guard let manifest = adoptStagedSession(run) else { return }
            let received = manifest.photos.count
            canvas.statusText = "Transfer interrupted — \(StatusText.count(received, "photo")) received"
            canvas.progressText = galleryLine
            appendLog("INTERRUPTED: " + failure)
            writeLog(to: manifest.directory.appendingPathComponent("app_session.log"))
            alert("Transfer interrupted — \(received) photo(s) received",
                  failure + "\n\nThe photos received before the interruption are in PalmClix now. Unplug and reconnect the camera before trying again.")
        } else {
            let reason = exit.succeeded && run.lastError == nil
                ? "The USB helper finished without writing a readable session manifest."
                : failure
            if FileManager.default.fileExists(atPath: run.staging.path) {
                do { try FileManager.default.removeItem(at: run.staging) } catch {
                    appendLog("Could not remove \(run.staging.path): \(error.localizedDescription)")
                }
            }
            canvas.statusText = "Transfer failed — previous photos kept"
            canvas.progressText = galleryLine
            canvas.fraction = 0
            appendLog("FAILED: " + reason)
            writeLog(to: library.failedDownloadLog)
            alert("PalmClix transfer failed",
                  reason + "\n\nThe photos already in PalmClix are unchanged. Avoid repeated attempts after unexpected USB failures.")
        }
    }

    /// Renames `<id>.partial` to `<id>`, makes it current, deletes what it replaces and shows it.
    private func adoptStagedSession(_ run: DownloadRun) -> SessionManifest? {
        let fm = FileManager.default
        let final = library.folder(for: run.id)
        do {
            try fm.moveItem(at: run.staging, to: final)
        } catch {
            appendLog("Could not store the session: \(error.localizedDescription)")
            canvas.statusText = "Could not store the downloaded photos"
            canvas.progressText = galleryLine
            alert("Could not store the downloaded photos",
                  "\(error.localizedDescription)\n\nThe received files remain in \(run.staging.path).")
            return nil
        }
        defaults.set(run.id, forKey: SessionLibrary.currentSessionKey)
        currentSessionID = run.id
        // The previous session and any other folder left in the library, as assessed
        // (and, where anything was unsaved, agreed to) when this download started.
        library.remove(run.replaces, keeping: final).forEach(appendLog)
        do {
            let manifest = try SessionManifest.load(from: final)
            showSession(manifest)
            return manifest
        } catch {
            appendLog("Could not open the new session: \(error.localizedDescription)")
            showSession(nil)
            writeLog(to: final.appendingPathComponent("app_session.log"))
            alert("Could not open the downloaded photos", error.localizedDescription)
            return nil
        }
    }

    private func reportSuccess(_ manifest: SessionManifest, _ run: DownloadRun) {
        let count = manifest.photos.count
        canvas.statusText = StatusText.downloadResult(photos: count, skipped: manifest.skippedSlots.count,
                                                      leftOnCamera: manifest.unsupportedStop?.remainingRecords,
                                                      undecoded: manifest.decodeFailures.count)
        canvas.fraction = 1
        canvas.progressText = run.warnings.isEmpty ? galleryLine
                                                   : galleryLine + " • " + StatusText.count(run.warnings.count, "warning")
        appendLog("Complete: \(StatusText.count(count, "photo")) in session \(run.id)")
        writeLog(to: manifest.directory.appendingPathComponent("app_session.log"))

        // Warnings are summarised once: skipped slots only in the status line,
        // anything that left photos behind also in one alert.
        var problems: [String] = []
        if let stop = manifest.unsupportedStop {
            problems.append("\(StatusText.count(stop.remainingRecords, "catalog entry", "catalog entries")) from slot \(stop.slot) on use a picture mode (marker \(stop.marker)) that PalmClix for Mac cannot read yet, so they were left on the camera. Use the original Windows software for those.")
        }
        if !manifest.decodeFailures.isEmpty {
            problems.append("\(StatusText.count(manifest.decodeFailures.count, "photo")) could not be decoded and are not shown.")
        }
        if !problems.isEmpty {
            if !run.warnings.isEmpty {
                problems.append(run.warnings.prefix(6).map { "• " + $0 }.joined(separator: "\n"))
            }
            alert(count == 0 ? "No photos were downloaded" : "Some photos were not downloaded",
                  problems.joined(separator: "\n\n"))
        }
        if run.recoveryCandidate {
            let notice = NSAlert()
            notice.messageText = "Unverified extra stream saved"
            notice.informativeText = "A candidate raw sensor frame was stored in this session's recovery folder. This does NOT confirm recovery of catalog slot 1; the normal photos are unaffected. Copy the folder somewhere safe before downloading again, because a new download replaces this session."
            notice.addButton(withTitle: "Show in Finder")
            notice.addButton(withTitle: "OK")
            if notice.runModal() == .alertFirstButtonReturn {
                let recovery = manifest.directory.appendingPathComponent("recovery", isDirectory: true)
                NSWorkspace.shared.activateFileViewerSelecting(
                    [FileManager.default.fileExists(atPath: recovery.path) ? recovery : manifest.directory])
            }
        }
    }

    // MARK: - Save (one folder with only the photos)

    private var saveDirectory: URL {
        if let path = defaults.string(forKey: Self.saveDirectoryKey) {
            let url = URL(fileURLWithPath: path, isDirectory: true)
            if AppPaths.isDirectory(url) { return url }
        }
        return AppPaths.picturesFolder
    }

    private func showSavePanel() {
        guard !store.photos.isEmpty else {
            alert("No photo", "Download photos from the camera first (⌘D).")
            return
        }
        let accessory = SaveAccessoryView(hasSelection: !canvas.selected.isEmpty, format: SaveFormat.load(from: defaults))
        let panel = NSSavePanel()
        panel.title = "Save photos"
        panel.prompt = "Save"
        panel.nameFieldLabel = "File name:"
        panel.nameFieldStringValue = SaveNaming.defaultName(for: store.session?.createdDate ?? Date())
        panel.directoryURL = saveDirectory
        panel.canCreateDirectories = true
        panel.showsTagField = false
        panel.accessoryView = accessory
        guard panel.runModal() == .OK, let chosen = panel.url else { return }
        let format = accessory.format
        defaults.set(format.rawValue, forKey: SaveFormat.defaultsKey)
        let indices = accessory.saveSelectedOnly ? canvas.selected.sorted() : Array(store.photos.indices)
        save(indices: indices, to: chosen, format: format)
    }

    private func save(indices: [Int], to chosen: URL, format: SaveFormat) {
        let fm = FileManager.default
        let base = SaveNaming.baseName(fromPanelName: chosen.lastPathComponent)
        guard !base.isEmpty else {
            alert("Please enter file name", "Type a name for the new folder of photos.")
            return
        }
        let parent = chosen.deletingLastPathComponent()
        let folder = parent.appendingPathComponent(base, isDirectory: true)
        var isDirectory: ObjCBool = false
        if fm.fileExists(atPath: folder.path, isDirectory: &isDirectory), !isDirectory.boolValue {
            alert("Cannot save photos", "“\(base)” in \(parent.path) is a file, not a folder. Choose another name.")
            return
        }
        let photos = store.photos
        let chosenPhotos = indices.filter { photos.indices.contains($0) }.map { photos[$0] }
        guard !chosenPhotos.isEmpty else {
            alert("Please select photo", "Select the photos to save, or choose “Save all photos”.")
            return
        }
        let highQuality = settings.highQuality
        let items = chosenPhotos.enumerated().map { position, photo in
            ExportItem(photoID: photo.id,
                       source: photo.base(highQuality: highQuality),
                       fallbackSource: photo.base(highQuality: !highQuality),
                       target: folder.appendingPathComponent(
                        SaveNaming.fileName(base: base, number: position + 1, fileExtension: format.fileExtension)))
        }
        if items.contains(where: { fm.fileExists(atPath: $0.target.path) }) {
            let question = NSAlert()
            question.messageText = "File name duplicated, overwrite it?"
            question.informativeText = "Photos with these names already exist in “\(base)”."
            question.addButton(withTitle: "Overwrite")
            question.addButton(withTitle: "Cancel")
            guard question.runModal() == .alertFirstButtonReturn else { return }
        }
        do {
            try fm.createDirectory(at: folder, withIntermediateDirectories: true)
        } catch {
            alert("Cannot save photos", error.localizedDescription)
            return
        }
        defaults.set(parent.path, forKey: Self.saveDirectoryKey)

        activity = .saving
        let total = items.count
        canvas.statusText = "Saving photos…"
        canvas.progressText = "Saving photo 0/\(total)"
        canvas.fraction = 0
        appendLog("Saving \(total) photo(s) as \(format.rawValue.uppercased()) to \(folder.path) (brightness \(settings.brightness), contrast \(settings.contrast), \(settings.qualityName))")
        ExportRunner.run(items, format: format, table: settings.table, progress: { [weak self] done in
            self?.canvas.progressText = "Saving photo \(done)/\(total)"
            self?.canvas.fraction = Double(done) / Double(total)
        }, completion: { [weak self] written, failure in
            self?.finishSave(written: written, total: total, folder: folder, failure: failure)
        })
    }

    private func finishSave(written: [String], total: Int, folder: URL, failure: String?) {
        activity = nil
        do {
            try store.markSaved(written)
        } catch {
            appendLog("Could not record the saved photos: \(error.localizedDescription)")
        }
        if !written.isEmpty {
            lastSavedFolder = folder
            defaults.set(folder.path, forKey: Self.lastSavedFolderKey)
        }
        canvas.statusText = "Saved \(StatusText.count(written.count, "photo")) to \(folder.lastPathComponent)"
        canvas.progressText = galleryLine
        appendLog("Saved \(written.count) of \(total) photo(s) to \(folder.path)")
        if let failure {
            appendLog("Save error: " + failure)
            alert("Save error", "\(written.count) of \(total) photo(s) were saved before an error occurred:\n\(failure)")
        }
    }

    private func revealLastSavedFolder() {
        guard let folder = lastSavedFolder, FileManager.default.fileExists(atPath: folder.path) else {
            alert("No saved folder", "Save photos first (⌘S); the folder they were saved to can then be shown in Finder.")
            return
        }
        NSWorkspace.shared.activateFileViewerSelecting([folder])
    }

    // MARK: - Transfer (the original "Transfer photos" → open in Preview)

    private func transferToPreview() {
        guard !canvas.selected.isEmpty else {
            alert("Please select photo", "Click the thumbnails you want to transfer, then click Transfer again (⌘T).")
            return
        }
        let fm = FileManager.default
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd_HH-mm-ss"
        let stamp = formatter.string(from: Date())
        let root = fm.temporaryDirectory.appendingPathComponent("PalmClix Transfer", isDirectory: true)
        var folder = root.appendingPathComponent(stamp, isDirectory: true)
        var suffix = 2
        while fm.fileExists(atPath: folder.path) {
            folder = root.appendingPathComponent("\(stamp)-\(suffix)", isDirectory: true)
            suffix += 1
        }
        do {
            try fm.createDirectory(at: folder, withIntermediateDirectories: true)
        } catch {
            alert("Transfer failed", error.localizedDescription)
            return
        }
        let photos = store.photos
        let highQuality = settings.highQuality
        let items = canvas.selected.sorted().filter { photos.indices.contains($0) }.enumerated().map { position, index in
            ExportItem(photoID: photos[index].id,
                       source: photos[index].base(highQuality: highQuality),
                       fallbackSource: photos[index].base(highQuality: !highQuality),
                       target: folder.appendingPathComponent(String(format: "Photo%03d.png", position + 1)))
        }
        activity = .transfer
        let total = items.count
        canvas.statusText = "Transferring photos to Preview…"
        canvas.fraction = 0
        ExportRunner.run(items, format: .png, table: settings.table, progress: { [weak self] done in
            self?.canvas.progressText = "Preparing photo \(done)/\(total)"
            self?.canvas.fraction = Double(done) / Double(total)
        }, completion: { [weak self] _, failure in
            guard let self = self else { return }
            self.activity = nil
            if let failure {
                self.canvas.statusText = "Transfer failed"
                self.canvas.progressText = self.galleryLine
                self.alert("Transfer failed", failure)
                return
            }
            self.openInPreview(items.map(\.target))
        })
    }

    /// Opens the photos together explicitly in Preview (falls back to the default viewer).
    private func openInPreview(_ urls: [URL]) {
        guard let first = urls.first else { return }
        let configuration = NSWorkspace.OpenConfiguration()
        configuration.activates = true
        let finish: (NSRunningApplication?, Error?) -> Void = { [weak self] _, error in
            guard let error else { return }
            DispatchQueue.main.async { self?.alert("Preview could not open the photos", error.localizedDescription) }
        }
        if let preview = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.apple.Preview") {
            NSWorkspace.shared.open(urls, withApplicationAt: preview, configuration: configuration, completionHandler: finish)
        } else if let viewer = NSWorkspace.shared.urlForApplication(toOpen: first) {
            NSWorkspace.shared.open(urls, withApplicationAt: viewer, configuration: configuration, completionHandler: finish)
        } else {
            alert("No image viewer", "macOS could not find Preview or another app that opens PNG photos.")
            return
        }
        canvas.statusText = urls.count == 1 ? "Opened 1 photo in Preview" : "Opened \(urls.count) photos in Preview"
        canvas.progressText = galleryLine
        canvas.fraction = 1
    }

    // MARK: - Camera checks

    private func checkUSB(announce: Bool) {
        if announce && !isBusy { canvas.statusText = "Checking USB…" }
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let status = USBProbe.cameraStatus()
            DispatchQueue.main.async {
                guard let self = self else { return }
                if !self.isBusy { self.canvas.statusText = status }
                self.appendLog(status)
            }
        }
    }

    /// Standard USB setup only (`--ready-check`): no SQ905 commands, no photo
    /// requests, no erase, no reset. Runs off the main thread.
    private func verifyUSBAccess() {
        guard !isBusy, !isModal else { return }
        let command: (executable: URL, arguments: [String])
        switch AppPaths.backendCommand(["--ready-check"]) {
        case .success(let resolved): command = resolved
        case .failure(let problem):
            alert(problem.title, problem.detail)
            return
        }
        let process = BackendProcess(executable: command.executable, arguments: command.arguments,
                                     workingDirectory: FileManager.default.temporaryDirectory)
        var output: [String] = []
        activity = .usbCheck
        canvas.statusText = "Verifying USB access…"
        appendLog("Checking camera USB configuration and interface access…")
        do {
            try process.start(onLine: { line, _ in
                if !line.trimmingCharacters(in: .whitespaces).isEmpty { output.append(line) }
            }, onExit: { [weak self] exit in
                guard let self = self else { return }
                self.activity = nil
                let ok = exit.succeeded
                let result = ok ? "PalmClix USB interface ready" : "USB interface unavailable"
                let message = output.joined(separator: "\n")
                self.appendLog(result + (message.isEmpty ? "" : " — " + message) + (ok ? "" : " (helper \(exit.description))"))
                self.canvas.statusText = result
                self.alert(result, message.isEmpty
                           ? (ok ? "The camera's USB interface can be claimed." : "The USB helper \(exit.description) and reported no details.")
                           : message)
            })
        } catch {
            activity = nil
            appendLog("USB check could not run: " + error.localizedDescription)
            canvas.statusText = "USB check could not run"
            alert("USB check could not run", error.localizedDescription)
        }
    }

    private func offerRecoveryProbe() {
        guard !isBusy, !isModal else { return }
        let prompt = NSAlert()
        prompt.alertStyle = .warning
        prompt.messageText = "Experimental extra-frame investigation"
        prompt.informativeText = "Windows DSC transferred seven frames while the catalog reported eight slots. Slot 1 (marker 0x01) has NO known decoding rule — PalmClix skips it exactly like the original software — and the captured USB traffic contains NO extra frame. This one-time experiment reads at most ONE additional stream after the recognized photos have been received. It cannot address slot 1 directly. It may time out, return duplicate data, or leave the camera requiring reconnection. Only proceed after backing up your photos through Windows XP. No erase command is included. This is NOT guaranteed recovery."
        prompt.addButton(withTitle: "Enable for Next Live Download")
        prompt.addButton(withTitle: "Cancel")
        if prompt.runModal() == .alertFirstButtonReturn {
            probeNextLiveImport = true
            appendLog("Recovery probe armed ONCE. Only the next LIVE download uses it.")
            canvas.progressText = "Recovery probe armed for the next live download"
            alert("Recovery Lab armed", "Back up your camera first. Click Download (⌘D) to run one bounded test; the recognized photos are received before any extra read. Do not repeat after a timeout.")
        }
    }

    // MARK: - Helpers

    private func alert(_ title: String, _ detail: String) {
        let message = NSAlert()
        message.messageText = title
        message.informativeText = detail
        message.addButton(withTitle: "OK")
        message.runModal()
    }

    private func appendLog(_ message: String) {
        guard !message.isEmpty else { return }
        logLines.append(message)
        if logLines.count > 1000 { logLines.removeFirst(logLines.count - 1000) }
    }

    private func writeLog(to url: URL) {
        do {
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try (logLines.joined(separator: "\n") + "\n").write(to: url, atomically: true, encoding: .utf8)
        } catch {
            appendLog("Could not write \(url.lastPathComponent): \(error.localizedDescription)")
        }
    }
}
