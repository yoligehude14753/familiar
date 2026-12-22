// Adapted from Poki <https://github.com/JosssphZhou/poki> @ 291a904c42930b7b6a5efd3e92235ce97ca07349:
// native/ios/PokiCore/Sources/PokiCore/TextRecognition.swift.
// Copyright (c) 2026 Joseph Zhou and contributors. Licensed under AGPL-3.0-only; see THIRD_PARTY_NOTICES.md.
// Familiar 的改动：回 PictureLine（CGRect）；加一个时限（Vision 第一次在慢机器上要几秒），到点回 nil。
import Foundation
import ImageIO
import Vision

enum TextFromPicture {
    /// 截图里的字，一行一个，`box` 是图的比例（原点左上）。读不了图回 nil，到 `seconds` 还没读完也回 nil。
    static func lines(in image: Data, within seconds: Double) async -> [PictureLine]? {
        await withCheckedContinuation { (done: CheckedContinuation<[PictureLine]?, Never>) in
            let once = Once(done)
            DispatchQueue.global(qos: .userInitiated).async { once.resume(recognize(image)) }
            DispatchQueue.global().asyncAfter(deadline: .now() + max(0.1, seconds)) { once.resume(nil) }
        }
    }

    static func recognize(_ image: Data) -> [PictureLine]? {
        guard let source = CGImageSourceCreateWithData(image as CFData, nil), let picture = CGImageSourceCreateImageAtIndex(source, 0, nil) else { return nil }
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = false
        request.automaticallyDetectsLanguage = true
        do { try VNImageRequestHandler(cgImage: picture, options: [:]).perform([request]) } catch { return nil }
        return (request.results ?? []).compactMap { observation in
            guard let best = observation.topCandidates(1).first, !best.string.isEmpty else { return nil }
            let b = observation.boundingBox
            return PictureLine(text: best.string, box: CGRect(x: b.minX, y: 1 - b.maxY, width: b.width, height: b.height))
        }
    }

    private final class Once: @unchecked Sendable {
        private let lock = NSLock()
        private var continuation: CheckedContinuation<[PictureLine]?, Never>?
        init(_ c: CheckedContinuation<[PictureLine]?, Never>) { continuation = c }
        func resume(_ value: [PictureLine]?) {
            lock.lock(); let c = continuation; continuation = nil; lock.unlock()
            c?.resume(returning: value)
        }
    }
}
