import AppKit

final class FlippedView: NSView {
    override var isFlipped: Bool { true }
}

/// The original group box caption is centred (BS_CENTER in DIALOG 3000).
final class CenteredTitleBox: NSBox {
    override var titleRect: NSRect {
        var rect = super.titleRect
        rect.origin.x = ((bounds.width - rect.width) / 2).rounded()
        return rect
    }
}

final class ImageProcessWindow: NSWindow {
    var onCancel: (() -> Void)?

    /// Esc (and ⌘.) cancel like the title-bar close box.
    override func cancelOperation(_ sender: Any?) {
        onCancel?()
    }

    override func keyDown(with event: NSEvent) {
        if event.keyCode == 53 { onCancel?() } else { super.keyDown(with: event) }   // Esc
    }
}

/// The original "Image Process" editor (MyDSC.exe DIALOG 3000; spec §1.2):
/// Brightness and Contrast trackbars (−100…+100, no tick marks), High Quality /
/// High Speed radio buttons, Default and OK. Every change is previewed live on
/// the camera window's thumbnails and an open Photo Close-Up; OK keeps the
/// settings, the close box or Esc restores the previous ones.
final class ImageProcessDialog: NSObject, NSWindowDelegate {
    static let contentSize = NSSize(width: 340, height: 276)
    /// Spec §1.2 control rectangles (x, y, w, h; top-left origin, 1 DLU = 2 px).
    /// The sliders are the one exception: the original trackbar (180, 40, 144, 30)
    /// draws its channel about 8 px inside its own edges, while an NSSlider's track
    /// fills its frame, so the frame is inset to put the track where the original's was
    /// instead of against the group box border.
    enum Layout {
        static let groupBox = NSRect(x: 14, y: 14, width: 312, height: 212)
        static let brightnessLabel = NSRect(x: 40, y: 42, width: 78, height: 20)
        static let brightnessValue = NSRect(x: 136, y: 44, width: 30, height: 16)
        static let brightnessSlider = NSRect(x: 186, y: 40, width: 132, height: 30)
        static let contrastLabel = NSRect(x: 40, y: 76, width: 78, height: 20)
        static let contrastValue = NSRect(x: 136, y: 78, width: 30, height: 16)
        static let contrastSlider = NSRect(x: 186, y: 74, width: 132, height: 30)
        static let qualityBox = NSRect(x: 14, y: 110, width: 312, height: 116)
        static let highQualityRadio = NSRect(x: 40, y: 144, width: 146, height: 20)
        static let highSpeedRadio = NSRect(x: 40, y: 178, width: 144, height: 20)
        static let defaultButton = NSRect(x: 14, y: 236, width: 100, height: 28)
        static let okButton = NSRect(x: 226, y: 236, width: 100, height: 28)
    }
    /// Sized so the widest value, "-100", fits the original 30-pixel readout.
    static let readoutFont = NSFont.monospacedDigitSystemFont(ofSize: 10.5, weight: .regular)

    let window: ImageProcessWindow
    let content = FlippedView(frame: NSRect(origin: .zero, size: ImageProcessDialog.contentSize))
    let groupBox: NSBox = CenteredTitleBox(frame: Layout.groupBox)
    let qualityBox = NSBox(frame: Layout.qualityBox)
    let brightnessLabel = NSTextField(labelWithString: "Brightness")
    let contrastLabel = NSTextField(labelWithString: "Contrast")
    let brightnessValue = NSTextField(labelWithString: "0")
    let contrastValue = NSTextField(labelWithString: "0")
    let brightnessSlider = NSSlider(value: 0, minValue: -100, maxValue: 100, target: nil, action: nil)
    let contrastSlider = NSSlider(value: 0, minValue: -100, maxValue: 100, target: nil, action: nil)
    let highQualityRadio = NSButton(radioButtonWithTitle: "High Quality Mode", target: nil, action: nil)
    let highSpeedRadio = NSButton(radioButtonWithTitle: "High Speed Mode", target: nil, action: nil)
    let defaultButton = NSButton(title: "Default", target: nil, action: nil)
    let okButton = NSButton(title: "OK", target: nil, action: nil)

    private let original: ToneSettings
    private(set) var settings: ToneSettings
    /// Live preview hook: called with the settings shown in the controls.
    var onPreview: ((ToneSettings) -> Void)?

    init(settings: ToneSettings) {
        original = settings
        self.settings = settings
        window = ImageProcessWindow(contentRect: NSRect(origin: .zero, size: Self.contentSize),
                                    styleMask: [.titled, .closable], backing: .buffered, defer: true)
        // Like the original dialog: a close box only.
        window.standardWindowButton(.miniaturizeButton)?.isHidden = true
        window.standardWindowButton(.zoomButton)?.isHidden = true
        super.init()
        window.title = "ImageProcess"
        window.isReleasedWhenClosed = false
        window.contentView = content
        window.delegate = self
        window.onCancel = { [weak self] in self?.cancel() }
        buildControls()
        show(settings)
    }

    private func buildControls() {
        groupBox.title = "ImageProcess"
        groupBox.titlePosition = .atTop
        qualityBox.titlePosition = .noTitle
        content.addSubview(groupBox)
        content.addSubview(qualityBox)

        for (label, frame) in [(brightnessLabel, Layout.brightnessLabel), (contrastLabel, Layout.contrastLabel)] {
            label.frame = frame
            label.font = NSFont.systemFont(ofSize: NSFont.systemFontSize)
            content.addSubview(label)
        }
        for (readout, frame) in [(brightnessValue, Layout.brightnessValue), (contrastValue, Layout.contrastValue)] {
            readout.frame = frame
            readout.alignment = .center
            readout.font = Self.readoutFont
            content.addSubview(readout)
        }
        for (slider, frame) in [(brightnessSlider, Layout.brightnessSlider), (contrastSlider, Layout.contrastSlider)] {
            slider.frame = frame
            slider.numberOfTickMarks = 0
            slider.allowsTickMarkValuesOnly = false
            slider.isContinuous = true
            slider.target = self
            slider.action = #selector(sliderMoved(_:))
            content.addSubview(slider)
        }
        for (radio, frame) in [(highQualityRadio, Layout.highQualityRadio), (highSpeedRadio, Layout.highSpeedRadio)] {
            radio.frame = frame
            radio.target = self
            radio.action = #selector(qualityChosen(_:))
            content.addSubview(radio)
        }
        defaultButton.frame = Layout.defaultButton
        defaultButton.bezelStyle = .rounded
        defaultButton.target = self
        defaultButton.action = #selector(restoreDefaults(_:))
        okButton.frame = Layout.okButton
        okButton.bezelStyle = .rounded
        okButton.keyEquivalent = "\r"
        okButton.target = self
        okButton.action = #selector(confirm(_:))
        content.addSubview(defaultButton)
        content.addSubview(okButton)
    }

    /// Puts `settings` into the controls without notifying anyone.
    private func show(_ settings: ToneSettings) {
        brightnessSlider.integerValue = settings.brightness
        contrastSlider.integerValue = settings.contrast
        brightnessValue.stringValue = String(format: "%d", settings.brightness)
        contrastValue.stringValue = String(format: "%d", settings.contrast)
        highQualityRadio.state = settings.highQuality ? .on : .off
        highSpeedRadio.state = settings.highQuality ? .off : .on
    }

    private func update(_ new: ToneSettings) {
        guard new != settings else { return }
        settings = new
        show(new)
        onPreview?(new)
    }

    @objc private func sliderMoved(_ sender: NSSlider) {
        var new = settings
        let value = ToneMath.clamp(Int(sender.doubleValue.rounded()))
        if sender === brightnessSlider { new.brightness = value } else { new.contrast = value }
        update(new)
    }

    @objc private func qualityChosen(_ sender: NSButton) {
        var new = settings
        new.highQuality = sender === highQualityRadio
        update(new)
    }

    /// "Default": 0 / 0 / High Quality in the controls and the preview (kept only on OK).
    @objc private func restoreDefaults(_ sender: Any?) {
        update(.neutral)
    }

    @objc private func confirm(_ sender: Any?) {
        NSApp.stopModal(withCode: .OK)
    }

    private func cancel() {
        settings = original
        show(original)
        onPreview?(original)
        NSApp.stopModal(withCode: .cancel)
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        cancel()
        return false
    }

    /// Where the dialog opens: beside the camera window, so the live preview on the
    /// thumbnails stays in view — to its right when the screen has room, else to its
    /// left, else centred over it. The top lines up with the photo grid.
    static func origin(for size: NSSize, beside parent: NSRect, in visible: NSRect) -> NSPoint {
        let gap: CGFloat = 8
        let y = min(max(parent.maxY - 110 - size.height, visible.minY), visible.maxY - size.height)
        if parent.maxX + gap + size.width <= visible.maxX {
            return NSPoint(x: parent.maxX + gap, y: y)
        }
        if parent.minX - gap - size.width >= visible.minX {
            return NSPoint(x: parent.minX - gap - size.width, y: y)
        }
        return NSPoint(x: parent.midX - size.width / 2, y: parent.midY - size.height / 2)
    }

    /// App-modal, so the camera window keeps redrawing the live preview.
    /// Returns the new settings on OK, nil when cancelled.
    func runModal(over parent: NSWindow?) -> ToneSettings? {
        if let parent, let visible = (parent.screen ?? NSScreen.main)?.visibleFrame {
            window.setFrameOrigin(Self.origin(for: window.frame.size, beside: parent.frame, in: visible))
        } else {
            window.center()
        }
        // On screen before the modal session starts: NSApp.runModal(for:) centres a
        // window that is not yet visible, which would put it back over the photos.
        window.makeKeyAndOrderFront(nil)
        let response = NSApp.runModal(for: window)
        window.orderOut(nil)
        return response == .OK ? settings : nil
    }
}
