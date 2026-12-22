// 开发者磁盘镜像（Cryptex1 DDI，launcher 的 ddi_dir）：运行时下载，不进仓库和安装包。
// 文件来自 doronz88/DeveloperDiskImage（pymobiledevice3 用的那份），钉在一个提交上；每个文件的大小和 SHA-384
// 写死在这里，哪个下载源来的都按它校验，所以第二个源（我们自己的下载站）不用另外信任。
// 下载能续传（HTTP Range，半截文件留在 <dir>.partial/）、能换源（源列表在 ControlLinkConfig.json）。
// 思路同 Poki native/ios/PokiCore/Sources/PokiCore/DDI.swift（AGPL-3.0-only），这里改成校验值写死 + 续传换源。
import Foundation
#if canImport(CryptoKit)
import CryptoKit
#endif

enum DiskImagePin {
    struct File: Equatable { let name: String; let size: Int64; let sha384: String }

    /// doronz88/DeveloperDiskImage @ dcec53989fa57695c2b3d3e11c2585f4735b2fef，PersonalizedImages/Xcode_iOS_DDI_Cryptex
    static let build = "27B52"
    static let upstreamCommit = "dcec53989fa57695c2b3d3e11c2585f4735b2fef"
    static let files: [File] = [
        File(name: "BuildManifest.plist", size: 804_097,
             sha384: "565df5c2308871121c634151194c626c13c148ee0d6b2f83795386eaabc3c8efb1079e5ed636470a6fa70e605c293f18"),
        File(name: "Image.dmg", size: 17_239_040,
             sha384: "bfc0f37b6aced0dac290b870c7813eb4b2656acaa3e69238ab6af24caeb52581190dd3011f622f61a8f06a31d8ad04a7"),
        File(name: "Image.dmg.trustcache", size: 1_851,
             sha384: "b6a8bbadbd2f90a09215fe6ce61e7ae37eaa4c1914098120ae714bff4095e4a9837c768c925959fbfdb82adc81c000d1"),
        File(name: "Image.dmg.cryptex_info", size: 428,
             sha384: "852a4cf24b6d4b4bf942c31da88bca938f6e5f8b4f661096b80b4411944fa53485f3b2a1ce0f160348bbfa91d9d43b36"),
        File(name: "Image.dmg.root_hash", size: 229,
             sha384: "326e563a2afb2cdb5365f77dc6834b82bcb3982809e8dda2df1416c8887dad295a42d22e28cfbe3703609556ca361b5c"),
    ]
    static var totalBytes: Int64 { files.reduce(0) { $0 + $1.size } }
}

/// 一个下载源：文件地址 = base + "/" + 文件名
struct DiskImageSource: Codable, Equatable {
    var name: String
    var base: String
}

enum LinkConfig {
    /// 配置文件缺了或读不出时用这份
    static let defaultSources = [
        DiskImageSource(name: "github", base: "https://raw.githubusercontent.com/doronz88/DeveloperDiskImage/\(DiskImagePin.upstreamCommit)/PersonalizedImages/Xcode_iOS_DDI_Cryptex"),
        DiskImageSource(name: "familiar", base: "https://familiar.yoliyoli.uk/v1/ddi/\(DiskImagePin.build)"),
    ]

    struct File: Codable { var disk_image_sources: [DiskImageSource]? }

    /// 读 ControlLinkConfig.json；只认 https 的源，一个都没有就用默认
    static func sources(from data: Data?) -> [DiskImageSource] {
        guard let data, let file = try? JSONDecoder().decode(File.self, from: data) else { return defaultSources }
        let ok = (file.disk_image_sources ?? []).filter { URL(string: $0.base)?.scheme == "https" }
        return ok.isEmpty ? defaultSources : ok
    }
}

/// 下载用的传输层（App 里是 URLSession，单测里是假的）。
protocol LinkHTTP: Sendable {
    /// 把 url 从 offset 起的内容追加写进 file（文件不存在就建）。服务器不认 Range 回 200 时，先把 file 清空再从头写。
    /// 返回 HTTP 状态码；中途断了抛错，已写进 file 的留着，下次接着续。
    func append(_ url: URL, from offset: Int64, into file: URL, progress: @escaping @Sendable (Int64) -> Void) async throws -> Int
}

enum DiskImage {
    enum Problem: Error, Equatable {
        /// 所有源都试过了还没下全
        case unavailable(String)
    }

    static func partialDir(for dir: URL) -> URL {
        dir.deletingLastPathComponent().appendingPathComponent(dir.lastPathComponent + ".partial", isDirectory: true)
    }

    /// dir 里的文件都对得上写死的校验值就回 build，否则 nil
    static func verify(_ dir: URL, pins: [DiskImagePin.File] = DiskImagePin.files) -> String? {
        pins.allSatisfy { matches(dir.appendingPathComponent($0.name), $0) } ? DiskImagePin.build : nil
    }

    static func matches(_ url: URL, _ pin: DiskImagePin.File) -> Bool {
        guard size(url) == pin.size else { return false }
        return sha384(url) == pin.sha384
    }

    static func size(_ url: URL) -> Int64 {
        ((try? FileManager.default.attributesOfItem(atPath: url.path))?[.size] as? NSNumber)?.int64Value ?? -1
    }

    static func sha384(_ url: URL) -> String? {
        #if canImport(CryptoKit)
        guard let handle = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? handle.close() }
        var hasher = SHA384()
        while let chunk = try? handle.read(upToCount: 1 << 20), !chunk.isEmpty { hasher.update(data: chunk) }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
        #else
        return nil
        #endif
    }

    /// 确保 dir 里是校验过的镜像，没有就下。按源列表的顺序试，断了换下一个源接着续（内容一样，校验值兜底）；
    /// 校验不过的文件删掉从头下。全部对上后整个目录换进 dir。
    /// - rounds：所有源轮几遍；pause：两遍之间等多久（单测传 0）
    @discardableResult
    static func ensure(in dir: URL, sources: [DiskImageSource], http: LinkHTTP, pins: [DiskImagePin.File] = DiskImagePin.files, rounds: Int = 3,
                       pause: @escaping @Sendable (Int) async -> Void = { round in try? await Task.sleep(nanoseconds: UInt64(round) * 2_000_000_000) },
                       progress: @escaping @Sendable (Int64, Int64) -> Void = { _, _ in }) async throws -> String {
        if let build = verify(dir, pins: pins) { return build }
        let total = pins.reduce(Int64(0)) { $0 + $1.size }
        let fm = FileManager.default
        let partial = partialDir(for: dir)
        try fm.createDirectory(at: partial, withIntermediateDirectories: true)
        var lastError = "no source"
        var doneBefore: Int64 = 0
        for pin in pins {
            let file = partial.appendingPathComponent(pin.name)
            // 旧的 dir 里这个文件是好的就直接拿来
            let old = dir.appendingPathComponent(pin.name)
            if !matches(file, pin), matches(old, pin) {
                try? fm.removeItem(at: file)
                try? fm.copyItem(at: old, to: file)
            }
            var ok = matches(file, pin)
            var round = 0
            while !ok && round < rounds {
                if round > 0 { await pause(round) }
                for source in sources where !ok {
                    if size(file) > pin.size { try? fm.removeItem(at: file) }
                    let have = max(0, size(file))
                    guard let url = URL(string: source.base + "/" + pin.name) else { continue }
                    let base = doneBefore
                    do {
                        let status = try await http.append(url, from: have, into: file) { written in
                            progress(base + written, total)
                        }
                        if !(status == 200 || status == 206 || status == 416) { lastError = "\(source.name) \(pin.name): HTTP \(status)"; continue }
                    } catch {
                        lastError = "\(source.name) \(pin.name): \(error)"
                        // 半截留着，下一个源接着续
                    }
                    if size(file) == pin.size {
                        if sha384(file) == pin.sha384 { ok = true }
                        else { lastError = "\(source.name) \(pin.name): SHA-384 mismatch"; try? fm.removeItem(at: file) }
                    } else if size(file) > pin.size {
                        lastError = "\(source.name) \(pin.name): too large"; try? fm.removeItem(at: file)
                    }
                }
                round += 1
            }
            guard ok else { throw Problem.unavailable(lastError) }
            doneBefore += pin.size
            progress(doneBefore, total)
        }
        try? fm.removeItem(at: dir)
        try fm.moveItem(at: partial, to: dir)
        guard let build = verify(dir, pins: pins) else { throw Problem.unavailable("verify after move") }
        return build
    }
}
