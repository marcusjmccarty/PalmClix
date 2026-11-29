import AppKit

/// Keeps a photo smaller than the window centred instead of pinned to a corner.
final class CenteringClipView: NSClipView {
    override func constrainBoundsRect(_ proposedBounds: NSRect) -> NSRect {
        var rect = super.constrainBoundsRect(proposedBounds)
        guard let document = documentView else { return rect }
        if rect.width > document.frame.width { rect.origin.x = (document.frame.width - rect.width) / 2 }
        if rect.height > document.frame.height { rect.origin.y = (document.frame.height - rect.height) / 2 }
        return rect
    }
}

/// Draws one processed photo, 1 image pixel per point at 100 %.
final class PhotoView: NSView {
    var image: CGImage? { didSet { needsDisplay = true } }

    override func draw(_ dirtyRect: NSRect) {
        guard let image, let context = NSGraphicsContext.current?.cgContext else { return }
        let magnification = enclosingScrollView?.magnification ?? 1
        // Crisp pixels from 100 % upwards, smooth when zoomed out.
        context.interpolationQuality = magnification >= 1 ? .none : .high
        context.draw(image, in: bounds)
    }
}

final class CloseUpWindow: NSWindow {
    var onStep: ((Int) -> Void)?

    override func keyDown(with event: NSEvent) {
        switch event.keyCode {
        case 123: onStep?(-1)       // ←
        case 124: onStep?(1)        // →
        case 53: performClose(nil)  // Esc
        default: super.keyDown(with: event)
        }
    }

    override func cancelOperation(_ sender: Any?) {
        performClose(nil)
    }

    /// ⌘W closes the Close-Up (the camera window itself has no close box).
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if event.modifierFlags.intersection(.deviceIndependentFlagsMask) == .command,
           event.charactersIgnoringModifiers == "w" {
            performClose(nil)
            return true
        }
        return super.performKeyEquivalent(with: event)
    }
}

/// The original "Photo Close-Up" (MyDSC DIALOG 202): one reusable, non-modal
/// window showing the processed photo at 100 %, Zoom In / Zoom Out, ←/→ for
/// the previous/next photo.
final class CloseUpController: NSObject, NSWindowDelegate {
    static let zoomSteps: [CGFloat] = [0.25, 0.33, 0.5, 0.67, 0.75, 1, 1.5, 2, 3, 4]

    let window: CloseUpWindow
    let scrollView = NSScrollView(frame: NSRect(x: 0, y: 0, width: 640, height: 480))
    let photoView = PhotoView(frame: NSRect(x: 0, y: 0, width: 640, height: 480))
    private(set) var index = 0
    var photoCount: () -> Int = { 0 }
    var imageProvider: (Int) -> CGImage? = { _ in nil }

    override init() {
        window = CloseUpWindow(contentRect: NSRect(x: 0, y: 0, width: 640, height: 480),
                               styleMask: [.titled, .closable, .miniaturizable, .resizable],
                               backing: .buffered, defer: true)
        super.init()
        let clip = CenteringClipView()
        clip.drawsBackground = false
        scrollView.contentView = clip
        scrollView.documentView = photoView
        scrollView.hasHorizontalScroller = true
        scrollView.hasVerticalScroller = true
        scrollView.autohidesScrollers = true
        scrollView.allowsMagnification = true
        scrollView.minMagnification = 0.25
        scrollView.maxMagnification = 4
        scrollView.drawsBackground = true
        scrollView.backgroundColor = NSColor(calibratedWhite: 0.2, alpha: 1)
        scrollView.autoresizingMask = [.width, .height]
        window.contentView = scrollView
        window.title = "Photo close-up"
        window.isReleasedWhenClosed = false
        window.collectionBehavior = [.fullScreenNone]
        window.contentMinSize = NSSize(width: 200, height: 150)
        window.delegate = self
        window.onStep = { [weak self] in self?.step($0) }
    }

    var isVisible: Bool { window.isVisible }
    /// On screen or minimized in the Dock: either way it must follow settings changes.
    var isOpen: Bool { window.isVisible || window.isMiniaturized }

    /// Back from the Dock: show the photo with the settings of now, not of when it was minimized.
    func windowDidDeminiaturize(_ notification: Notification) {
        reload()
    }

    /// Shows photo `index` at 100 %, sizing a newly opened window to the photo (within the screen).
    func show(index newIndex: Int) {
        let wasVisible = window.isVisible
        index = newIndex
        reload()
        if !wasVisible {
            scrollView.magnification = 1
            fitWindowToPhoto()
        }
        window.makeKeyAndOrderFront(nil)
    }

    /// Re-renders the current photo (after a settings change or with a new index).
    func reload() {
        let count = photoCount()
        guard count > 0 else {
            photoView.image = nil
            window.title = "Photo close-up"
            return
        }
        index = min(max(0, index), count - 1)
        let image = imageProvider(index)
        let size = image.map { NSSize(width: $0.width, height: $0.height) } ?? photoView.frame.size
        if photoView.frame.size != size { photoView.frame = NSRect(origin: .zero, size: size) }
        photoView.image = image
        window.title = "Photo close-up — Photo \(index + 1) of \(count)"
    }

    func step(_ delta: Int) {
        let count = photoCount()
        guard count > 0 else { return }
        let next = min(max(0, index + delta), count - 1)
        guard next != index else { NSSound.beep(); return }
        index = next
        reload()
    }

    func zoomIn() {
        let current = scrollView.magnification
        setZoom(Self.zoomSteps.first { $0 > current + 0.001 } ?? scrollView.maxMagnification)
    }

    func zoomOut() {
        let current = scrollView.magnification
        setZoom(Self.zoomSteps.last { $0 < current - 0.001 } ?? scrollView.minMagnification)
    }

    func actualSize() {
        setZoom(1)
    }

    private func setZoom(_ magnification: CGFloat) {
        let visible = scrollView.contentView.bounds
        scrollView.setMagnification(magnification, centeredAt: NSPoint(x: visible.midX, y: visible.midY))
        photoView.needsDisplay = true
    }

    func close() {
        window.orderOut(nil)
    }

    /// Content size for a photo at 100 %, limited to the screen.
    func fitWindowToPhoto(screen: NSScreen? = NSScreen.main) {
        let photo = photoView.frame.size
        let visible = (screen ?? NSScreen.screens.first)?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let maximum = NSSize(width: visible.width - 60, height: visible.height - 80)
        let size = NSSize(width: min(max(photo.width, 320), maximum.width),
                          height: min(max(photo.height, 240), maximum.height))
        window.setContentSize(size)
        window.center()
    }
}
