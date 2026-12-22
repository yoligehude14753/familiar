// 镜像下载：续传、换源、校验不过重下、服务器不认 Range。用小文件替身代替真镜像（清单从参数传进去）。
import CryptoKit
import Foundation

/// 假的下载站：每个源一份行为
final class FakeHTTP: LinkHTTP, @unchecked Sendable {
    struct Server {
        var files: [String: Data]
        var supportsRange = true
        /// 每次请求最多给这么多字节就断
        var dropAfter: Int? = nil
        var status: Int? = nil
        var down = false
    }
    private let lock = NSLock()
    var servers: [String: Server]
    private(set) var log: [String] = []
    init(_ servers: [String: Server]) { self.servers = servers }

    func append(_ url: URL, from offset: Int64, into file: URL, progress: @escaping @Sendable (Int64) -> Void) async throws -> Int {
        let host = url.host ?? ""
        let name = url.lastPathComponent
        let server: Server? = lock.withLock { log.append("\(host) \(name) @\(offset)"); return servers[host] }
        guard let server, !server.down else { throw URLError(.cannotConnectToHost) }
        if let status = server.status { return status }
        guard let body = server.files[name] else { return 404 }
        let fm = FileManager.default
        if !fm.fileExists(atPath: file.path) { fm.createFile(atPath: file.path, contents: nil) }
        var start = Int(offset)
        var status = 206
        if !server.supportsRange || offset == 0 {
            try Data().write(to: file)
            start = 0
            status = 200
        } else if start >= body.count {
            return 416
        }
        var chunk = body.subdata(in: start..<body.count)
        var dropped = false
        if let n = server.dropAfter, chunk.count > n { chunk = chunk.prefix(n); dropped = true }
        let h = try FileHandle(forWritingTo: file)
        try h.seekToEnd()
        try h.write(contentsOf: chunk)
        try h.close()
        progress(Int64(start + chunk.count))
        if dropped { throw URLError(.networkConnectionLost) }
        return status
    }
}

func pin(_ name: String, _ data: Data) -> DiskImagePin.File {
    DiskImagePin.File(name: name, size: Int64(data.count), sha384: SHA384.hash(data: data).map { String(format: "%02x", $0) }.joined())
}

func tempDir(_ label: String) -> URL {
    let d = FileManager.default.temporaryDirectory.appendingPathComponent("ctl-link-\(label)-\(UUID().uuidString)/ddi", isDirectory: true)
    try? FileManager.default.createDirectory(at: d.deletingLastPathComponent(), withIntermediateDirectories: true)
    return d
}

func diskImageTests() async {
    print("镜像清单")
    eq(DiskImagePin.files.map(\.name), ["BuildManifest.plist", "Image.dmg", "Image.dmg.trustcache", "Image.dmg.cryptex_info", "Image.dmg.root_hash"], "五个文件")
    ok(DiskImagePin.files.allSatisfy { $0.sha384.count == 96 && $0.size > 0 }, "每个文件都写死了大小和 SHA-384")
    ok(DiskImagePin.totalBytes > 15_000_000 && DiskImagePin.totalBytes < 30_000_000, "总共约 20 MB")

    print("下载源配置")
    let cfg = Data(#"{"disk_image_sources":[{"name":"a","base":"https://a.example/x"},{"name":"b","base":"http://b.example/x"}]}"#.utf8)
    eq(LinkConfig.sources(from: cfg).map(\.name), ["a"], "只认 https 的源")
    eq(LinkConfig.sources(from: nil), LinkConfig.defaultSources, "没配置用默认")
    eq(LinkConfig.sources(from: Data("{}".utf8)), LinkConfig.defaultSources, "配置里没有源用默认")
    let bundled = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("ControlLinkConfig.json")
    eq(LinkConfig.sources(from: try? Data(contentsOf: bundled)), LinkConfig.defaultSources, "随包的配置和代码里的默认一致")
    ok(LinkConfig.defaultSources.first?.base.contains(DiskImagePin.upstreamCommit) == true, "第一个源钉在同一个提交")

    let a = Data((0..<5000).map { UInt8($0 % 251) })
    let b = Data("small".utf8)
    let pins = [pin("BuildManifest.plist", b), pin("Image.dmg", a)]
    let files = ["BuildManifest.plist": b, "Image.dmg": a]
    let sources = [DiskImageSource(name: "gh", base: "https://gh.example/ddi"), DiskImageSource(name: "familiar", base: "https://familiar.example/ddi")]
    let noPause: @Sendable (Int) async -> Void = { _ in }

    print("下载：一个源顺利")
    do {
        let dir = tempDir("plain")
        let http = FakeHTTP(["gh.example": .init(files: files)])
        let build = try? await DiskImage.ensure(in: dir, sources: sources, http: http, pins: pins, pause: noPause)
        eq(build, DiskImagePin.build, "下完校验通过")
        ok(DiskImage.verify(dir, pins: pins) != nil, "目录里是校验过的文件")
        ok(!FileManager.default.fileExists(atPath: DiskImage.partialDir(for: dir).path), "半截目录换进去了")
        let again = FakeHTTP([:])
        eq(try? await DiskImage.ensure(in: dir, sources: sources, http: again, pins: pins, pause: noPause), DiskImagePin.build, "已经有了不再下")
        eq(again.log.count, 0, "没发请求")
    }

    print("下载：断了接着续")
    do {
        let dir = tempDir("resume")
        let http = FakeHTTP(["gh.example": .init(files: files, dropAfter: 1500)])
        let build = try? await DiskImage.ensure(in: dir, sources: [sources[0]], http: http, pins: pins, rounds: 5, pause: noPause)
        eq(build, DiskImagePin.build, "每次只给 1500 字节也能下全")
        ok(http.log.contains("gh.example Image.dmg @1500") && http.log.contains("gh.example Image.dmg @3000"), "从断的地方续（Range）")
    }

    print("下载：换源")
    do {
        let dir = tempDir("switch")
        let http = FakeHTTP(["gh.example": .init(files: files, dropAfter: 2000), "familiar.example": .init(files: files)])
        let build = try? await DiskImage.ensure(in: dir, sources: sources, http: http, pins: pins, pause: noPause)
        eq(build, DiskImagePin.build, "第一个源断了换第二个")
        ok(http.log.contains("familiar.example Image.dmg @2000"), "第二个源从第一个源断的地方续")
        let down = FakeHTTP(["gh.example": .init(files: files, down: true), "familiar.example": .init(files: files)])
        eq(try? await DiskImage.ensure(in: tempDir("down"), sources: sources, http: down, pins: pins, pause: noPause), DiskImagePin.build, "第一个源连不上")
        let notFound = FakeHTTP(["gh.example": .init(files: [:]), "familiar.example": .init(files: files)])
        eq(try? await DiskImage.ensure(in: tempDir("404"), sources: sources, http: notFound, pins: pins, pause: noPause), DiskImagePin.build, "第一个源 404")
    }

    print("下载：校验不过")
    do {
        var evil = files; evil["Image.dmg"] = Data(repeating: 0, count: a.count)
        let http = FakeHTTP(["gh.example": .init(files: evil), "familiar.example": .init(files: files)])
        let dir = tempDir("evil")
        eq(try? await DiskImage.ensure(in: dir, sources: sources, http: http, pins: pins, pause: noPause), DiskImagePin.build, "第一个源内容不对，换源从头下")
        ok(http.log.contains("familiar.example Image.dmg @0"), "校验不过的半截删掉从 0 开始")
        let allEvil = FakeHTTP(["gh.example": .init(files: evil)])
        let dir2 = tempDir("allevil")
        var threw = false
        do { _ = try await DiskImage.ensure(in: dir2, sources: [sources[0]], http: allEvil, pins: pins, rounds: 2, pause: noPause) } catch { threw = true }
        ok(threw, "只有坏的源就报错")
        ok(!FileManager.default.fileExists(atPath: dir2.path), "坏文件不会换进镜像目录")
    }

    print("下载：服务器不认 Range")
    do {
        let http = FakeHTTP(["gh.example": .init(files: files, supportsRange: false, dropAfter: 3000), "familiar.example": .init(files: files, supportsRange: false)])
        eq(try? await DiskImage.ensure(in: tempDir("norange"), sources: sources, http: http, pins: pins, pause: noPause), DiskImagePin.build, "回 200 时从头写，不接在半截后面")
    }

    print("下载：所有源都不通")
    do {
        let http = FakeHTTP(["gh.example": .init(files: files, down: true), "familiar.example": .init(files: files, status: 503)])
        let dir = tempDir("none")
        var problem: DiskImage.Problem?
        do { _ = try await DiskImage.ensure(in: dir, sources: sources, http: http, pins: pins, rounds: 2, pause: noPause) } catch { problem = error as? DiskImage.Problem }
        ok(problem != nil, "报 unavailable")
        eq(http.log.filter { $0.hasPrefix("gh.example BuildManifest") }.count, 2, "按轮数重试")
        // 网络恢复后续上，不重下已经好的
        http.servers["familiar.example"] = .init(files: files)
        eq(try? await DiskImage.ensure(in: dir, sources: sources, http: http, pins: pins, pause: noPause), DiskImagePin.build, "恢复后下全")
    }

    print("下载：旧目录里好的文件直接用")
    do {
        let dir = tempDir("reuse")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try? a.write(to: dir.appendingPathComponent("Image.dmg"))
        let http = FakeHTTP(["gh.example": .init(files: files)])
        eq(try? await DiskImage.ensure(in: dir, sources: sources, http: http, pins: pins, pause: noPause), DiskImagePin.build, "补齐缺的")
        ok(!http.log.contains { $0.contains("Image.dmg") }, "大文件没重下")
    }
}
