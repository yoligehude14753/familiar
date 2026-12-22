// 读图要用系统框架的那几步（docs/design/portrait.md §A.1「取文字在哪做」）：看图片头（尺寸、有没有相机信息）、Vision 取文字（和 fs.ocr 同一套）、
// 缩图成 JPEG、本机屏幕的像素尺寸、电量、把缩过的图传给 Core。原图不出这台 Mac；出去的只有缩过的图和 IngestImages 放行的文字。
// 挑哪些图、敏感判断、水位在 IngestImages.swift（纯逻辑），这里的函数经闭包注入给它（IngestRuntime）。
import CoreGraphics
import Foundation
import ImageIO
import IOKit.ps
import UniformTypeIdentifiers
import Vision

enum ImageReader {
    static let languages = ["zh-Hans", "en-US"]
    /// 缩图：长边、JPEG 质量、Core 收的上限（A.3 第 2 条）
    static let maxSide = 1568
    static let quality = 0.7
    static let maxBytes = 3 * 1024 * 1024

    /// Vision 文字识别（fs.ocr 和读图共用）：默认简体中文 + 英文、精确模式；回的每一行按从上到下的顺序
    static func recognize(_ handler: VNImageRequestHandler, languages: [String] = languages, fast: Bool = false) throws -> [VNRecognizedTextObservation] {
        let req = VNRecognizeTextRequest()
        req.recognitionLevel = fast ? .fast : .accurate
        req.usesLanguageCorrection = true
        req.recognitionLanguages = languages
        try handler.perform([req])
        return req.results ?? []
    }

    /// 只读图片头，不解码：摆正之后的像素尺寸、EXIF 里有没有相机厂商 / 机型。不是图片回 nil
    static func probe(_ path: String) -> ImageProbe? {
        guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
              let p = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString: Any],
              var w = p[kCGImagePropertyPixelWidth] as? Int, var h = p[kCGImagePropertyPixelHeight] as? Int, w > 0, h > 0 else { return nil }
        if let o = p[kCGImagePropertyOrientation] as? Int, o >= 5 { swap(&w, &h) }  // 5–8 是转了 90°存的
        let tiff = p[kCGImagePropertyTIFFDictionary] as? [CFString: Any] ?? [:]
        let named = [kCGImagePropertyTIFFMake, kCGImagePropertyTIFFModel].contains { !((tiff[$0] as? String) ?? "").trimmingCharacters(in: .whitespaces).isEmpty }
        return ImageProbe(width: w, height: h, camera: named)
    }

    /// 取文字，一行一行拼起来。解不开、像素太多回 nil；太小的不费这个劲，文字给空（ImagesSource 按尺寸不读它）
    static func text(_ path: String) -> ImageText? {
        guard let p = probe(path), p.width * p.height <= ImageRules.maxPixels else { return nil }
        guard max(p.width, p.height) >= ImageRules.minSide else { return ImageText(width: p.width, height: p.height, text: "") }
        guard let lines = try? recognize(VNImageRequestHandler(url: URL(fileURLWithPath: path), options: [:])) else { return nil }
        return ImageText(width: p.width, height: p.height, text: lines.compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n"))
    }

    /// 缩成长边 ≤ maxSide 的 JPEG（按 EXIF 摆正；透明处垫白）。超过 Core 的上限再压一档，还超就不传（回 nil）
    static func jpeg(_ path: String, maxSide: Int = maxSide) -> Data? {
        guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil) else { return nil }
        let opts: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: maxSide,
        ]
        guard let img = CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary) else { return nil }
        for q in [quality, 0.5] {
            let out = NSMutableData()
            guard let dst = CGImageDestinationCreateWithData(out, UTType.jpeg.identifier as CFString, 1, nil) else { return nil }
            let white = CGColor(red: 1, green: 1, blue: 1, alpha: 1)
            CGImageDestinationAddImage(dst, img, [kCGImageDestinationLossyCompressionQuality: q, kCGImageDestinationBackgroundColor: white] as CFDictionary)
            guard CGImageDestinationFinalize(dst) else { return nil }
            if out.length <= maxBytes { return out as Data }
        }
        return nil
    }

    /// 每块屏幕的尺寸：点数和像素数各一份（Retina 屏截出来的是像素数）
    static func screens() -> [(Int, Int)] {
        var n: UInt32 = 0
        var ids = [CGDirectDisplayID](repeating: 0, count: 16)
        guard CGGetActiveDisplayList(UInt32(ids.count), &ids, &n) == .success else { return [] }
        var out: [(Int, Int)] = []
        for id in ids.prefix(Int(n)) {
            guard let m = CGDisplayCopyDisplayMode(id) else { continue }
            out.append((m.width, m.height))
            if m.pixelWidth != m.width { out.append((m.pixelWidth, m.pixelHeight)) }
        }
        return out
    }

    /// 用电池且电量低于 ImageRules.lowBattery 时不读；没有电池的机器、读不到电源信息都照常读
    static func powerOK() -> Bool {
        guard let info = IOPSCopyPowerSourcesInfo()?.takeRetainedValue(),
              let list = IOPSCopyPowerSourcesList(info)?.takeRetainedValue() as? [CFTypeRef] else { return true }
        for ps in list {
            guard let d = IOPSGetPowerSourceDescription(info, ps)?.takeUnretainedValue() as? [String: Any],
                  d[kIOPSTypeKey] as? String == kIOPSInternalBatteryType else { continue }
            let cur = d[kIOPSCurrentCapacityKey] as? Int, cap = d[kIOPSMaxCapacityKey] as? Int
            let percent = cur.flatMap { c in cap.flatMap { $0 > 0 ? c * 100 / $0 : nil } }
            if !ImageRules.powerOK(onBattery: d[kIOPSPowerSourceStateKey] as? String == kIOPSBatteryPowerValue, percent: percent) { return false }
        }
        return true
    }

    private final class Reply: @unchecked Sendable { var code = 0; var body = Data() }

    /// 传图（A.3 第 2 条）：POST <基址>/v1/ingest/image?source=&name=，body 是 JPEG。同步等结果——调用方在摄取的后台任务里，不在主线程。
    /// 回 raw_ref；413 / 415（这张 Core 不收）回 nil，这张只报文字；409 读取已关 → unavailable；别的（没连上、没登记、令牌过期）→ failed，这一轮停。
    /// 走 URLSession.shared：连着 Noise 时由 TunnelURLProtocol 改走加密通道（它从 httpBody 取请求体，所以不用 uploadTask）
    static func post(base: String, token: String, source: String, name: String, jpeg: Data) throws -> String? {
        var comps = URLComponents(string: base.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/v1/ingest/image")
        comps?.queryItems = [URLQueryItem(name: "source", value: source), URLQueryItem(name: "name", value: name)]
        guard let url = comps?.url else { throw IngestError.failed("image_upload_0") }
        var req = URLRequest(url: url, timeoutInterval: 60)
        req.httpMethod = "POST"
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("image/jpeg", forHTTPHeaderField: "Content-Type")
        req.httpBody = jpeg
        let reply = Reply()
        let done = DispatchSemaphore(value: 0)
        URLSession.shared.dataTask(with: req) { d, r, _ in
            reply.code = (r as? HTTPURLResponse)?.statusCode ?? 0
            reply.body = d ?? Data()
            done.signal()
        }.resume()
        done.wait()
        switch reply.code {
        case 200:
            guard let ref = (try? JSONSerialization.jsonObject(with: reply.body) as? [String: Any])?["raw_ref"] as? String, !ref.isEmpty else {
                throw IngestError.failed("image_upload_bad_reply")
            }
            return ref
        case 413, 415: return nil
        case 409: throw IngestError.unavailable("read_disabled")
        default: throw IngestError.failed("image_upload_\(reply.code)")  // 0 = 没连上
        }
    }
}
