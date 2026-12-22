// 相册 → ios.photos（docs/design/ios-node.md §2，规则在 FamiliarKit PhotoPlan）：前台和后台刷新时读一批（≤ 20 张，先近后远）；
// 本机 Vision 取文字 → 敏感的不出设备 → 缩到长边 1568 的 JPEG（≤ 3 MB）POST /v1/ingest/image → sources.publish，Core 收下才记已读。
// 只在 iPhone 本机的照片（iCloud 里没下载的不拉）；低电量模式不读；两轮至少隔 10 分钟。
import Photos
import UIKit
@preconcurrency import Vision

@MainActor
final class PhotosNode: NodeCapability {
    static let shared = PhotosNode()

    private let seen: PhotoSeen
    private var running = false
    private let nextKey = "node.photos.next"

    private init() {
        let dir = (FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first ?? FileManager.default.temporaryDirectory)
            .appendingPathComponent("node", isDirectory: true)
        seen = PhotoSeen(url: dir.appendingPathComponent("photos.json"))
    }

    var commands: [[String: Any]] { [] }
    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] { throw NodeError.unsupported(command) }

    var granted: Bool? {
        switch PHPhotoLibrary.authorizationStatus(for: .readWrite) {
        case .notDetermined: return nil
        case .authorized, .limited: return true
        default: return false
        }
    }

    var permissions: [String: String] { ["photos": granted == nil ? "not_determined" : granted! ? "granted" : "denied"] }

    func requestAccess() async {
        _ = await PHPhotoLibrary.requestAuthorization(for: .readWrite)
        DataSync.shared.permissionsChanged()
    }

    // MARK: 一轮

    func round(_ link: CoreLink) async {
        guard !running, granted == true, !ProcessInfo.processInfo.isLowPowerModeEnabled else { return }
        let now = Date()
        guard now.timeIntervalSince1970 >= UserDefaults.standard.double(forKey: nextKey) else { return }
        running = true
        defer { running = false }
        UserDefaults.standard.set(now.addingTimeInterval(PhotoPlan.gap).timeIntervalSince1970, forKey: nextKey)
        seen.bind(owner: Store.corePub ?? Store.ownerID)
        do { try await work(link) } catch { NSLog("读照片这一轮停了：\(error.localizedDescription)") }
    }

    private func work(_ link: CoreLink) async throws {
        let src = PhotoPlan.source
        let listed = try await link.request("sources.list", [:])
        let row = (listed["sources"] as? [[String: Any]] ?? []).first { $0["source"] as? String == src }
        guard let row, row["read_enabled"] as? Bool == true else { return }
        if row["cursor"] is NSNull || row["cursor"] == nil, seen.count > 0 { seen.clear() }  // 用户在数据源页删了读到的内容：从最近的重新读

        let assets = fetchAssets()
        let all = assets.map(\.0)
        let pick = PhotoPlan.pick(all, seen: seen.names)
        let byID = Dictionary(assets.map { ($0.0.id, $0.1) }, uniquingKeysWith: { a, _ in a })
        let base = uploadBase(link)
        var items: [[String: Any]] = [], marks: [(String, String)] = []
        for a in pick {
            guard !Task.isCancelled, let ph = byID[a.id] else { break }
            let n = PhotoPlan.name(a.id)
            guard let img = await image(ph, a) else { continue }  // 只在 iCloud 里的：这轮跳过，不记
            let text = await Self.ocr(img)
            if ImageSensitive.reason(text) != nil { marks.append((n, "s")); continue }
            var ref: String?
            if !PhotoPlan.tooLong(a.width, a.height), let base, let jpeg = Self.jpeg(img) {
                switch await upload(base, name: n, jpeg) {
                case .ok(let r): ref = r
                case .off: return  // 读取关了
                case .skip: break  // 太大：只报文字
                case .fail: break
                }
            }
            if text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && ref == nil { marks.append((n, "x")); continue }
            items.append(PhotoPlan.item(a, ocr: text, rawRef: ref))
            marks.append((n, "r"))
        }
        let done = seen.names.union(marks.map(\.0))
        let total = all.filter { max($0.width, $0.height) >= PhotoPlan.minEdge }
        let left = total.filter { !done.contains(PhotoPlan.name($0.id)) }.count
        let readDates = pick.filter { p in marks.contains { $0.0 == PhotoPlan.name(p.id) } }.map(\.created)
        let cur = PhotoPlan.cursor(total: total.count, done: total.count - left, skipped: seen.skipped + marks.filter { $0.1 == "s" }.count,
                                   oldest: readDates.min(), newest: readDates.max(), state: left == 0 ? "done" : "reading", at: Date())
        let r = try await link.request("sources.publish", ["source": src, "device_id": Store.device.nodeID, "items": items, "cursor": cur])
        if (r["cursor"] as? [String: Any])?["at"] as? String == cur["at"] { seen.mark(marks) }
    }

    /// 相册里的图片（不含视频），新的在前
    private func fetchAssets() -> [(PhotoAsset, PHAsset)] {
        let o = PHFetchOptions()
        o.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: false)]
        o.fetchLimit = 5000
        let r = PHAsset.fetchAssets(with: .image, options: o)
        var out: [(PhotoAsset, PHAsset)] = []
        out.reserveCapacity(r.count)
        r.enumerateObjects { a, _, _ in
            out.append((PhotoAsset(id: a.localIdentifier, created: a.creationDate ?? .distantPast, width: a.pixelWidth, height: a.pixelHeight,
                                   screenshot: a.mediaSubtypes.contains(.photoScreenshot)), a))
        }
        return out
    }

    private struct ImgBox: @unchecked Sendable { let value: UIImage? }

    private func image(_ ph: PHAsset, _ a: PhotoAsset) async -> UIImage? {
        let (w, h) = PhotoPlan.fit(a.width, a.height)
        let o = PHImageRequestOptions()
        o.deliveryMode = .highQualityFormat
        o.resizeMode = .exact
        o.isNetworkAccessAllowed = false
        o.isSynchronous = false
        let b: ImgBox = await withCheckedContinuation { c in
            PHImageManager.default().requestImage(for: ph, targetSize: CGSize(width: w, height: h), contentMode: .aspectFit, options: o) { img, info in
                if (info?[PHImageResultIsDegradedKey] as? Bool) == true { return }
                c.resume(returning: ImgBox(value: img))
            }
        }
        return b.value
    }

    /// 中文 + 英文识别，一行一行拼起来
    nonisolated static func ocr(_ img: UIImage) async -> String {
        guard let cg = img.cgImage else { return "" }
        return await withCheckedContinuation { c in
            let req = VNRecognizeTextRequest { r, _ in
                let lines = (r.results as? [VNRecognizedTextObservation] ?? []).compactMap { $0.topCandidates(1).first?.string }
                c.resume(returning: lines.joined(separator: "\n"))
            }
            req.recognitionLevel = .accurate
            req.recognitionLanguages = ["zh-Hans", "en-US"]
            req.usesLanguageCorrection = true
            DispatchQueue.global(qos: .utility).async {
                do { try VNImageRequestHandler(cgImage: cg, orientation: .up).perform([req]) } catch { c.resume(returning: "") }
            }
        }
    }

    /// 质量 0.7，超过 3 MB 再降
    static func jpeg(_ img: UIImage) -> Data? {
        var q: CGFloat = 0.7
        while true {
            guard let d = img.jpegData(compressionQuality: q) else { return nil }
            if d.count <= PhotoPlan.maxBytes || q <= 0.25 { return d.count <= PhotoPlan.maxBytes ? d : nil }
            q -= 0.15
        }
    }

    // MARK: 传图

    /// 传图走 HTTP：中继入口不转 HTTP，换同一台 Core 的公网直连入口；没有就只报文字
    private func uploadBase(_ link: CoreLink) -> String? {
        let u = link.entry.url
        let b = RosterEntry.httpBases(u, known: Store.roster.map(\.url)).first ?? u
        return RosterEntry.isRelay(b) ? nil : (b.hasSuffix("/") ? String(b.dropLast()) : b)
    }

    private enum Upload { case ok(String), off, skip, fail }

    private func upload(_ base: String, name: String, _ jpeg: Data) async -> Upload {
        guard let token = AppModel.shared.auth?.access,
              let url = URL(string: base + "/v1/ingest/image?source=\(PhotoPlan.source)&name=\(name)") else { return .fail }
        var req = URLRequest(url: url, timeoutInterval: 60)
        req.httpMethod = "POST"
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("image/jpeg", forHTTPHeaderField: "Content-Type")
        do {
            let (data, resp) = try await URLSession.shared.upload(for: req, from: jpeg)
            switch (resp as? HTTPURLResponse)?.statusCode ?? 0 {
            case 200: return .ok((try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["raw_ref"] as? String ?? "raw:\(PhotoPlan.source)/\(name).jpg")
            case 409: return .off
            case 413: return .skip
            default: return .fail
            }
        } catch {
            return .fail
        }
    }
}
