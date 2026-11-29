import AppKit

/// Accessory of the "Save photos" panel: the original hint, "Save selected
/// photos" / "Save all photos", and the file format.
final class SaveAccessoryView: NSView {
    static let hint = "Please enter file name. Photo number will be appended automatically by the system."
    static let folderHint = "The photos are saved together in a new folder with this name."

    let selectedRadio = NSButton(radioButtonWithTitle: "Save selected photos", target: nil, action: nil)
    let allRadio = NSButton(radioButtonWithTitle: "Save all photos", target: nil, action: nil)
    let formatLabel = NSTextField(labelWithString: "Format:")
    let formatPopup = NSPopUpButton(frame: .zero, pullsDown: false)

    override var isFlipped: Bool { true }

    init(hasSelection: Bool, format: SaveFormat) {
        super.init(frame: NSRect(x: 0, y: 0, width: 520, height: 122))
        let hint = NSTextField(wrappingLabelWithString: Self.hint)
        hint.frame = NSRect(x: 20, y: 10, width: 480, height: 17)
        let folderHint = NSTextField(wrappingLabelWithString: Self.folderHint)
        folderHint.frame = NSRect(x: 20, y: 28, width: 480, height: 17)
        for label in [hint, folderHint] {
            label.font = NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)
            label.textColor = .secondaryLabelColor
            addSubview(label)
        }
        selectedRadio.frame = NSRect(x: 20, y: 56, width: 220, height: 18)
        allRadio.frame = NSRect(x: 250, y: 56, width: 220, height: 18)
        for radio in [selectedRadio, allRadio] {
            radio.target = self
            radio.action = #selector(scopeChosen(_:))
            addSubview(radio)
        }
        selectedRadio.isEnabled = hasSelection
        selectedRadio.state = hasSelection ? .on : .off
        allRadio.state = hasSelection ? .off : .on

        formatLabel.frame = NSRect(x: 20, y: 89, width: 60, height: 17)
        formatLabel.alignment = .right
        addSubview(formatLabel)
        formatPopup.frame = NSRect(x: 84, y: 84, width: 220, height: 26)
        for option in SaveFormat.allCases { formatPopup.addItem(withTitle: option.title) }
        formatPopup.selectItem(at: SaveFormat.allCases.firstIndex(of: format) ?? 0)
        addSubview(formatPopup)
    }

    required init?(coder: NSCoder) {
        fatalError("SaveAccessoryView is created in code")
    }

    @objc private func scopeChosen(_ sender: NSButton) {
        selectedRadio.state = sender === selectedRadio ? .on : .off
        allRadio.state = sender === allRadio ? .on : .off
    }

    var saveSelectedOnly: Bool { selectedRadio.isEnabled && selectedRadio.state == .on }

    var format: SaveFormat {
        let index = formatPopup.indexOfSelectedItem
        return SaveFormat.allCases.indices.contains(index) ? SaveFormat.allCases[index] : .png
    }
}

/// One photo to write: its base files, the destination and the photo id (for app_state.json).
struct ExportItem {
    let photoID: String
    let source: URL
    let fallbackSource: URL
    let target: URL
}

enum ExportRunner {
    /// Decodes the base, applies the tone table, encodes and writes atomically.
    /// Runs on any thread.
    static func write(_ item: ExportItem, format: SaveFormat, table: [UInt8]) throws {
        let base: RGBXImage
        do {
            base = try ImageOps.decode(url: item.source)
        } catch {
            base = try ImageOps.decode(url: item.fallbackSource)
        }
        let processed = table == ToneMath.identity ? base : ImageOps.apply(table, to: base)
        let data = try ImageOps.encoded(processed, as: format)
        try data.write(to: item.target, options: .atomic)
    }

    /// Writes `items` in order on a background queue; `progress(k)` after each
    /// photo and `completion(writtenIDs, errorMessage)` arrive on the main thread.
    static func run(_ items: [ExportItem], format: SaveFormat, table: [UInt8],
                    progress: @escaping (Int) -> Void,
                    completion: @escaping ([String], String?) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            var written: [String] = []
            var failure: String?
            for (position, item) in items.enumerated() {
                do {
                    try write(item, format: format, table: table)
                    written.append(item.photoID)
                } catch {
                    failure = "\(item.target.lastPathComponent): \(error.localizedDescription)"
                    break
                }
                let done = position + 1
                DispatchQueue.main.async { progress(done) }
            }
            let ids = written
            let message = failure
            DispatchQueue.main.async { completion(ids, message) }
        }
    }
}
