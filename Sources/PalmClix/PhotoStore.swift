import Foundation
import CoreGraphics

/// A thread-safe "stop" flag for background work that belongs to a session that was replaced.
final class CancelToken {
    private let lock = NSLock()
    private var cancelled = false

    var isCancelled: Bool {
        lock.lock(); defer { lock.unlock() }
        return cancelled
    }

    func cancel() {
        lock.lock(); cancelled = true; lock.unlock()
    }
}

/// Background decode of one photo: both thumbnail bases plus, optionally,
/// the full-resolution base of the current quality.
struct ThumbnailJob {
    let index: Int
    let hq: URL
    let hs: URL

    struct Result {
        let index: Int
        var thumbHQ: RGBXImage?
        var thumbHS: RGBXImage?
        var full: RGBXImage?
        var fullIsHighQuality = true
        var errors: [String] = []
    }

    func run(keepFullHighQuality: Bool?) -> Result {
        var result = Result(index: index)
        // hq and hs are the same file when the manifest lists only one of them.
        var decoded: [URL: (full: RGBXImage, thumb: RGBXImage)] = [:]
        for highQuality in [true, false] {
            let url = highQuality ? hq : hs
            if decoded[url] == nil {
                do {
                    let full = try ImageOps.decode(url: url)
                    decoded[url] = (full, ImageOps.scaled(full, width: PhotoStore.thumbnailWidth,
                                                          height: PhotoStore.thumbnailHeight))
                } catch {
                    result.errors.append(error.localizedDescription)
                    continue
                }
            }
            guard let images = decoded[url] else { continue }
            if highQuality { result.thumbHQ = images.thumb } else { result.thumbHS = images.thumb }
            if keepFullHighQuality == highQuality {
                result.full = images.full
                result.fullIsHighQuality = highQuality
            }
        }
        return result
    }
}

/// The photos of the open session as the app shows them. Main thread only.
///
/// For every photo it keeps a 138×100 thumbnail base for BOTH qualities (about
/// twice the 69×50 inner frame), so slider drags and the quality radio only
/// re-run the 256-entry table over 12 tiny images. Full-resolution bases are
/// cached for the current quality (Close-Up, Save, Transfer).
final class PhotoStore {
    static let thumbnailWidth = 138
    static let thumbnailHeight = 100
    /// Full-resolution bases kept in memory (≈ 160 VGA photos); older ones are decoded again on demand.
    static let fullCacheBudget = 192 * 1024 * 1024

    private(set) var session: SessionManifest?
    private(set) var appState = AppState()
    var photos: [PhotoRecord] { session?.photos ?? [] }
    var unsavedCount: Int { appState.unsavedCount(of: photos) }
    private(set) var loadErrors: [String] = []

    /// Called whenever new thumbnails arrive from the background loader.
    var onThumbnailsChanged: (() -> Void)?

    private var thumbsHQ: [Int: RGBXImage] = [:]
    private var thumbsHS: [Int: RGBXImage] = [:]
    private var fullHQ: [Int: RGBXImage] = [:]
    private var fullHS: [Int: RGBXImage] = [:]
    private var fullOrder: [(highQuality: Bool, index: Int)] = []
    private var fullBytes = 0
    private var processedThumbs: [Int: CGImage] = [:]
    private var table = ToneMath.identity
    private var tableIsIdentity = true
    private var loadToken: CancelToken?
    private let loadQueue = DispatchQueue(label: "PalmClix.photo-bases", qos: .userInitiated)

    /// Settings used for everything shown on screen (live while the Image Process dialog is open).
    var previewSettings = ToneSettings.neutral {
        didSet {
            guard previewSettings != oldValue else { return }
            if previewSettings.brightness != oldValue.brightness || previewSettings.contrast != oldValue.contrast {
                table = previewSettings.table
                tableIsIdentity = table == ToneMath.identity
            }
            processedThumbs.removeAll()
        }
    }

    var thumbnailsLoaded: Int { thumbsHQ.count }

    // MARK: Opening a session

    func open(_ manifest: SessionManifest?, appState: AppState, synchronously: Bool = false) {
        loadToken?.cancel()
        loadToken = nil
        session = manifest
        self.appState = appState
        thumbsHQ = [:]; thumbsHS = [:]
        fullHQ = [:]; fullHS = [:]; fullOrder = []; fullBytes = 0
        processedThumbs = [:]
        loadErrors = []
        guard let manifest, !manifest.photos.isEmpty else { return }

        let jobs = manifest.photos.enumerated().map { ThumbnailJob(index: $0.offset, hq: $0.element.hq, hs: $0.element.hs) }
        let keepHighQuality = previewSettings.highQuality
        if synchronously {
            for job in jobs { install(job.run(keepFullHighQuality: keepHighQuality)) }
            return
        }
        let token = CancelToken()
        loadToken = token
        loadQueue.async { [weak self] in
            for job in jobs {
                if token.isCancelled { return }
                let result = job.run(keepFullHighQuality: keepHighQuality)
                DispatchQueue.main.async {
                    guard let self = self, !token.isCancelled else { return }
                    self.install(result)
                    self.onThumbnailsChanged?()
                }
            }
        }
    }

    private func install(_ result: ThumbnailJob.Result) {
        if let thumb = result.thumbHQ { thumbsHQ[result.index] = thumb }
        if let thumb = result.thumbHS { thumbsHS[result.index] = thumb }
        if let full = result.full { cacheFull(full, index: result.index, highQuality: result.fullIsHighQuality) }
        processedThumbs[result.index] = nil
        if !result.errors.isEmpty, result.index < photos.count {
            loadErrors.append("\(photos[result.index].id): " + result.errors.joined(separator: "; "))
        }
    }

    // MARK: Images for the screen

    /// The processed 138×100 thumbnail of photo `index` for the current preview settings.
    func thumbnail(at index: Int) -> CGImage? {
        if let cached = processedThumbs[index] { return cached }
        let preferred = previewSettings.highQuality ? thumbsHQ[index] : thumbsHS[index]
        guard let base = preferred ?? thumbsHQ[index] ?? thumbsHS[index] else { return nil }
        let image = ImageOps.cgImage(tableIsIdentity ? base : ImageOps.apply(table, to: base))
        processedThumbs[index] = image
        return image
    }

    /// Full-resolution base of photo `index` (decoded on demand, cached for the current quality).
    func fullBase(at index: Int, highQuality: Bool) -> RGBXImage? {
        guard photos.indices.contains(index) else { return nil }
        if let cached = highQuality ? fullHQ[index] : fullHS[index] { return cached }
        let record = photos[index]
        guard let image = (try? ImageOps.decode(url: record.base(highQuality: highQuality)))
                ?? (try? ImageOps.decode(url: record.base(highQuality: !highQuality))) else { return nil }
        cacheFull(image, index: index, highQuality: highQuality)
        return image
    }

    /// Full-resolution photo with the current preview settings applied (Close-Up).
    func processedFullImage(at index: Int) -> CGImage? {
        guard let base = fullBase(at: index, highQuality: previewSettings.highQuality) else { return nil }
        return ImageOps.cgImage(tableIsIdentity ? base : ImageOps.apply(table, to: base))
    }

    /// After the Image Process dialog: keep full-resolution bases of the committed quality only.
    func commitQuality(highQuality: Bool) {
        if highQuality { fullHS = [:] } else { fullHQ = [:] }
        fullOrder.removeAll { $0.highQuality != highQuality }
        fullBytes = (fullHQ.values.map(\.byteCount) + fullHS.values.map(\.byteCount)).reduce(0, +)
    }

    private func cacheFull(_ image: RGBXImage, index: Int, highQuality: Bool) {
        if highQuality, let old = fullHQ[index] { fullBytes -= old.byteCount }
        if !highQuality, let old = fullHS[index] { fullBytes -= old.byteCount }
        fullOrder.removeAll { $0.highQuality == highQuality && $0.index == index }
        while fullBytes + image.byteCount > Self.fullCacheBudget, !fullOrder.isEmpty {
            let oldest = fullOrder.removeFirst()
            if let evicted = oldest.highQuality ? fullHQ.removeValue(forKey: oldest.index)
                                                : fullHS.removeValue(forKey: oldest.index) {
                fullBytes -= evicted.byteCount
            }
        }
        if highQuality { fullHQ[index] = image } else { fullHS[index] = image }
        fullOrder.append((highQuality, index))
        fullBytes += image.byteCount
    }

    // MARK: Saved state

    func markSaved(_ ids: [String]) throws {
        guard let directory = session?.directory, !ids.isEmpty else { return }
        appState.saved.formUnion(ids)
        try appState.write(to: directory)
    }
}
