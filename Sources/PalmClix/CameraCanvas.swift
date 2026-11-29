import AppKit

// The camera window is a fixed-size 538×480 reconstruction of the original
// MyDSC skin: no title bar, transparent around the camera body, every control
// drawn from the original artwork (Skin/*.bmp, here Assets/*.png).
let cameraSize = NSSize(width: 538, height: 480)

struct ArtworkButton {
    let name: String
    let x: CGFloat
    let y: CGFloat
    let w: CGFloat
    let h: CGFloat
    /// Skin coordinates are top-left based; the canvas is bottom-left based.
    var rect: NSRect { NSRect(x: x, y: cameraSize.height - y - h, width: w, height: h) }
}

/// Positions from the original Skin/Setup.ini [BTN] / [BTN_SIZE].
let artworkButtons: [ArtworkButton] = [
    .init(name: "About", x: 466, y: 134, w: 36, h: 37),
    .init(name: "Minimize", x: 36, y: 170, w: 36, h: 37),
    .init(name: "Exit", x: 466, y: 176, w: 36, h: 37),
    .init(name: "Download", x: 173, y: 393, w: 42, h: 36),
    .init(name: "Save", x: 269, y: 393, w: 42, h: 36),
    .init(name: "Twain", x: 223, y: 393, w: 42, h: 36),
    .init(name: "SelectAll", x: 319, y: 399, w: 26, h: 24),
    .init(name: "ImageAdjust", x: 347, y: 399, w: 26, h: 24),
    .init(name: "PreviousPage", x: 61, y: 407, w: 87, h: 32),
    .init(name: "NextPage", x: 391, y: 407, w: 87, h: 32)
]

/// The original tooltip wording (Language.ini [ENGLISH] 0–9) plus the Mac shortcut.
let artworkToolTips: [String: String] = [
    "Minimize": "Minimize (⌘M)",
    "About": "About",
    "Exit": "Exit (⌘Q)",
    "SelectAll": "Select all photos in this page (⌥⌘A)",
    "Save": "Save photos (⌘S)",
    "Download": "Download photos (⌘D)",
    "Twain": "Transfer photos (⌘T)",
    "PreviousPage": "Page up (⌘[)",
    "NextPage": "Page down (⌘])",
    "ImageAdjust": "Edit image (⌘E)"
]

/// Every artwork file the interface draws (checked by --self-test).
let artworkNames: [String] = {
    var names = ["Main", "MainShaped", "Progress1", "Progress2", "ImageFrame1", "ImageFrame2", "ImageFrame3", "AVI_Logo"]
    for button in artworkButtons { names += (1...4).map { "\(button.name)\($0)" } }
    return names
}()

final class Artwork {
    static let shared = Artwork()
    private var cache: [String: NSImage] = [:]

    func image(_ name: String) -> NSImage? {
        if let cached = cache[name] { return cached }
        // Read into memory now, so nothing depends on the file staying where it is.
        guard let data = try? Data(contentsOf: AppPaths.asset(named: name)),
              let picture = NSImage(data: data) else { return nil }
        cache[name] = picture
        return picture
    }

    /// Loads every image up front (at launch, before the app could be moved);
    /// returns the names that are missing.
    @discardableResult
    func preload(_ names: [String]) -> [String] {
        names.filter { image($0) == nil }
    }
}

/// Borderless windows refuse key/main status by default, which would break
/// hover states and keyboard shortcuts. This one accepts both.
final class ShapedWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

final class CameraCanvas: NSView, NSViewToolTipOwner {
    /// LCD text colour of the original: RGB(255,100,100).
    static let lcdColor = NSColor(srgbRed: 1, green: 100.0 / 255.0, blue: 100.0 / 255.0, alpha: 1)
    static let lcdFont = NSFont.monospacedSystemFont(ofSize: 10, weight: .bold)
    /// LCD segments from Setup.ini [MSG] (top-left based): SELECT (75,365)-(189,387), PAGE (340,365)-(454,387).
    static let selectSegmentX: CGFloat = 75
    static let pageSegmentX: CGFloat = 340
    static let segmentTop: CGFloat = 365
    static let segmentSize = NSSize(width: 114, height: 22)

    var statusText = StatusText.ready { didSet { needsDisplay = true } }
    var progressText = StatusText.emptyGallery { didSet { needsDisplay = true } }
    /// 0…1 fill of the original progress bar artwork.
    var fraction: Double = 0 { didSet { needsDisplay = true } }
    var photoCount = 0 { didSet { hoveredPhoto = nil; needsDisplay = true } }
    var clipFrames: Set<Int> = [] { didSet { needsDisplay = true } }
    var selected: Set<Int> = [] { didSet { needsDisplay = true } }
    var page = 0 { didSet { hoveredPhoto = nil; needsDisplay = true } }
    var busy = false { didSet { needsDisplay = true } }
    var hoveredPhoto: Int? { didSet { if hoveredPhoto != oldValue { needsDisplay = true } } }
    private var hoveredButton: String? { didSet { if hoveredButton != oldValue { needsDisplay = true } } }
    private var pressedButton: String? { didSet { if pressedButton != oldValue { needsDisplay = true } } }

    /// Processed thumbnail (current brightness/contrast/quality) for a photo index.
    var thumbnailProvider: ((Int) -> CGImage?)?
    var onButton: ((String) -> Void)?
    var onOpenPhoto: ((Int) -> Void)?

    override var isFlipped: Bool { false }
    override var isOpaque: Bool { false }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        for button in artworkButtons { addToolTip(button.rect, owner: self, userData: nil) }
    }

    required init?(coder: NSCoder) {
        fatalError("CameraCanvas is created in code")
    }

    func view(_ view: NSView, stringForToolTip tag: NSView.ToolTipTag, point: NSPoint,
              userData data: UnsafeMutableRawPointer?) -> String {
        button(at: point).flatMap { artworkToolTips[$0.name] } ?? ""
    }

    // MARK: Geometry

    static func cellRect(_ cell: Int) -> NSRect {
        let column = cell % 4
        let row = cell / 4
        let x = 95 + CGFloat(column) * 89.5
        let top = 122 + CGFloat(row) * 77
        return NSRect(x: x, y: cameraSize.height - top - 58, width: 77, height: 58)
    }

    /// The 4×3 photo area; redrawn alone when only the thumbnails change.
    static let galleryRect: NSRect = (0..<GalleryMath.photosPerPage).map(cellRect).reduce(NSRect.null) { $0.union($1) }.integral

    /// Redraws just the photo area (new thumbnails or live Image Process preview).
    func invalidatePhotos() {
        setNeedsDisplay(Self.galleryRect)
    }

    private func photoIndex(at point: NSPoint) -> Int? {
        for cell in 0..<GalleryMath.photosPerPage where Self.cellRect(cell).contains(point) {
            let index = page * GalleryMath.photosPerPage + cell
            return index < photoCount ? index : nil
        }
        return nil
    }

    private func isGalleryCell(_ point: NSPoint) -> Bool {
        (0..<GalleryMath.photosPerPage).contains { Self.cellRect($0).contains(point) }
    }

    private func button(at point: NSPoint) -> ArtworkButton? {
        artworkButtons.first { $0.rect.contains(point) }
    }

    // MARK: Drawing

    private func drawAsset(_ name: String, _ rect: NSRect) {
        Artwork.shared.image(name)?.draw(in: rect, from: .zero, operation: .sourceOver, fraction: 1)
    }

    override func draw(_ dirtyRect: NSRect) {
        NSColor.clear.set()
        dirtyRect.fill(using: .copy)
        // The skin is pixel art: on a Retina screen every original pixel becomes
        // a crisp 2×2 block, exactly as it looked 1:1 on the original display.
        NSGraphicsContext.current?.imageInterpolation = .none
        // Transparent cut-out of the camera body; falls back to the original
        // rectangular artwork if the shaped asset is ever missing.
        drawAsset(Artwork.shared.image("MainShaped") != nil ? "MainShaped" : "Main", bounds)
        if dirtyRect.intersects(Self.galleryRect) { drawGallery() }
        for button in artworkButtons where dirtyRect.intersects(button.rect) {
            let variant = busy && button.name == "Download" ? 4
                : (pressedButton == button.name ? 3 : (hoveredButton == button.name ? 2 : 1))
            drawAsset("\(button.name)\(variant)", button.rect)
        }
        drawProgressBar()
        drawLCD()
        drawStatusLine(statusText, x: 95, top: 53, width: 350)
        drawStatusLine(progressText, x: 90, top: 348, width: 355)
    }

    private func drawGallery() {
        let context = NSGraphicsContext.current?.cgContext
        for cell in 0..<GalleryMath.photosPerPage {
            let rect = Self.cellRect(cell)
            let index = page * GalleryMath.photosPerPage + cell
            let exists = index < photoCount
            // ImageFrame1 = normal, ImageFrame2 = selected, ImageFrame3 = under the mouse.
            let frame = exists && selected.contains(index) ? "ImageFrame2"
                : (exists && hoveredPhoto == index ? "ImageFrame3" : "ImageFrame1")
            drawAsset(frame, rect)
            guard exists else { continue }
            // The frame artwork has an opaque centre: the photo covers it and
            // leaves the original 4-pixel border visible.
            let inner = rect.insetBy(dx: 4, dy: 4)
            if let context, let thumbnail = thumbnailProvider?(index) {
                context.saveGState()
                context.interpolationQuality = .high
                context.draw(thumbnail, in: inner)
                context.restoreGState()
            }
            if clipFrames.contains(index) {
                drawAsset("AVI_Logo", NSRect(x: inner.maxX - 28, y: inner.minY, width: 28, height: 14))
            }
        }
    }

    private func drawProgressBar() {
        // Original progress artwork: Progress2 = empty trough, Progress1 = lit bar.
        let bar = NSRect(x: 192, y: cameraSize.height - 365 - 22, width: 144, height: 22)
        drawAsset("Progress2", bar)
        let fill = max(0, min(1, fraction))
        if fill > 0, let lit = Artwork.shared.image("Progress1") {
            let width = bar.width * CGFloat(fill)
            let source = NSRect(x: 0, y: 0, width: lit.size.width * CGFloat(fill), height: lit.size.height)
            lit.draw(in: NSRect(x: bar.minX, y: bar.minY, width: width, height: bar.height),
                     from: source, operation: .sourceOver, fraction: 1)
        }
    }

    private func drawLCD() {
        let pages = GalleryMath.pageCount(photoCount: photoCount)
        let currentPage = pages == 0 ? 0 : min(page, pages - 1) + 1
        drawLCDText("<SELECT>", segmentX: Self.selectSegmentX, offset: 4)
        drawLCDText(String(format: "%.3d", selected.count), segmentX: Self.selectSegmentX, offset: 74)
        drawLCDText("<PAGE>", segmentX: Self.pageSegmentX, offset: 4)
        drawLCDText(String(format: "%.2d/%.2d", currentPage, pages), segmentX: Self.pageSegmentX, offset: 74)
    }

    private func drawLCDText(_ text: String, segmentX: CGFloat, offset: CGFloat) {
        let segment = NSRect(x: segmentX, y: cameraSize.height - Self.segmentTop - Self.segmentSize.height,
                             width: Self.segmentSize.width, height: Self.segmentSize.height)
        let attributes: [NSAttributedString.Key: Any] = [.font: Self.lcdFont, .foregroundColor: Self.lcdColor]
        let string = text as NSString
        let size = string.size(withAttributes: attributes)
        NSGraphicsContext.saveGraphicsState()
        NSBezierPath(rect: segment).addClip()
        string.draw(at: NSPoint(x: segmentX + offset, y: segment.minY + ((segment.height - size.height) / 2).rounded()),
                    withAttributes: attributes)
        NSGraphicsContext.restoreGraphicsState()
    }

    private func drawStatusLine(_ text: String, x: CGFloat, top: CGFloat, width: CGFloat) {
        let paragraph = NSMutableParagraphStyle()
        paragraph.alignment = .center
        paragraph.lineBreakMode = .byTruncatingMiddle
        let shadow = NSShadow()
        shadow.shadowColor = NSColor.black
        shadow.shadowBlurRadius = 2
        let attributes: [NSAttributedString.Key: Any] = [
            .font: NSFont.monospacedSystemFont(ofSize: 10, weight: .bold),
            .foregroundColor: NSColor.white,
            .paragraphStyle: paragraph,
            .shadow: shadow
        ]
        (text as NSString).draw(in: NSRect(x: x, y: cameraSize.height - top - 20, width: width, height: 20),
                                withAttributes: attributes)
    }

    // MARK: Mouse

    /// The canvas's own hover area. AppKit keeps the button tooltips (addToolTip)
    /// as tracking areas of this view as well, so only this one may be replaced.
    private var hoverArea: NSTrackingArea?

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let hoverArea { removeTrackingArea(hoverArea) }
        let area = NSTrackingArea(rect: bounds, options: [.mouseMoved, .mouseEnteredAndExited, .activeAlways],
                                  owner: self, userInfo: nil)
        addTrackingArea(area)
        hoverArea = area
    }

    override func mouseMoved(with event: NSEvent) {
        let point = convert(event.locationInWindow, from: nil)
        hoveredButton = button(at: point)?.name
        hoveredPhoto = hoveredButton == nil ? photoIndex(at: point) : nil
    }

    override func mouseExited(with event: NSEvent) {
        hoveredButton = nil
        hoveredPhoto = nil
    }

    override func mouseDown(with event: NSEvent) {
        let point = convert(event.locationInWindow, from: nil)
        pressedButton = button(at: point)?.name
        // With no title bar, grabbing the camera body (anything that is not a
        // button or a photo slot) drags the whole window.
        if pressedButton == nil && !isGalleryCell(point) {
            window?.performDrag(with: event)
        }
    }

    override func mouseUp(with event: NSEvent) {
        let point = convert(event.locationInWindow, from: nil)
        if let name = pressedButton {
            // Released before the action runs: Save, Image Process and the Replace
            // question are modal, and the button must not stay drawn pressed meanwhile.
            pressedButton = nil
            if button(at: point)?.name == name { onButton?(name) }
            return
        }
        guard let index = photoIndex(at: point) else { return }
        if event.clickCount >= 2 {
            // Double-click: Photo Close-Up (the first click already toggled; keep it selected).
            selected.insert(index)
            onOpenPhoto?(index)
            return
        }
        if selected.contains(index) { selected.remove(index) } else { selected.insert(index) }
    }
}
