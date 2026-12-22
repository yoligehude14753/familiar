// 读图数据源（docs/design/portrait.md §A）：mac.screenshots / mac.pictures 两个源。本机挑一小批图，取文字 + 缩图，缩过的图传给 Core
// （POST /v1/ingest/image），文字和元数据作为 image 观察上报；敏感图（ImageSensitive）不传不报，只在水位的 skipped 里计数。
// 这里是纯逻辑：截图 / 照片分类（ImageRules）、敏感规则、扫描与本机已读记录（ImageIndex）、挑图顺序与水位（ImagesSource）；
// 看图片头、取文字、缩图、屏幕尺寸、电量、传图在 IngestImageReader.swift，经闭包注入。
// 只依赖 Foundation（+ IngestCore / IngestDeny / BlockedPaths），可单独编译测试（macos/scripts/test_ingest_images.sh）。
import Foundation

/// 图片头里读出来的：摆正之后的像素尺寸、EXIF 里有没有相机厂商 / 机型
struct ImageProbe {
    var width: Int
    var height: Int
    var camera: Bool
}

/// 一张图取出的文字（一行一行）和原图尺寸
struct ImageText {
    var width: Int
    var height: Int
    var text: String
}

/// 扫到的一张图：id = 路径 sha256 前 24 位（传图的 name、去重键、已读记录都用它），time = 文件创建时间
struct ImageCand {
    var path: String
    var id: String
    var time: Double
}

enum ImageRules {
    static let exts: Set<String> = ["png", "jpg", "jpeg", "heic", "webp", "tiff", "tif"]
    /// 长边小于它的不读（图标、表情）
    static let minSide = 320
    /// 像素数超过它的不读（整张解码要占几百 MB 内存）
    static let maxPixels = 100_000_000
    /// 一张图的文字最多留多少字
    static let maxText = 6000
    /// 一轮最多读几张；两轮至少隔多久（秒）
    static let perRound = 8
    static let interval: TimeInterval = 120
    /// 用电池且电量低于它（%）不读
    static let lowBattery = 30

    static let shotFolders: Set<String> = ["screenshots", "screenshot", "截屏", "截图", "屏幕截图"]
    static let shotPrefixes = ["截屏", "截图", "屏幕截图", "屏幕快照", "screenshot", "screen shot", "cleanshot", "snipaste"]

    static func id(_ path: String) -> String { String(Ingest.sha256(path).prefix(24)) }

    /// 文件名像截屏：「截屏 2026-…」「Screenshot …」「Screen Shot …」「CleanShot …」「截图…」
    static func screenshotName(_ name: String) -> Bool {
        let n = name.lowercased()
        return shotPrefixes.contains { n.hasPrefix($0) }
    }

    /// 在截图文件夹里：用户专门设的系统截图位置（shotDir，任意深度），或直接所在的文件夹叫 Screenshots / 截屏 / 截图
    static func screenshotFolder(_ path: String, shotDir: String?) -> Bool {
        if let d = shotDir, path.hasPrefix(d.hasSuffix("/") ? d : d + "/") { return true }
        let parent = ((path as NSString).deletingLastPathComponent as NSString).lastPathComponent
        return shotFolders.contains(parent.lowercased())
    }

    /// 尺寸等于某块屏幕的像素尺寸、其整数倍（Retina）或竖横互换
    static func matchesScreen(_ w: Int, _ h: Int, screens: [(Int, Int)]) -> Bool {
        for (sw, sh) in screens where sw > 0 && sh > 0 {
            for k in 1...3 where (w == sw * k && h == sh * k) || (w == sh * k && h == sw * k) { return true }
        }
        return false
    }

    /// 截图还是照片（A.2，按顺序）：所在文件夹 → 文件名 → 系统给截屏文件打的标记（tagged）→ 尺寸等于屏幕且没有相机信息 → 其余算照片。
    /// probe 不给 = 还没看过图片头，只凭前三条判断，判不出回 nil
    static func classify(path: String, shotDir: String?, tagged: Bool = false, probe: ImageProbe? = nil, screens: [(Int, Int)] = []) -> String? {
        if screenshotFolder(path, shotDir: shotDir) || screenshotName((path as NSString).lastPathComponent) || tagged { return "screenshot" }
        guard let p = probe else { return nil }
        return !p.camera && matchesScreen(p.width, p.height, screens: screens) ? "screenshot" : "photo"
    }

    /// 接着电源，或电量不低于 lowBattery 才读；台式机没有电池（percent 为 nil）照常读
    static func powerOK(onBattery: Bool, percent: Int?) -> Bool { !(onBattery && (percent ?? 100) < lowBattery) }

    /// [meta] 行是 `k=v; …`：值里的分号和换行换掉，免得文件名把这一行搅乱
    static func clean(_ s: String) -> String {
        s.replacingOccurrences(of: ";", with: ",").replacingOccurrences(of: "\n", with: " ").replacingOccurrences(of: "\r", with: " ")
    }

    static func ms(_ t: Double) -> String { String(Int64((t * 1000).rounded())) }

    /// 图片格式（按扩展名）
    static let mimes: [String: String] = ["png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "heic": "image/heic", "webp": "image/webp", "tiff": "image/tiff", "tif": "image/tiff"]

    /// 文件的原始信息（Core 的 file_origin 认的键，时间秒）：created_at = 文件创建时间（macOS 的 birthtime，取不到用修改时间）、modified_at、size_bytes、mime。
    /// 文件读不到（刚被删）返回空，条目就不带这个键
    static func fileInfo(_ path: String) -> [String: Any] {
        var st = stat()
        guard lstat(path, &st) == 0 else { return [:] }
        let birth = Double(st.st_birthtimespec.tv_sec) + Double(st.st_birthtimespec.tv_nsec) / 1e9
        let mtime = Double(st.st_mtimespec.tv_sec) + Double(st.st_mtimespec.tv_nsec) / 1e9
        var o: [String: Any] = [:]
        if let c = [birth, mtime].first(where: { $0 > 0 }) { o["created_at"] = Int(c) }
        if mtime > 0 { o["modified_at"] = Int(mtime) }
        if st.st_size > 0 { o["size_bytes"] = Int(st.st_size) }
        if let m = mimes[IngestFileRules.ext((path as NSString).lastPathComponent)] { o["mime"] = m }
        return o
    }
}

/// 敏感的不出设备（A.4 最后一条）：取出的文字命中任一条，这张图不传、不上报内容。回命中的是哪一类（同 Core 的 sensitive 取值），没命中回 nil。
/// Core 入库时还会再拦一遍（core/src/pam/ingest/images.py 的 sensitive）；这里的词表不比它少，免得 Core 会删的图先传了出去
enum ImageSensitive {
    private static func re(_ p: String) -> NSRegularExpression { try! NSRegularExpression(pattern: p, options: [.caseInsensitive]) }

    /// 4–8 位数字（数字之间可以隔一个空格：验证码输入框一格一个数字）
    private static let code = #"(?<![0-9])(?:[0-9][ \t]?){3,7}[0-9](?![0-9])"#
    private static let otpWord = #"(?:验证码|校验码|动态码|动态密码|verification code|security code|one[- ]time (?:pass)?code|(?<![a-z])otp(?![a-z]))"#
    /// 「附近」= 中间隔着不超过 24 个非数字的字（取出的文字一行一行，验证码常在下一行）
    private static let otpRE = re(otpWord + #"[^0-9]{0,24}"# + code)
    private static let otpBeforeRE = re(code + #"[^0-9]{0,24}"# + otpWord)
    private static let payRE = re(#"付款码|收款码|收付款|向商家付款|扫一扫付款|出示付款|payment code|pay(?:ment)? qr"#)
    /// 证件页上才有的字样；聊天里提到「护照」「驾驶证」不算（和 Core 的 images.sensitive、Android 的 ImageSensitive 同一套）
    private static let idWordRE = re(#"居民身份证|公民身份号码|签发机关|护照号|passport no|机动车驾驶证|港澳居民来往内地通行证|往来港澳通行证"#)
    private static let idRE = re(#"(?<![0-9a-z])[0-9]{17}[0-9x](?![0-9a-z])"#)
    /// 银行卡号的写法：四位一组（空格或短横隔开）。光是一串连着的、过 Luhn 的数字不算：订单号十个里有一个过得了
    private static let cardRE = re(#"(?<![0-9])[0-9]{4}[ -][0-9]{4}[ -][0-9]{4}[ -][0-9]{4}(?:[ -][0-9]{1,3})?(?![0-9])"#)
    /// 有「卡号 / 银行卡」这类字样时，数字之间随便怎么隔都算
    private static let cardWordRE = re(#"卡号|银行卡|信用卡|储蓄卡|借记卡|有效期|card ?number|valid thru|cardholder"#)
    private static let looseDigitsRE = re(#"(?<![0-9])(?:[0-9][ -]?){12,18}[0-9](?![0-9])"#)
    private static let secretRE = re(#"助记词|私钥|恢复短语|recovery phrase|seed phrase|private key|(?<![a-z])cvv2?(?![a-z])|(?<![a-z])cvc(?![a-z])|安全码[^\n]{0,6}[0-9]{3}"#)

    static func reason(_ text: String) -> String? {
        let s = (text.applyingTransform(.fullwidthToHalfwidth, reverse: false) ?? text).lowercased()
        let ns = s as NSString
        let all = NSRange(location: 0, length: ns.length)
        func hit(_ r: NSRegularExpression) -> Bool { r.firstMatch(in: s, range: all) != nil }
        func card(_ r: NSRegularExpression) -> Bool { r.matches(in: s, range: all).contains { luhn(ns.substring(with: $0.range).filter(\.isNumber)) } }
        if hit(otpRE) || hit(otpBeforeRE) { return "otp" }
        if hit(payRE) { return "payment_code" }
        if hit(idWordRE) || idRE.matches(in: s, range: all).contains(where: { idNumber(ns.substring(with: $0.range)) }) { return "id_doc" }
        if card(cardRE) || (hit(cardWordRE) && card(looseDigitsRE)) { return "bank_card" }
        if hit(secretRE) { return "secret" }
        return nil
    }

    /// 18 位身份证号的校验位（GB 11643：前 17 位加权求和模 11）
    static func idNumber(_ s: String) -> Bool {
        let c = Array(s.uppercased().utf8)
        guard c.count == 18 else { return false }
        let weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
        var sum = 0
        for i in 0..<17 {
            guard c[i] >= 48, c[i] <= 57 else { return false }
            sum += Int(c[i] - 48) * weights[i]
        }
        return c[17] == Array("10X98765432".utf8)[sum % 11]
    }

    /// 银行卡号的 Luhn 校验（13–19 位）：从右往左隔一位乘 2，各位数字之和能被 10 整除
    static func luhn(_ digits: String) -> Bool {
        var sum = 0, double = false
        for ch in digits.utf8.reversed() {
            guard ch >= 48, ch <= 57 else { return false }
            var d = Int(ch - 48)
            if double { d *= 2; if d > 9 { d -= 9 } }
            sum += d
            double.toggle()
        }
        return (13...19).contains(digits.utf8.count) && sum % 10 == 0
    }
}

/// 两个图片源共用：扫出候选图并分好截图 / 照片，记本机「读过哪些」。
/// 已读记录单独存一个文件（{seen: {源: [id]}, kinds: {id: s|p|x}}，权限 0600），不放进水位：水位每轮都要发给 Core，装不下几千个 id。
/// kinds 是看过图片头之后的分类缓存（s 截图 / p 照片 / x 不读：解不开、太小），免得每轮重看一遍
final class ImageIndex {
    struct Snapshot {
        var shots: [ImageCand] = []
        var photos: [ImageCand] = []
        /// 还没分类的张数（一次扫描看图片头有上限）：不为 0 时两个源都不算读到底
        var pending = 0
        /// 要看的文件夹一个都读不了（没给系统授权）
        var denied = false
    }

    let home: String
    let url: URL
    /// 桌面、下载、文档；系统截图位置由 screenshotDir 另给
    var roots: [String]
    var screenshotDir: () -> String? = ImageIndex.systemScreenshotDir
    var blocked: () -> [String] = { [] }
    var probe: (String) -> ImageProbe? = { _ in nil }
    var screens: () -> [(Int, Int)] = { [] }
    var tagged: (String) -> Bool = ImageIndex.screenCaptureTag
    /// 从根目录往下最多进几层
    var maxDepth = 4
    /// 一次扫描最多新看多少张图的头
    var probeCap = 400
    /// 一个文件夹里的照片最多读多少张：全量（不设上限），从新到旧一张一张读。截图同样不限
    var photoDirCap = Int.max
    /// 两个源相继来要：这么久之内不重扫
    var scanTTL: TimeInterval = 60

    private var seen: [String: Set<String>] = [:]
    private var kinds: [String: String] = [:]
    private var last: (at: Date, snap: Snapshot)?
    private let lock = NSLock()

    init(home: String = NSHomeDirectory(), url: URL) {
        let h = (home as NSString).standardizingPath
        self.home = h
        self.url = url
        roots = ["Desktop", "Downloads", "Documents"].map { h + "/" + $0 }
        guard let d = try? Data(contentsOf: url), let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else { return }
        seen = (o["seen"] as? [String: [String]] ?? [:]).mapValues(Set.init)
        kinds = o["kinds"] as? [String: String] ?? [:]
    }

    /// `defaults read com.apple.screencapture location`；没设回 nil（系统默认存桌面）
    static func systemScreenshotDir() -> String? {
        guard let s = CFPreferencesCopyAppValue("location" as CFString, "com.apple.screencapture" as CFString) as? String, !s.isEmpty else { return nil }
        return ((s as NSString).expandingTildeInPath as NSString).standardizingPath
    }

    /// 系统截屏存下来的文件带扩展属性 kMDItemIsScreenCapture，改了名也还在
    static func screenCaptureTag(_ path: String) -> Bool { getxattr(path, "com.apple.metadata:kMDItemIsScreenCapture", nil, 0, 0, 0) > 0 }

    // MARK: 已读记录

    func seen(_ source: String) -> Set<String> { lock.lock(); defer { lock.unlock() }; return seen[source] ?? [] }

    /// Core 收下这一批之后：read 记为已读，dropped（解不开、太小）以后不再看
    func commit(_ source: String, read: [String], dropped: [String]) {
        guard !read.isEmpty || !dropped.isEmpty else { return }
        lock.lock()
        seen[source, default: []].formUnion(read)
        for id in dropped { kinds[id] = "x" }
        if !dropped.isEmpty { last = nil }
        lock.unlock()
        save()
    }

    /// Core 侧水位为空（换了 Core）：清掉这个源读过哪些，从最近的重新读起。用户删掉这个源读到的内容时 Core 不清水位
    func reset(_ source: String) {
        lock.lock(); seen[source] = nil; lock.unlock()
        save()
    }

    private func save() {
        lock.lock()
        let o: [String: Any] = ["seen": seen.mapValues { $0.sorted() }, "kinds": kinds]
        lock.unlock()
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true,
                                                 attributes: [.posixPermissions: 0o700])
        if let d = try? JSONSerialization.data(withJSONObject: o, options: [.sortedKeys]) {
            try? d.write(to: url, options: .atomic)
            try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
        }
    }

    // MARK: 扫描

    /// 用户专门设的截图位置：设了、且不是桌面 / 下载 / 文档本身（否则那里的图不能都算截图）
    func dedicatedShotDir() -> String? {
        guard let d = screenshotDir(), !roots.contains(d) else { return nil }
        return d
    }

    /// 一个目录：图片文件记下来（路径 → 创建时间），子目录在层数之内往下走。不进隐藏目录、依赖 / 构建目录、App 包与「照片」图库
    /// （IngestFileRules.skipDir）、文档包、代码仓库（有 .git）、硬拒绝和用户屏蔽的文件夹；不跟符号链接；还在云上没下载的文件不碰。
    /// 类型取 readdir 给的，只对图片文件 lstat（桌面下几万个别的文件不逐个查）。回 false = 读不了
    @discardableResult
    private func walk(_ dir: String, depth: Int, blocked bl: [String], into out: inout [String: Double]) -> Bool {
        guard let d = opendir(dir) else { return false }
        var dirs: [String] = [], files: [String] = [], repo = false
        while let e = readdir(d) {
            let n = withUnsafeBytes(of: &e.pointee.d_name) { String(cString: $0.bindMemory(to: CChar.self).baseAddress!) }
            if n == ".git" { repo = true }
            if IngestFileRules.hidden(n) { continue }  // 含 . 和 ..
            var type = Int32(e.pointee.d_type)
            if type == DT_UNKNOWN {
                var st = stat()
                if lstat(dir + "/" + n, &st) == 0 { type = st.st_mode & S_IFMT == S_IFDIR ? DT_DIR : st.st_mode & S_IFMT == S_IFREG ? DT_REG : type }
            }
            if type == DT_DIR { dirs.append(n) } else if type == DT_REG, ImageRules.exts.contains(IngestFileRules.ext(n)) { files.append(n) }
        }
        closedir(d)
        if depth > 0, repo { return true }
        for n in files {
            let p = dir + "/" + n
            var st = stat()
            guard lstat(p, &st) == 0, st.st_mode & S_IFMT == S_IFREG, st.st_size > 0,
                  st.st_flags & 0x4000_0000 == 0,  // SF_DATALESS：iCloud 里只有占位、读它会触发下载
                  !IngestDeny.denied(p, home: home) else { continue }
            let birth = Double(st.st_birthtimespec.tv_sec) + Double(st.st_birthtimespec.tv_nsec) / 1e9
            out[p] = birth > 0 ? birth : Double(st.st_mtimespec.tv_sec) + Double(st.st_mtimespec.tv_nsec) / 1e9
        }
        guard depth < maxDepth else { return true }
        for n in dirs where !IngestFileRules.skipDir(n, atHome: false) && !IngestFileRules.docExts.contains(IngestFileRules.ext(n)) {
            let p = dir + "/" + n
            if !IngestDeny.denied(p, home: home, blocked: bl) { walk(p, depth: depth + 1, blocked: bl, into: &out) }
        }
        return true
    }

    /// 扫一遍并分类，各自先近后远。scanTTL 之内直接用上一次的
    func scan(now: Date) -> Snapshot {
        lock.lock()
        if let l = last, abs(now.timeIntervalSince(l.at)) < scanTTL { lock.unlock(); return l.snap }
        var known = kinds
        lock.unlock()
        let bl = blocked()
        let shotDir = dedicatedShotDir()
        var found: [String: Double] = [:]
        var readable = false, exists = false
        for r in [shotDir].compactMap({ $0 }) + roots where FileManager.default.fileExists(atPath: r) {
            exists = true
            if IngestDeny.denied(r, home: home, blocked: bl) { readable = true; continue }  // 用户屏蔽的不算没授权
            if walk(r, depth: 0, blocked: bl, into: &found) { readable = true }
        }
        var snap = Snapshot(denied: exists && !readable)
        let scr = screens()
        var probes = 0
        var fresh: [String: String] = [:]
        var perDir: [String: Int] = [:]
        for (path, time) in found.sorted(by: { $0.value != $1.value ? $0.value > $1.value : $0.key < $1.key }) {
            let c = ImageCand(path: path, id: ImageRules.id(path), time: time)
            var kind = known[c.id]
            if kind == nil, ImageRules.classify(path: path, shotDir: shotDir) != nil { kind = "s" }
            if kind == nil {
                guard probes < probeCap else { snap.pending += 1; continue }
                probes += 1
                if tagged(path) { kind = "s" } else if let p = probe(path), max(p.width, p.height) >= ImageRules.minSide {
                    kind = ImageRules.classify(path: path, shotDir: shotDir, probe: p, screens: scr) == "screenshot" ? "s" : "p"
                } else { kind = "x" }
                fresh[c.id] = kind
                known[c.id] = kind
            }
            if kind == "s" { snap.shots.append(c) } else if kind == "p" {
                let dir = (path as NSString).deletingLastPathComponent
                perDir[dir, default: 0] += 1
                if perDir[dir]! <= photoDirCap { snap.photos.append(c) }  // found 已经先近后远：留下的是每个文件夹最近的
            }
        }
        lock.lock()
        kinds.merge(fresh) { old, _ in old }
        last = (now, snap)
        lock.unlock()
        if !fresh.isEmpty { save() }
        return snap
    }
}

/// 一个图片源：screenshots（type = screenshot）或 pictures（type = photo）。不分回填 / 增量：每次被调度到就读最近的、还没读过的最多
/// perRound 张（新增的图时间最近，自然排在最前），读到底之后只跟新增。两轮的间隔靠 forwardInterval。
/// 水位里只有进度（A.3 第 4 条：done / total / skipped / oldest / newest / state / wait / at）；读过哪些在 ImageIndex
final class ImagesSource: SyncSource {
    let name: String
    let type: String
    let index: ImageIndex
    let forwardInterval: TimeInterval = ImageRules.interval
    let reconcileInterval: TimeInterval = .infinity
    /// 有进行中的回合（IngestFlags.busy）：这一轮不读
    var busy: () -> Bool = { false }
    var powerOK: () -> Bool = { true }
    /// 照片源：截图源还没读到底时让路
    var hold: () -> Bool = { false }
    /// 取文字（本机 Vision）；解不开回 nil
    var read: (String) -> ImageText? = { _ in nil }
    /// 缩图成 JPEG；缩不了回 nil（这张只报文字）
    var shrink: (String) -> Data? = { _ in nil }
    /// 传图：回 Core 给的 raw_ref；Core 嫌大不收回 nil（这张只报文字）；读取已关、网络不通就抛，这一轮停
    var upload: (_ source: String, _ name: String, _ jpeg: Data) throws -> String? = { _, _, _ in nil }

    private var pending: (read: [String], dropped: [String]) = ([], [])
    private var retryAfter = Date.distantPast
    private let lock = NSLock()

    static let progressKeys = ["done", "total", "skipped", "oldest", "newest", "state", "wait"]

    init(name: String, type: String, index: ImageIndex) {
        self.name = name
        self.type = type
        self.index = index
    }

    func available() -> Bool { true }

    private func setPending(_ read: [String], _ dropped: [String]) { lock.lock(); pending = (read, dropped); lock.unlock() }

    /// Core 收下了：这一批才记为已读
    func committed(_ cursor: [String: String]) {
        lock.lock(); let p = pending; pending = ([], []); lock.unlock()
        index.commit(name, read: p.read, dropped: p.dropped)
    }

    func observation(_ c: ImageCand, _ r: ImageText, rawRef: String?) -> Observation {
        let text = String(r.text.trimmingCharacters(in: .whitespacesAndNewlines).prefix(ImageRules.maxText))
        let p = c.path as NSString
        var meta: [String: Any] = [
            "type": type, "name": ImageRules.clean(p.lastPathComponent),
            "album": ImageRules.clean((p.deletingLastPathComponent as NSString).lastPathComponent), "size": "\(r.width)x\(r.height)",
        ]
        if text.isEmpty { meta["ocr"] = "none" }
        // 没传上图的：raw_ref 给个不带 raw: 前缀的占位（Observation 的 raw_ref 不能空），Core 据此知道没有图
        return Observation(kind: "image", observedAt: Date(timeIntervalSince1970: c.time), text: Ingest.redactLinks(text),
                           rawRef: rawRef ?? "file://" + c.id, meta: meta, hashKey: "image:" + c.id, file: ImageRules.fileInfo(c.path))
    }

    func next(_ mode: SyncMode, cursor: [String: String], limit: Int, now: Date) throws -> IngestBatch {
        setPending([], [])
        lock.lock(); let wait = now < retryAfter; lock.unlock()
        if busy() || hold() || wait { return IngestBatch(items: [], cursor: cursor, more: false) }
        var c = cursor
        let at = ImageRules.ms(now.timeIntervalSince1970)
        /// 条件不满足：水位记下在等什么，状态变了才空着上报一次
        func waiting(_ why: String) -> IngestBatch {
            let changed = c["state"] != "waiting" || c["wait"] != why
            c["state"] = "waiting"; c["wait"] = why
            if changed { c["at"] = at }
            return IngestBatch(items: [], cursor: c, more: false, publishEmpty: changed)
        }
        guard powerOK() else { return waiting("charging") }
        let snap = index.scan(now: now)
        if snap.denied {
            // 第一次先把「在等授权」报给 Core，之后按缺权限报错（同别的要完全磁盘访问的源，运行时据此引导）
            if c["state"] == "waiting", c["wait"] == "permission" { throw IngestError.permission("full_disk_access") }
            return waiting("permission")
        }
        let all = type == "screenshot" ? snap.shots : snap.photos
        let seen = index.seen(name)
        let unread = all.filter { !seen.contains($0.id) }
        let source = Ingest.contract(name).id
        var items: [Observation] = [], read: [ImageCand] = [], dropped: [String] = [], skipped = 0
        for cand in unread.prefix(max(0, min(limit, ImageRules.perRound))) {
            guard let r = self.read(cand.path), max(r.width, r.height) >= ImageRules.minSide else { dropped.append(cand.id); continue }
            if ImageSensitive.reason(r.text) != nil { skipped += 1; read.append(cand); continue }
            var ref: String?
            if let jpeg = shrink(cand.path) {
                do { ref = try upload(source, cand.id, jpeg) } catch {
                    // 传不上去：这一轮到此为止，这一批都不记已读；过一个间隔再试，免得每轮都重新取一遍文字
                    lock.lock(); retryAfter = now.addingTimeInterval(ImageRules.interval); lock.unlock()
                    throw (error as? IngestError) ?? IngestError.failed("image_upload_failed")
                }
            }
            items.append(observation(cand, r, rawRef: ref))
            read.append(cand)
        }
        setPending(read.map(\.id), dropped)
        let remaining = unread.count - read.count - dropped.count
        let total = all.count - dropped.count
        c["total"] = String(total)
        c["done"] = String(total - remaining)
        c["skipped"] = String((Int(cursor["skipped"] ?? "") ?? 0) + skipped)
        if let lo = read.map(\.time).min() { c["oldest"] = ImageRules.ms(min(lo, (Ingest.epoch(cursor["oldest"]) ?? .infinity) / 1000)) }
        if let hi = read.map(\.time).max() { c["newest"] = ImageRules.ms(max(hi, (Ingest.epoch(cursor["newest"]) ?? 0) / 1000)) }
        c["state"] = remaining == 0 && snap.pending == 0 ? "done" : "reading"
        c["wait"] = nil
        let changed = Self.progressKeys.contains { c[$0] != cursor[$0] }
        if changed || !items.isEmpty { c["at"] = at }
        return IngestBatch(items: items, cursor: c, more: false, publishEmpty: changed)
    }
}
