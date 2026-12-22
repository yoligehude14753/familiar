// 一张截图，和给看图模型用的缩小 JPEG。
import CoreGraphics
import Foundation
import ImageIO

struct Screenshot: Sendable {
    var data: Data
    var mime: String
    var pixelWidth: Int
    var pixelHeight: Int
    /// 像素 / 点
    var scale: Double

    /// 读出图的大小；读不出返回 nil。`pointWidth` 是屏幕（或前台 App 区域）的宽，单位点。
    init?(data: Data, pointWidth: Double) {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let props = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              let w = props[kCGImagePropertyPixelWidth] as? Int, let h = props[kCGImagePropertyPixelHeight] as? Int, w > 0, h > 0 else { return nil }
        self.data = data
        let type = CGImageSourceGetType(source) as String? ?? ""
        mime = type.contains("png") ? "image/png" : type.contains("jpeg") ? "image/jpeg" : "application/octet-stream"
        pixelWidth = w
        pixelHeight = h
        scale = pointWidth > 0 ? Double(w) / pointWidth : 1
    }

    /// 缩到最宽 `maxWidth` 像素的 JPEG（不放大）。
    func jpeg(maxWidth: Int, quality: Double) -> Data? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil), maxWidth > 0 else { return nil }
        // 缩略图的上限按长边算：宽缩到 maxWidth 时长边是多少
        let ratio = min(1, Double(maxWidth) / Double(pixelWidth))
        let longest = max(1, Int((Double(max(pixelWidth, pixelHeight)) * ratio).rounded()))
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: longest,
        ]
        guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { return nil }
        let out = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(out, "public.jpeg" as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(dest, image, [kCGImageDestinationLossyCompressionQuality: min(1, max(0, quality))] as CFDictionary)
        guard CGImageDestinationFinalize(dest) else { return nil }
        return out as Data
    }
}
