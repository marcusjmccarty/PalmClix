import Foundation

/// Brightness and contrast exactly as the original SQDLL.dll applied them
/// (spec §1.3): brightness first, then contrast, folded into one 256-entry
/// table that is applied to every R, G and B byte. All arithmetic is done in
/// Double on the Float-rounded gain/offset, truncating toward zero.
enum ToneMath {
    static let range = -100...100
    static let identity: [UInt8] = (0...255).map { UInt8($0) }

    static func clamp(_ value: Int) -> Int { min(range.upperBound, max(range.lowerBound, value)) }

    private static func byte(_ value: Int) -> UInt8 { UInt8(min(255, max(0, value))) }

    /// `LUT_b[i] = clamp(i + b, 0, 255)`
    static func brightnessLUT(_ b: Int) -> [UInt8] {
        (0...255).map { byte($0 + b) }
    }

    /// `g = float32(1.0 + c * float32(0.01))`, evaluated in Double and rounded to Float.
    static func contrastGain(_ c: Int) -> Double {
        Double(Float(1.0 + Double(c) * Double(Float(0.01))))
    }

    static func contrastLUT(_ c: Int) -> [UInt8] { contrastLUT(gain: contrastGain(c)) }

    static func contrastLUT(gain g: Double) -> [UInt8] {
        if g == 1 { return identity }
        if g == 0 { return [UInt8](repeating: 127, count: 256) }
        var lut = [UInt8](repeating: 0, count: 256)
        if g > 1 {
            let k = Int(((256.0 - 256.0 / g) / 2.0).rounded(.towardZero))
            for i in 0...255 {
                if i < k {
                    lut[i] = 0
                } else if i >= 256 - k {
                    lut[i] = 255
                } else {
                    lut[i] = byte(Int((Double(i - k) * g).rounded(.towardZero)))
                }
            }
        } else {
            let f = Double(Float((256.0 - 256.0 * g) / 2.0))
            for i in 0...255 {
                lut[i] = byte(Int((Double(i) * g + f).rounded(.towardZero)))
            }
        }
        return lut
    }

    /// `T[i] = LUT_c[LUT_b[i]]` (inputs clamped to −100…100).
    static func table(brightness: Int, contrast: Int) -> [UInt8] {
        let lb = brightnessLUT(clamp(brightness))
        let lc = contrastLUT(clamp(contrast))
        return lb.map { lc[Int($0)] }
    }
}

/// The global Image Process settings (the original kept them in
/// sqinfo.ini [DISPLAY]; here they live in UserDefaults).
struct ToneSettings: Equatable {
    var brightness = 0
    var contrast = 0
    /// true = High Quality Mode (VNG base), false = High Speed Mode (bilinear base).
    var highQuality = true

    static let neutral = ToneSettings()
    static let brightnessKey = "PalmClixBrightness"
    static let contrastKey = "PalmClixContrast"
    static let qualityKey = "PalmClixQuality"

    static func load(from defaults: UserDefaults) -> ToneSettings {
        func number(_ key: String) -> Int? { (defaults.object(forKey: key) as? NSNumber)?.intValue }
        return ToneSettings(brightness: ToneMath.clamp(number(brightnessKey) ?? 0),
                            contrast: ToneMath.clamp(number(contrastKey) ?? 0),
                            highQuality: (number(qualityKey) ?? 1) != 0)
    }

    func save(to defaults: UserDefaults) {
        defaults.set(brightness, forKey: Self.brightnessKey)
        defaults.set(contrast, forKey: Self.contrastKey)
        defaults.set(highQuality ? 1 : 0, forKey: Self.qualityKey)
    }

    var table: [UInt8] { ToneMath.table(brightness: brightness, contrast: contrast) }
    var isNeutralTone: Bool { ToneMath.clamp(brightness) == 0 && ToneMath.clamp(contrast) == 0 }
    var qualityName: String { highQuality ? "High Quality" : "High Speed" }
}
