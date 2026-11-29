import Foundation
import CoreGraphics
import ImageIO
import Accelerate

/// 8-bit RGB pixels stored as R, G, B, X (X = 255), top row first.
struct RGBXImage {
    let width: Int
    let height: Int
    var pixels: [UInt8]
    let colorSpace: CGColorSpace

    var byteCount: Int { pixels.count }
}

enum ImageError: LocalizedError {
    case unreadable(String)
    case encodeFailed(String)

    var errorDescription: String? {
        switch self {
        case .unreadable(let name): return "Could not read the photo file \(name)."
        case .encodeFailed(let what): return "Could not encode the photo as \(what)."
        }
    }
}

/// Formats offered by the Save dialog (remembered in `PalmClixSaveFormat`).
enum SaveFormat: String, CaseIterable {
    case png, jpeg, bmp

    static let defaultsKey = "PalmClixSaveFormat"

    var fileExtension: String {
        switch self {
        case .png: return "png"
        case .jpeg: return "jpg"
        case .bmp: return "bmp"
        }
    }

    var title: String {
        switch self {
        case .png: return "PNG (lossless)"
        case .jpeg: return "JPEG"
        case .bmp: return "BMP (original format)"
        }
    }

    static func load(from defaults: UserDefaults) -> SaveFormat {
        SaveFormat(rawValue: defaults.string(forKey: defaultsKey) ?? "") ?? .png
    }
}

enum ImageOps {
    static let sRGB: CGColorSpace = CGColorSpace(name: CGColorSpace.sRGB) ?? CGColorSpaceCreateDeviceRGB()
    static let maximumDimension = 16384

    // MARK: Decoding

    /// Decodes a PNG (or any ImageIO format) into exact RGBX bytes. For the
    /// 8-bit RGB PNGs the backend writes, the bytes are copied straight out of
    /// the decoder with no colour management, so 0/0 settings leave the base
    /// image bit-for-bit unchanged.
    static func decode(url: URL, allowDirectCopy: Bool = true) throws -> RGBXImage {
        let options = [kCGImageSourceShouldCache: false] as CFDictionary
        guard let source = CGImageSourceCreateWithURL(url as CFURL, options),
              CGImageSourceGetCount(source) > 0,
              let image = CGImageSourceCreateImageAtIndex(source, 0, options) else {
            throw ImageError.unreadable(url.lastPathComponent)
        }
        guard let pixels = rgbx(from: image, allowDirectCopy: allowDirectCopy) else {
            throw ImageError.unreadable(url.lastPathComponent)
        }
        return pixels
    }

    /// `allowDirectCopy: false` forces the CoreGraphics path (used by --self-test to cross-check).
    static func rgbx(from image: CGImage, allowDirectCopy: Bool = true) -> RGBXImage? {
        let width = image.width, height = image.height
        guard width > 0, height > 0, width <= maximumDimension, height <= maximumDimension else { return nil }
        if allowDirectCopy, let colorSpace = image.colorSpace, colorSpace.model == .rgb,
           let direct = directCopy(image, colorSpace: colorSpace) {
            return direct
        }
        // Anything unusual (16-bit, alpha, grey, palette): let CoreGraphics
        // convert it, in the image's own RGB space when possible.
        var spaces: [CGColorSpace] = []
        if let own = image.colorSpace, own.model == .rgb { spaces.append(own) }
        spaces.append(sRGB)
        for space in spaces {
            var pixels = [UInt8](repeating: 255, count: width * height * 4)
            let drawn: Bool = pixels.withUnsafeMutableBytes { buffer in
                guard let context = CGContext(data: buffer.baseAddress, width: width, height: height,
                                              bitsPerComponent: 8, bytesPerRow: width * 4, space: space,
                                              bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return false }
                context.setBlendMode(.copy)
                context.interpolationQuality = .none
                context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
                return true
            }
            if drawn {
                setOpaque(&pixels)
                return RGBXImage(width: width, height: height, pixels: pixels, colorSpace: space)
            }
        }
        return nil
    }

    private static func setOpaque(_ pixels: inout [UInt8]) {
        pixels.withUnsafeMutableBufferPointer { buffer in
            var i = 3
            while i < buffer.count { buffer[i] = 255; i += 4 }
        }
    }

    /// Copies 8-bit RGB / RGBX / XRGB rows verbatim from the decoded image.
    private static func directCopy(_ image: CGImage, colorSpace: CGColorSpace) -> RGBXImage? {
        guard image.bitsPerComponent == 8 else { return nil }
        let width = image.width, height = image.height
        let order = image.bitmapInfo.rawValue & CGBitmapInfo.byteOrderMask.rawValue
        let defaultOrder = order == CGImageByteOrderInfo.orderDefault.rawValue
        let bigEndian = defaultOrder || order == CGImageByteOrderInfo.order32Big.rawValue
        let littleEndian = order == CGImageByteOrderInfo.order32Little.rawValue
        let alpha = image.alphaInfo
        let offsets: (r: Int, g: Int, b: Int)
        switch image.bitsPerPixel {
        case 24 where alpha == CGImageAlphaInfo.none && defaultOrder:
            offsets = (0, 1, 2)
        case 32 where alpha == .noneSkipLast && bigEndian:
            offsets = (0, 1, 2)
        case 32 where alpha == .noneSkipFirst && bigEndian:
            offsets = (1, 2, 3)
        case 32 where alpha == .noneSkipFirst && littleEndian:
            offsets = (2, 1, 0)
        case 32 where alpha == .noneSkipLast && littleEndian:
            offsets = (3, 2, 1)
        default:
            return nil
        }
        let step = image.bitsPerPixel / 8
        let bytesPerRow = image.bytesPerRow
        guard bytesPerRow >= width * step,
              let data = image.dataProvider?.data,
              CFDataGetLength(data) >= bytesPerRow * (height - 1) + width * step,
              let base = CFDataGetBytePtr(data) else { return nil }
        var pixels = [UInt8](repeating: 255, count: width * height * 4)
        pixels.withUnsafeMutableBufferPointer { destination in
            for y in 0..<height {
                let row = base + y * bytesPerRow
                var d = y * width * 4
                var s = 0
                for _ in 0..<width {
                    destination[d] = row[s + offsets.r]
                    destination[d + 1] = row[s + offsets.g]
                    destination[d + 2] = row[s + offsets.b]
                    d += 4
                    s += step
                }
            }
        }
        return RGBXImage(width: width, height: height, pixels: pixels, colorSpace: colorSpace)
    }

    // MARK: Processing

    /// High-quality (Lanczos) resampling to an exact size, e.g. the 138×100 thumbnail bases.
    static func scaled(_ image: RGBXImage, width: Int, height: Int) -> RGBXImage {
        if image.width == width && image.height == height { return image }
        var output = [UInt8](repeating: 255, count: width * height * 4)
        image.pixels.withUnsafeBytes { source in
            output.withUnsafeMutableBytes { destination in
                var src = vImage_Buffer(data: UnsafeMutableRawPointer(mutating: source.baseAddress),
                                        height: vImagePixelCount(image.height), width: vImagePixelCount(image.width),
                                        rowBytes: image.width * 4)
                var dst = vImage_Buffer(data: destination.baseAddress,
                                        height: vImagePixelCount(height), width: vImagePixelCount(width),
                                        rowBytes: width * 4)
                _ = vImageScale_ARGB8888(&src, &dst, nil, vImage_Flags(kvImageHighQualityResampling))
            }
        }
        setOpaque(&output)
        return RGBXImage(width: width, height: height, pixels: output, colorSpace: image.colorSpace)
    }

    /// Applies the 256-entry tone table to R, G and B (X stays 255), using
    /// Accelerate's table look-up so slider drags stay fast in any build.
    static func apply(_ table: [UInt8], to image: RGBXImage) -> RGBXImage {
        precondition(table.count == 256, "tone table must have 256 entries")
        var output = [UInt8](repeating: 255, count: image.pixels.count)
        let status: vImage_Error = image.pixels.withUnsafeBytes { source in
            output.withUnsafeMutableBytes { destination in
                table.withUnsafeBufferPointer { lut in
                    var src = vImage_Buffer(data: UnsafeMutableRawPointer(mutating: source.baseAddress),
                                            height: vImagePixelCount(image.height), width: vImagePixelCount(image.width),
                                            rowBytes: image.width * 4)
                    var dst = vImage_Buffer(data: destination.baseAddress,
                                            height: vImagePixelCount(image.height), width: vImagePixelCount(image.width),
                                            rowBytes: image.width * 4)
                    // Channels in memory order R, G, B, X: the table for the first three, X copied.
                    return vImageTableLookUp_ARGB8888(&src, &dst, lut.baseAddress, lut.baseAddress, lut.baseAddress, nil,
                                                      vImage_Flags(kvImageNoFlags))
                }
            }
        }
        if status != kvImageNoError {
            output = applyPerByte(table, to: image.pixels)
        }
        return RGBXImage(width: image.width, height: image.height, pixels: output, colorSpace: image.colorSpace)
    }

    /// The plain per-byte definition (fallback, and the self-test's reference).
    static func applyPerByte(_ table: [UInt8], to pixels: [UInt8]) -> [UInt8] {
        var output = pixels
        var i = 0
        while i + 3 < output.count {
            output[i] = table[Int(pixels[i])]
            output[i + 1] = table[Int(pixels[i + 1])]
            output[i + 2] = table[Int(pixels[i + 2])]
            output[i + 3] = 255
            i += 4
        }
        return output
    }

    static func cgImage(_ image: RGBXImage) -> CGImage? {
        let data = image.pixels.withUnsafeBufferPointer { Data(buffer: $0) }
        guard let provider = CGDataProvider(data: data as CFData) else { return nil }
        return CGImage(width: image.width, height: image.height, bitsPerComponent: 8, bitsPerPixel: 32,
                       bytesPerRow: image.width * 4, space: image.colorSpace,
                       bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipLast.rawValue),
                       provider: provider, decode: nil, shouldInterpolate: true, intent: .defaultIntent)
    }

    // MARK: Encoding

    static func encoded(_ image: RGBXImage, as format: SaveFormat) throws -> Data {
        switch format {
        case .png:
            return try encodeWithImageIO(image, type: "public.png", properties: [:])
        case .jpeg:
            return try encodeWithImageIO(image, type: "public.jpeg",
                                         properties: [kCGImageDestinationLossyCompressionQuality: 0.95])
        case .bmp:
            return encodeBMP(image)
        }
    }

    private static func encodeWithImageIO(_ image: RGBXImage, type: String, properties: [CFString: Any]) throws -> Data {
        guard let picture = cgImage(image) else { throw ImageError.encodeFailed(type) }
        let output = NSMutableData()
        guard let destination = CGImageDestinationCreateWithData(output as CFMutableData, type as CFString, 1, nil) else {
            throw ImageError.encodeFailed(type)
        }
        CGImageDestinationAddImage(destination, picture, properties as CFDictionary)
        guard CGImageDestinationFinalize(destination) else { throw ImageError.encodeFailed(type) }
        return output as Data
    }

    /// The original's format: 24-bit bottom-up BGR, 54-byte header (BITMAPFILEHEADER +
    /// BITMAPINFOHEADER, header fields as MyDSC wrote them), rows padded to 4 bytes.
    static func encodeBMP(_ image: RGBXImage) -> Data {
        let width = image.width, height = image.height
        let rowSize = (width * 3 + 3) & ~3
        let imageSize = rowSize * height
        var data = Data(count: 54 + imageSize)
        data.withUnsafeMutableBytes { raw in
            let out = raw.bindMemory(to: UInt8.self)
            func put16(_ value: Int, at offset: Int) {
                out[offset] = UInt8(value & 0xff)
                out[offset + 1] = UInt8((value >> 8) & 0xff)
            }
            func put32(_ value: Int, at offset: Int) {
                for k in 0..<4 { out[offset + k] = UInt8((value >> (8 * k)) & 0xff) }
            }
            out[0] = 0x42 // B
            out[1] = 0x4d // M
            put32(54 + imageSize, at: 2)  // bfSize
            put32(0, at: 6)               // bfReserved1/2
            put32(54, at: 10)             // bfOffBits
            put32(40, at: 14)             // biSize
            put32(width, at: 18)          // biWidth
            put32(height, at: 22)         // biHeight (positive = bottom-up)
            put16(1, at: 26)              // biPlanes
            put16(24, at: 28)             // biBitCount
            put32(0, at: 30)              // biCompression = BI_RGB
            put32(imageSize, at: 34)      // biSizeImage
            // biXPelsPerMeter, biYPelsPerMeter, biClrUsed, biClrImportant stay 0.
            image.pixels.withUnsafeBufferPointer { source in
                for y in 0..<height {
                    var s = (height - 1 - y) * width * 4
                    var o = 54 + y * rowSize
                    for _ in 0..<width {
                        out[o] = source[s + 2]
                        out[o + 1] = source[s + 1]
                        out[o + 2] = source[s]
                        o += 3
                        s += 4
                    }
                }
            }
        }
        return data
    }
}
