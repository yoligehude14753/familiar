// 读图数据源（IngestImages.swift）的纯逻辑测试：图片是临时目录里的假文件，取文字 / 缩图 / 传图用假的闭包，不读真实图片、不联网。
// 跑法：bash macos/scripts/test_ingest_images.sh
import Foundation

var fails = 0
func check(_ name: String, _ ok: Bool) {
    if !ok { fails += 1 }
    print(ok ? "ok  " : "FAIL", name)
}

let fm = FileManager.default
let tmp = fm.temporaryDirectory.appendingPathComponent("pam-test-ingest-images-\(UUID().uuidString)")
try! fm.createDirectory(at: tmp, withIntermediateDirectories: true)
defer { try? fm.removeItem(at: tmp) }

func run<T>(_ f: @escaping () async -> T) -> T {
    var out: T?
    let sem = DispatchSemaphore(value: 0)
    Task { out = await f(); sem.signal() }
    sem.wait()
    return out!
}

let unix = Date().timeIntervalSince1970.rounded(.down)  // 整秒：文件时间来回换算不差毫秒
let now = Date(timeIntervalSince1970: unix)

/// 造一个假图片文件：age 秒之前创建
func touch(_ path: String, age: Double) {
    try? fm.createDirectory(atPath: (path as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
    fm.createFile(atPath: path, contents: Data([0x89, 0x50, 0x4E, 0x47]))
    let d = Date(timeIntervalSince1970: unix - age)
    try! fm.setAttributes([.creationDate: d, .modificationDate: d], ofItemAtPath: path)
}

func name(_ o: Observation) -> String { o.meta["name"] as? String ?? "" }

// MARK: 截图还是照片

do {
    let shot = "/Users/u/Pictures/Shots"
    func t(_ path: String, tagged: Bool = false, probe: ImageProbe? = nil, screens: [(Int, Int)] = [(1512, 982), (3024, 1964)]) -> String? {
        ImageRules.classify(path: path, shotDir: shot, tagged: tagged, probe: probe, screens: screens)
    }
    check("分类：系统截图位置里的算截图（多深都算）", t(shot + "/a.png") == "screenshot" && t(shot + "/2026/11/b.jpg") == "screenshot")
    check("分类：文件夹叫 Screenshots / 截屏 的算截图", t("/Users/u/Downloads/Screenshots/a.png") == "screenshot" && t("/Users/u/Desktop/截屏/a.png") == "screenshot")
    for n in ["截屏 2026-11-10 21.03.11.png", "Screenshot 2026-11-10 at 21.03.11.png", "Screen Shot 2021-03-01 at 9.00.00 AM.png",
              "CleanShot 2026-11-10 at 21.03.11@2x.png", "截图20261110210311.jpg", "Screenshot_2026-11-10-21-03-11_com.tencent.mm.jpg"] {
        check("分类：文件名像截屏 \(n)", t("/Users/u/Desktop/" + n) == "screenshot")
    }
    check("分类：普通名字没看图片头之前判不出", t("/Users/u/Desktop/IMG_0001.jpg") == nil && t("/Users/u/Desktop/我的截屏.png") == nil)
    check("分类：系统截屏标记（改过名）算截图", t("/Users/u/Desktop/设计稿.png", tagged: true) == "screenshot")
    check("分类：尺寸等于屏幕、没有相机信息算截图", t("/Users/u/Desktop/a.png", probe: ImageProbe(width: 3024, height: 1964, camera: false)) == "screenshot")
    check("分类：尺寸等于屏幕但有相机信息算照片", t("/Users/u/Desktop/a.jpg", probe: ImageProbe(width: 3024, height: 1964, camera: true)) == "photo")
    check("分类：别的尺寸算照片", t("/Users/u/Desktop/a.jpg", probe: ImageProbe(width: 4032, height: 3024, camera: false)) == "photo")
    check("屏幕尺寸：Retina 倍数、竖横互换", ImageRules.matchesScreen(3024, 1964, screens: [(1512, 982)]) && ImageRules.matchesScreen(982, 1512, screens: [(1512, 982)])
          && ImageRules.matchesScreen(4536, 2946, screens: [(1512, 982)]))
    check("屏幕尺寸：差一个像素、没有屏幕都不算", !ImageRules.matchesScreen(3024, 1963, screens: [(1512, 982)]) && !ImageRules.matchesScreen(3024, 1964, screens: []))
    check("电量：用电池低于 30% 不读", !ImageRules.powerOK(onBattery: true, percent: 29))
    check("电量：用电池 30% 以上、接着电源、没有电池都读",
          ImageRules.powerOK(onBattery: true, percent: 30) && ImageRules.powerOK(onBattery: false, percent: 5) && ImageRules.powerOK(onBattery: false, percent: nil))
    check("名字：路径 sha256 前 24 位，同一路径恒定、符合 Core 的名字规则",
          ImageRules.id("/a/b.png") == String(Ingest.sha256("/a/b.png").prefix(24)) && ImageRules.id("/a/b.png") != ImageRules.id("/a/c.png")
          && ImageRules.id("/a/截屏.png").range(of: "^[A-Za-z0-9_.-]{1,80}$", options: .regularExpression) != nil)
}

// MARK: 敏感规则

do {
    /// 凑一个过 Luhn 的卡号：给前缀补一位校验位
    func luhnFill(_ prefix: String) -> String { (0...9).map { prefix + String($0) }.first(where: ImageSensitive.luhn)! }
    let card = luhnFill("622202123456789")  // 16 位
    let card19 = luhnFill("621700123456789012")
    let grouped = stride(from: 0, to: card.count, by: 4).map { i in String(Array(card)[i..<min(i + 4, card.count)]) }.joined(separator: " ")
    let bad = String(card.dropLast()) + String((Int(String(card.last!))! + 1) % 10)
    let hits: [(String, String, String)] = [
        ("验证码在后面", "【某银行】您的验证码是 482913，5 分钟内有效", "otp"),
        ("验证码在下一行", "请输入验证码\n4 8 2 9 1 3", "otp"),
        ("数字在前", "482913 is your verification code", "otp"),
        ("校验码", "校验码：8841", "otp"),
        ("动态码", "动态码 77120934", "otp"),
        ("OTP", "Your OTP: 5521", "otp"),
        ("全角数字", "验证码：４８２９１３", "otp"),
        ("付款码", "向商家付款\n每分钟自动更新", "payment_code"),
        ("收款码", "我的收款码", "payment_code"),
        ("扫一扫付款", "扫一扫付款", "payment_code"),
        ("Payment code", "Show this Payment Code to the cashier", "payment_code"),
        ("身份证号", "身份号码 11010519491231002X", "id_doc"),
        ("身份证号小写 x", "11010519491231002x", "id_doc"),
        ("居民身份证", "中华人民共和国\n居民身份证", "id_doc"),
        ("公民身份号码", "公民身份号码", "id_doc"),
        ("护照号", "护照号 Passport No. E12345678", "id_doc"),
        ("驾驶证", "中华人民共和国机动车驾驶证", "id_doc"),
        ("有卡号字样、连着写", "卡号 \(card)", "bank_card"),
        ("卡号四位一组", grouped, "bank_card"),
        ("19 位卡号", "储蓄卡 " + card19, "bank_card"),
        ("有卡号字样、隔得乱", "银行卡号 " + card.prefix(6) + " " + card.dropFirst(6), "bank_card"),
        ("助记词", "请按顺序抄写助记词", "secret"),
        ("私钥", "导出私钥", "secret"),
        ("recovery phrase", "Secret Recovery Phrase", "secret"),
        ("private key", "-----BEGIN OPENSSH PRIVATE KEY-----", "secret"),
        ("CVV", "有效期 12/29 CVV 123", "secret"),
    ]
    for (n, text, want) in hits { check("敏感：\(n) → \(want)", ImageSensitive.reason(text) == want) }
    let clean: [(String, String)] = [
        ("普通聊天", "明天下午三点开会，记得带电脑"),
        ("订单金额和日期", "订单金额 ¥1299.00\n下单时间 2026-11-10 21:03"),
        ("手机号", "联系电话 13800138000"),
        ("提到验证码但没有数字", "收不到验证码怎么办"),
        ("验证码离数字很远", "验证码" + String(repeating: "啊", count: 40) + "482913"),
        ("9 位以上的数字不是验证码", "验证码 123456789"),
        ("身份证号校验位不对", "11010519491231002" + "1"),
        ("卡号 Luhn 不过", bad),
        ("聊天里提到护照、驾驶证", "记得带护照和驾驶证"),
        ("一串过 Luhn 的订单号", "订单号 \(card)"),
        ("20 位以上的数字串", card + "12345"),
        ("hotpot 不是 OTP", "hotpot 2026"),
        ("密码这个词本身不算", "忘记密码？点这里重置"),
        ("空", ""),
    ]
    for (n, text) in clean { check("敏感：\(n) 不算", ImageSensitive.reason(text) == nil) }
    check("身份证校验位", ImageSensitive.idNumber("11010519491231002X") && !ImageSensitive.idNumber("110105194912310021") && !ImageSensitive.idNumber("1101051949123100"))
    check("Luhn", ImageSensitive.luhn("4111111111111111") && !ImageSensitive.luhn("4111111111111112") && !ImageSensitive.luhn("411111111111") && !ImageSensitive.luhn(""))
}

// MARK: 扫描：看哪里、认哪些、分类

/// 一套假的家目录 + 图片源；读图的闭包按文件名查表
final class Rig {
    let home: String
    let index: ImageIndex
    let shots: ImagesSource
    let pics: ImagesSource
    /// 文件名 → 取出的文字；没列的给「第 <名字> 张」
    var texts: [String: String] = [:]
    /// 取文字时解不开的、太小的
    var broken: Set<String> = []
    var tiny: Set<String> = []
    var probes: [String: ImageProbe] = [:]
    var readCalls: [String] = []
    var uploads: [(source: String, name: String)] = []
    var uploadFail: (Int) -> Error? = { _ in nil }
    var tooLarge: Set<String> = []

    init(_ dir: String) {
        home = tmp.appendingPathComponent(dir).path
        for d in ["Desktop", "Downloads", "Documents"] { try! fm.createDirectory(atPath: home + "/" + d, withIntermediateDirectories: true) }
        index = ImageIndex(home: home, url: URL(fileURLWithPath: home + "/state/images_seen.json"))
        index.screenshotDir = { nil }
        index.tagged = { _ in false }
        index.screens = { [(1512, 982), (3024, 1964)] }
        index.scanTTL = 0
        shots = ImagesSource(name: "screenshots", type: "screenshot", index: index)
        pics = ImagesSource(name: "pictures", type: "photo", index: index)
        index.probe = { [unowned self] p in self.probes[(p as NSString).lastPathComponent] ?? ImageProbe(width: 800, height: 600, camera: false) }
        for s in [shots, pics] {
            s.read = { [unowned self] p in
                let n = (p as NSString).lastPathComponent
                self.readCalls.append(n)
                if self.broken.contains(n) { return nil }
                if self.tiny.contains(n) { return ImageText(width: 120, height: 90, text: "") }
                return ImageText(width: 3024, height: 1964, text: self.texts[n] ?? "第 \(n) 张")
            }
            s.shrink = { _ in Data([0xFF, 0xD8, 0xFF]) }
            s.upload = { [unowned self] source, name, _ in
                if let e = self.uploadFail(self.uploads.count) { throw e }
                self.uploads.append((source, name))
                return self.tooLarge.contains(name) ? nil : "raw:\(source)/\(name).jpg"
            }
        }
    }

    func id(_ rel: String) -> String { ImageRules.id(home + "/" + rel) }
}

do {
    let r = Rig("scan")
    let h = r.home
    touch(h + "/Desktop/截屏 2026-11-11 10.00.00.png", age: 10)
    touch(h + "/Desktop/IMG_0001.jpg", age: 20)
    touch(h + "/Desktop/full.png", age: 30)
    touch(h + "/Desktop/icon.png", age: 40)
    touch(h + "/Desktop/anim.gif", age: 1)
    touch(h + "/Desktop/clip.mp4", age: 1)
    touch(h + "/Desktop/notes.txt", age: 1)
    touch(h + "/Desktop/.hidden/a.png", age: 1)
    touch(h + "/Desktop/.dot.png", age: 1)
    touch(h + "/Documents/proj/shot.png", age: 1)
    try! fm.createDirectory(atPath: h + "/Documents/proj/.git", withIntermediateDirectories: true)
    touch(h + "/Documents/web/node_modules/pkg/logo.png", age: 1)
    touch(h + "/Downloads/Foo.app/Contents/Resources/icon.png", age: 1)
    touch(h + "/Documents/照片图库.photoslibrary/originals/a.heic", age: 1)
    touch(h + "/Documents/稿子.pages/preview.jpg", age: 1)
    touch(h + "/Documents/a/b/c/d/deep.heic", age: 50)
    touch(h + "/Documents/a/b/c/d/e/too_deep.png", age: 1)
    touch(h + "/Downloads/private/secret.png", age: 1)
    touch(h + "/Downloads/Screenshots/从手机传来的.webp", age: 60)
    touch(h + "/Downloads/scan.TIFF", age: 70)
    touch(h + "/Pictures/Shots/w.jpeg", age: 80)
    touch(h + "/Pictures/other.png", age: 1)
    fm.createFile(atPath: h + "/Desktop/empty.png", contents: Data())
    try! fm.createSymbolicLink(atPath: h + "/Desktop/link.png", withDestinationPath: h + "/Pictures/other.png")
    r.index.screenshotDir = { h + "/Pictures/Shots" }
    r.index.blocked = { [h + "/Downloads/private"] }
    r.probes = ["IMG_0001.jpg": ImageProbe(width: 4032, height: 3024, camera: true), "full.png": ImageProbe(width: 3024, height: 1964, camera: false),
                "icon.png": ImageProbe(width: 64, height: 64, camera: false)]
    let s = r.index.scan(now: now)
    func names(_ c: [ImageCand]) -> [String] { c.map { ($0.path as NSString).lastPathComponent } }
    check("扫描：截图（按名字、按尺寸、截图文件夹、系统截图位置），先近后远",
          names(s.shots) == ["截屏 2026-11-11 10.00.00.png", "full.png", "从手机传来的.webp", "w.jpeg"])
    check("扫描：照片（相机拍的、别的图片），先近后远；深度 4 层以内", names(s.photos) == ["IMG_0001.jpg", "deep.heic", "scan.TIFF"])
    check("扫描：创建时间取到了", abs((s.shots.first?.time ?? 0) - (unix - 10)) < 1)
    check("扫描：都分了类、读得了", s.pending == 0 && !s.denied)
    // 没出现在两个列表里的：图标（太小）、GIF、视频、隐藏的、代码仓库、依赖目录、App 包、照片图库、文档包、太深的、被屏蔽的、扫描范围之外的、空文件、符号链接
    check("扫描：截图位置设成桌面时，桌面上的图不都算截图", {
        r.index.screenshotDir = { h + "/Desktop" }
        let s2 = r.index.scan(now: now)
        return names(s2.photos).contains("IMG_0001.jpg") && r.index.dedicatedShotDir() == nil && !names(s2.shots).contains("w.jpeg")
    }())
    let saved = (try? JSONSerialization.jsonObject(with: Data(contentsOf: r.index.url))) as? [String: Any]
    let kinds = saved?["kinds"] as? [String: String] ?? [:]
    check("扫描：看过图片头的分类记在本机文件里（按 id，不带路径）",
          kinds[r.id("Desktop/icon.png")] == "x" && kinds[r.id("Desktop/full.png")] == "s" && kinds[r.id("Desktop/IMG_0001.jpg")] == "p"
          && !String(decoding: (try? Data(contentsOf: r.index.url)) ?? Data(), as: UTF8.self).contains("Desktop"))
    var probed = 0
    r.index.probe = { _ in probed += 1; return ImageProbe(width: 800, height: 600, camera: false) }
    _ = r.index.scan(now: now)
    check("扫描：分过类的不再看图片头", probed == 0)
    let perm = (try? fm.attributesOfItem(atPath: r.index.url.path))?[.posixPermissions] as? Int
    check("已读记录文件权限 0600", perm == 0o600)

    // 一次扫描看图片头有上限：没看完的先不算，两个源都不算读到底
    let r2 = Rig("cap")
    for i in 0..<5 { touch(r2.home + "/Downloads/p\(i).jpg", age: Double(i + 1)) }
    r2.index.probeCap = 3
    r2.index.scanTTL = 60
    let c1 = r2.index.scan(now: now)
    check("扫描：超出上限的留到下次（先看最近的）", names(c1.photos) == ["p0.jpg", "p1.jpg", "p2.jpg"] && c1.pending == 2)
    let b = try! r2.pics.next(.forward, cursor: [:], limit: 200, now: now.addingTimeInterval(30))
    r2.pics.committed(b.cursor)
    check("扫描：一分钟内两个源共用一次扫描；还有没分类的，读完手上的也不算读到底", b.items.count == 3 && b.cursor["state"] == "reading" && b.cursor["done"] == "3")
    let c2 = r2.index.scan(now: now.addingTimeInterval(61))
    check("扫描：下次接着看完", c2.photos.count == 5 && c2.pending == 0)

    // 一个文件夹里的照片只读最近的 photoDirCap 张（素材堆不逐张读）；截图不限；新增的照片顶掉最旧的
    let r3 = Rig("dircap")
    try! fm.createDirectory(atPath: r3.home + "/Documents/assets", withIntermediateDirectories: true)
    for i in 0..<6 { touch(r3.home + "/Documents/assets/a\(i).jpg", age: Double(i + 10)) }
    for i in 0..<4 { touch(r3.home + "/Desktop/Screenshot 2026-11-0\(i + 1) at 10.00.00.png", age: Double(i + 20)) }
    touch(r3.home + "/Downloads/d0.jpg", age: 5)
    r3.index.photoDirCap = 3
    let d1 = r3.index.scan(now: now)
    check("扫描：一个文件夹的照片只留最近 3 张，别的文件夹不受影响，截图不限",
          names(d1.photos) == ["d0.jpg", "a0.jpg", "a1.jpg", "a2.jpg"] && d1.shots.count == 4)
    touch(r3.home + "/Documents/assets/new.jpg", age: 1)
    check("扫描：新增的照片排最前，顶掉最旧的", names(r3.index.scan(now: now).photos) == ["new.jpg", "d0.jpg", "a0.jpg", "a1.jpg"])

    // 系统截屏标记（真的扩展属性）
    let tagged = r2.home + "/Desktop/改过名的.png"
    touch(tagged, age: 1)
    let v = Data("bplist00\u{09}".utf8)
    _ = v.withUnsafeBytes { setxattr(tagged, "com.apple.metadata:kMDItemIsScreenCapture", $0.baseAddress, v.count, 0, 0) }
    check("系统截屏标记：读扩展属性", ImageIndex.screenCaptureTag(tagged) && !ImageIndex.screenCaptureTag(r2.home + "/Downloads/p0.jpg"))
}

// MARK: 图片源：顺序、一轮上限、水位、敏感跳过、已读记录

do {
    let r = Rig("source")
    let h = r.home
    for i in 0..<10 { touch(h + "/Desktop/截屏 2026-11-11 10.00.0\(i).png", age: Double(10 * (i + 1))) }
    touch(h + "/Desktop/full.png", age: 5)
    touch(h + "/Pictures/Shots/w.png", age: 2000)
    r.index.screenshotDir = { h + "/Pictures/Shots" }
    r.probes = ["full.png": ImageProbe(width: 3024, height: 1964, camera: false)]
    func shot(_ i: Int) -> String { "截屏 2026-11-11 10.00.0\(i).png" }
    r.texts[shot(3)] = "【某银行】您的验证码是 482913"
    r.texts[shot(1)] = ""
    r.texts[shot(2)] = String(repeating: "长", count: 7000)
    r.broken = [shot(5)]

    let b1 = try! r.shots.next(.backfill, cursor: [:], limit: 200, now: now)
    check("一轮最多看 8 张，先近后远（新的在前）", r.readCalls == ["full.png"] + (0...6).map(shot))
    check("这一轮出的观察：敏感的、解不开的不出", b1.items.map(name) == ["full.png", shot(0), shot(1), shot(2), shot(4), shot(6)])
    check("敏感的图没传", r.uploads.count == 6 && !r.uploads.contains { $0.name == r.id("Desktop/" + shot(3)) })
    check("传图：源 id 和名字（路径 sha256 前 24 位）", r.uploads.first?.source == "mac.screenshots" && r.uploads.first?.name == r.id("Desktop/full.png"))
    let c1 = b1.cursor
    check("水位：done 含跳过的、total 不含解不开的、skipped", c1["done"] == "7" && c1["total"] == "11" && c1["skipped"] == "1")
    check("水位：state=reading、没有 wait", c1["state"] == "reading" && c1["wait"] == nil)
    check("水位：oldest / newest / at 是毫秒", c1["oldest"] == ImageRules.ms(unix - 70) && abs((Double(c1["newest"] ?? "") ?? 0) - (unix - 5) * 1000) < 1000
          && c1["at"] == ImageRules.ms(unix))
    check("水位：只有进度键，值都是字符串", Set(c1.keys).isSubset(of: ["done", "total", "skipped", "oldest", "newest", "state", "wait", "at"]))
    check("不分批：more = false（两轮的间隔靠调度）", !b1.more && r.shots.forwardInterval == 120)

    // 观察的形状
    let d = b1.items[0].dict()
    let fid = r.id("Desktop/full.png")
    check("观察：kind / raw_ref / dedup_key", d["kind"] as? String == "image" && d["raw_ref"] as? String == "raw:mac.screenshots/\(fid).jpg"
          && d["dedup_key"] as? String == Ingest.sha256("image:" + fid))
    check("观察：observed_at = 文件创建时间（毫秒）", abs(Double(d["observed_at"] as? Int ?? 0) - (unix - 5) * 1000) < 1000)
    // 文件的原始信息（Core 的 file_origin）：创建时间（birthtime）、修改时间、字节数、格式走结构化的 file 对象，正文和 [meta] 行不动
    let fi = d["file"] as? [String: Any] ?? [:]
    check("观察：file.created_at = 文件创建时间（秒）", fi["created_at"] as? Int == Int(unix - 5))
    check("观察：file.modified_at / size_bytes / mime", fi["modified_at"] as? Int == Int(unix - 5) && fi["size_bytes"] as? Int == 4 && fi["mime"] as? String == "image/png")
    check("观察：file 里只有认得的键、没有路径（不带用户目录）", Set(fi.keys).isSubset(of: ["created_at", "modified_at", "size_bytes", "mime"]))
    check("观察：没带文件信息的（旧调用方）不出 file 键", Observation(kind: "image", observedAt: now, text: "x", rawRef: "file://x").dict()["file"] == nil
          && ImageRules.fileInfo("/nonexistent/none.png").isEmpty)
    check("观察：文字 + [meta] 行（键按字母序）", d["text"] as? String == "第 full.png 张\n[meta] album=Desktop; name=full.png; size=3024x1964; type=screenshot")
    let none = b1.items[2].dict()["text"] as? String ?? ""
    check("观察：没取出字的带 ocr=none", none.hasSuffix("\n[meta] album=Desktop; name=\(shot(1)); ocr=none; size=3024x1964; type=screenshot"))
    let long = (b1.items[3].dict()["text"] as? String ?? "").components(separatedBy: "\n[meta] ")[0]
    check("观察：文字最多 6000 字", long.count == 6000)
    check("观察：敏感图的文字不在任何一条里", !b1.items.contains { $0.text.contains("482913") })

    // Core 收下之前不记已读
    check("没确认之前不记已读", r.index.seen("screenshots").isEmpty)
    r.shots.committed(c1)
    let seen1 = r.index.seen("screenshots")
    check("确认之后记已读（含敏感跳过的，不含解不开的）", seen1.count == 7 && seen1.contains(r.id("Desktop/" + shot(3))) && !seen1.contains(r.id("Desktop/" + shot(5))))
    let disk = (try? JSONSerialization.jsonObject(with: Data(contentsOf: r.index.url))) as? [String: Any]
    check("已读记录落在本机文件里（24 位 id 的集合）", ((disk?["seen"] as? [String: [String]])?["screenshots"] ?? []).sorted() == seen1.sorted()
          && seen1.allSatisfy { $0.count == 24 })
    check("解不开的记成不读", (disk?["kinds"] as? [String: String])?[r.id("Desktop/" + shot(5))] == "x")
    let again = ImageIndex(home: h, url: r.index.url)
    check("重启后已读记录还在", again.seen("screenshots") == seen1)

    // 第二轮：读到底
    r.readCalls = []
    let b2 = try! r.shots.next(.forward, cursor: c1, limit: 200, now: now.addingTimeInterval(120))
    r.shots.committed(b2.cursor)
    check("第二轮接着读更早的", b2.items.map(name) == [shot(7), shot(8), shot(9), "w.png"] && r.readCalls.count == 4)
    check("读到底：state=done、done = total", b2.cursor["state"] == "done" && b2.cursor["done"] == "11" && b2.cursor["total"] == "11" && b2.cursor["skipped"] == "1")
    check("oldest 往前推、newest 不动", b2.cursor["oldest"] == ImageRules.ms(unix - 2000) && b2.cursor["newest"] == c1["newest"])
    check("系统截图位置里的图：album 是所在文件夹", (b2.items.last?.meta["album"] as? String) == "Shots")

    // 读到底之后：没有新图就什么都不报
    r.readCalls = []
    let b3 = try! r.shots.next(.forward, cursor: b2.cursor, limit: 200, now: now.addingTimeInterval(240))
    check("读到底之后没有新图：空批、水位不变、不上报", b3.items.isEmpty && b3.cursor == b2.cursor && !b3.publishEmpty && r.readCalls.isEmpty)

    // 新增的图插到最前面
    touch(h + "/Desktop/Screenshot 2026-11-11 at 12.00.00.png", age: -300)
    let b4 = try! r.shots.next(.forward, cursor: b3.cursor, limit: 200, now: now.addingTimeInterval(360))
    r.shots.committed(b4.cursor)
    check("新增的图下一轮就读", b4.items.map(name) == ["Screenshot 2026-11-11 at 12.00.00.png"] && b4.cursor["done"] == "12" && b4.cursor["total"] == "12"
          && b4.cursor["state"] == "done" && b4.cursor["newest"] == ImageRules.ms(unix + 300))

    // 新增的全是敏感图：没有条目，水位也要报上去
    touch(h + "/Desktop/截图付款.png", age: -400)
    r.texts["截图付款.png"] = "向商家付款"
    let before = r.uploads.count
    let b5 = try! r.shots.next(.forward, cursor: b4.cursor, limit: 200, now: now.addingTimeInterval(480))
    r.shots.committed(b5.cursor)
    check("只有敏感图的一轮：不传、没有条目、skipped 加一、空着上报水位",
          b5.items.isEmpty && r.uploads.count == before && b5.cursor["skipped"] == "2" && b5.cursor["done"] == "13" && b5.publishEmpty)

    // Core 侧水位被清空：清这个源读过哪些，从最近的重新读起
    r.index.commit("pictures", read: ["aaaaaaaaaaaaaaaaaaaaaaaa"], dropped: [])
    r.index.reset("screenshots")
    check("清空：只清这个源的已读记录，落盘", r.index.seen("screenshots").isEmpty && r.index.seen("pictures").count == 1
          && ImageIndex(home: h, url: r.index.url).seen("screenshots").isEmpty)
    r.readCalls = []
    let b6 = try! r.shots.next(.backfill, cursor: [:], limit: 200, now: now.addingTimeInterval(600))
    check("清空之后从最近的重新读起", r.readCalls.first == "截图付款.png" && b6.items.first.map(name) == "Screenshot 2026-11-11 at 12.00.00.png" && b6.cursor["skipped"] == "2")
}

// MARK: 传不上去、Core 不收、太小

do {
    let r = Rig("upload")
    let h = r.home
    for i in 0..<4 { touch(h + "/Desktop/截屏 \(i).png", age: Double(i + 1)) }
    touch(h + "/Desktop/截屏 a; type=photo.png", age: 10)
    r.tiny = ["截屏 3.png"]
    // 网络不通：这一轮停，什么都不记
    r.uploadFail = { $0 == 1 ? IngestError.failed("image_upload_0") : nil }
    var err: IngestError?
    do { _ = try r.shots.next(.backfill, cursor: [:], limit: 200, now: now) } catch { err = error as? IngestError }
    r.shots.committed([:])
    check("传图失败：抛出去，这一轮停", err == .failed("image_upload_0") && r.readCalls == ["截屏 0.png", "截屏 1.png"])
    check("传图失败：不记已读", r.index.seen("screenshots").isEmpty)
    r.uploadFail = { _ in nil }
    r.readCalls = []
    let idle = try! r.shots.next(.backfill, cursor: [:], limit: 200, now: now.addingTimeInterval(30))
    check("传图失败之后一个间隔内不重试（不重新取文字）", idle.items.isEmpty && r.readCalls.isEmpty && idle.cursor.isEmpty && !idle.publishEmpty)
    // 读取已关
    r.uploadFail = { _ in IngestError.unavailable("read_disabled") }
    err = nil
    do { _ = try r.shots.next(.backfill, cursor: [:], limit: 200, now: now.addingTimeInterval(130)) } catch { err = error as? IngestError }
    check("Core 回读取已关：按 unavailable 抛，这一轮停", err == .unavailable("read_disabled"))
    // Core 嫌大不收：这张只报文字
    r.uploadFail = { _ in nil }
    r.tooLarge = [r.id("Desktop/截屏 1.png")]
    r.uploads = []
    let b = try! r.shots.next(.backfill, cursor: [:], limit: 200, now: now.addingTimeInterval(260))
    r.shots.committed(b.cursor)
    let refs = b.items.map { $0.dict()["raw_ref"] as? String ?? "" }
    check("Core 不收的图只报文字：raw_ref 是不带 raw: 的占位", b.items.count == 4 && refs[1] == "file://" + r.id("Desktop/截屏 1.png") && refs[0].hasPrefix("raw:mac.screenshots/"))
    check("太小的（长边 < 320）不读、不传、不算在 total 里", !b.items.map(name).contains("截屏 3.png") && b.cursor["total"] == "4" && b.cursor["done"] == "4" && b.cursor["state"] == "done"
          && !r.uploads.contains { $0.name == r.id("Desktop/截屏 3.png") })
    check("太小的以后不再看", r.index.scan(now: now).shots.count == 4)
    check("[meta] 里的文件名不带分号", (b.items.last?.dict()["text"] as? String ?? "").contains("name=截屏 a, type=photo.png; size="))
    // 缩不了图：只报文字，不调传图
    let r2 = Rig("noshrink")
    touch(r2.home + "/Desktop/截屏 0.png", age: 1)
    r2.shots.shrink = { _ in nil }
    let b2 = try! r2.shots.next(.backfill, cursor: [:], limit: 200, now: now)
    check("缩不了图：只报文字", b2.items.count == 1 && r2.uploads.isEmpty && b2.items[0].rawRef == "file://" + r2.id("Desktop/截屏 0.png"))
}

// MARK: 什么时候不读：有回合、电量低、没授权

do {
    let r = Rig("gates")
    let h = r.home
    touch(h + "/Desktop/截屏 0.png", age: 1)
    var busy = true, power = true
    r.shots.busy = { busy }
    r.shots.powerOK = { power }
    let b0 = try! r.shots.next(.backfill, cursor: [:], limit: 200, now: now)
    check("有进行中的回合：不读、水位不动", b0.items.isEmpty && b0.cursor.isEmpty && r.readCalls.isEmpty && !b0.publishEmpty)
    busy = false; power = false
    let b1 = try! r.shots.next(.forward, cursor: [:], limit: 200, now: now)
    check("用电池且电量低：不读，水位记 waiting / charging 并上报一次", b1.items.isEmpty && r.readCalls.isEmpty && b1.cursor["state"] == "waiting"
          && b1.cursor["wait"] == "charging" && b1.publishEmpty)
    let b2 = try! r.shots.next(.forward, cursor: b1.cursor, limit: 200, now: now.addingTimeInterval(120))
    check("还在等：不重复上报", b2.items.isEmpty && !b2.publishEmpty && b2.cursor == b1.cursor)
    power = true
    let b3 = try! r.shots.next(.forward, cursor: b2.cursor, limit: 200, now: now.addingTimeInterval(240))
    check("接上电源：接着读，wait 清掉", b3.items.count == 1 && b3.cursor["state"] == "done" && b3.cursor["wait"] == nil)

    // 文件夹都读不了（没给系统授权）
    let r2 = Rig("denied")
    touch(r2.home + "/Desktop/截屏 0.png", age: 1)
    r2.index.roots = [r2.home + "/Desktop"]
    try! fm.setAttributes([.posixPermissions: 0o000], ofItemAtPath: r2.home + "/Desktop")
    defer { try? fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: r2.home + "/Desktop") }
    if getuid() != 0 {
        let d1 = try! r2.shots.next(.backfill, cursor: [:], limit: 200, now: now)
        check("没授权：第一次把 waiting / permission 报上去", d1.items.isEmpty && d1.cursor["state"] == "waiting" && d1.cursor["wait"] == "permission" && d1.publishEmpty)
        var err: IngestError?
        do { _ = try r2.shots.next(.forward, cursor: d1.cursor, limit: 200, now: now) } catch { err = error as? IngestError }
        check("没授权：之后按缺完全磁盘访问报错", err == .permission("full_disk_access"))
    }
    let r3 = Rig("blockedroot")
    touch(r3.home + "/Desktop/截屏 0.png", age: 1)
    r3.index.roots = [r3.home + "/Desktop"]
    r3.index.blocked = { [r3.home + "/Desktop"] }
    let s3 = r3.index.scan(now: now)
    check("整个文件夹被用户屏蔽：不读，也不算没授权", s3.shots.isEmpty && !s3.denied)
}

// MARK: 调度：两轮间隔、先截图后照片、水位随上报发给 Core

do {
    let r = Rig("runner")
    let h = r.home
    for i in 0..<9 { touch(h + "/Desktop/截屏 \(i).png", age: Double(i + 1)) }
    for i in 0..<3 { touch(h + "/Downloads/IMG_\(i).jpg", age: Double(i + 1)) }
    let store = IngestCursorStore(url: URL(fileURLWithPath: h + "/state/cursors.json"))
    var shotsOn = true
    r.pics.hold = { shotsOn && store.get("screenshots")["state"] != "done" }
    var sent: [(source: String, count: Int, cursor: [String: String]?)] = []
    let runner = IngestRunner(sources: [r.shots, r.pics], store: store) { id, items, cursor in
        sent.append((id, items.count, cursor))
        return true
    }
    runner.isEnabled = { $0 != "screenshots" || shotsOn }
    runner.batchPause = 0
    check("源 id 与 origin_kind", Ingest.contract("screenshots") == ("mac.screenshots", "image") && Ingest.contract("pictures") == ("mac.pictures", "image"))

    let o1 = run { await runner.runOnce(now: now) }
    check("第一轮：截图读 8 张，照片源不出批", o1["screenshots"] == 8 && o1["pictures"] == 0 && !r.readCalls.contains { $0.hasPrefix("IMG_") })
    let p1 = sent.first { $0.source == "mac.screenshots" }?.cursor ?? [:]
    check("水位随这一批发给 Core：done / total / state", p1["done"] == "8" && p1["total"] == "9" && p1["state"] == "reading" && p1["skipped"] == "0")
    check("发给 Core 的水位里没有逐张的已读记录", p1.values.allSatisfy { $0.count < 40 }
          && Set(p1.keys).subtracting(["done", "total", "skipped", "oldest", "newest", "state", "wait", "at"])
              == ["published", "synced_at", "backfill_done", "forward_at", "reconciled_at"])
    check("本机游标同一份；已读记录在另一个文件", store.get("screenshots")["done"] == "8" && r.index.seen("screenshots").count == 8)

    let n1 = sent.count
    let o2 = run { await runner.runOnce(now: now.addingTimeInterval(60)) }
    check("两轮至少隔 2 分钟：60 秒后不读", o2.isEmpty && sent.count == n1)

    let o3 = run { await runner.runOnce(now: now.addingTimeInterval(121)) }
    check("2 分钟后：截图读完剩下的 1 张，读到底了照片才开始", o3["screenshots"] == 1 && o3["pictures"] == 3 && store.get("screenshots")["state"] == "done")
    let p3 = sent.last { $0.source == "mac.pictures" }?.cursor ?? [:]
    check("照片源的水位", p3["done"] == "3" && p3["total"] == "3" && p3["state"] == "done")
    check("照片观察：type=photo、传到 mac.pictures", r.uploads.last?.source == "mac.pictures"
          && (sent.last { $0.source == "mac.pictures" }?.count == 3))

    let n3 = sent.count
    let o4 = run { await runner.runOnce(now: now.addingTimeInterval(242)) }
    check("都读到底了：没有新图就不上报", o4["screenshots"] == 0 && o4["pictures"] == 0 && sent.count == n3)

    // 新截图进来：照片源这一轮先让路的情形由 hold 决定；截图一轮读完就不挡
    touch(h + "/Desktop/截屏 new.png", age: -500)
    touch(h + "/Downloads/IMG_new.jpg", age: -500)
    let o5 = run { await runner.runOnce(now: now.addingTimeInterval(363)) }
    check("新增的截图和照片：同一轮里先截图后照片", o5["screenshots"] == 1 && o5["pictures"] == 1
          && Array(r.readCalls.suffix(2)) == ["截屏 new.png", "IMG_new.jpg"])

    // 截图没读到底（一轮读不完）时照片不出批
    for i in 0..<9 { touch(h + "/Desktop/截屏 more \(i).png", age: -600 - Double(i)) }
    touch(h + "/Downloads/IMG_later.jpg", age: -700)
    let o6 = run { await runner.runOnce(now: now.addingTimeInterval(484)) }
    check("截图没读到底：照片源这一轮返回空批", o6["screenshots"] == 8 && o6["pictures"] == 0 && store.get("screenshots")["state"] == "reading"
          && !r.readCalls.contains("IMG_later.jpg"))
    // 用户把截图源关了：照片不等它
    shotsOn = false
    let o7 = run { await runner.runOnce(now: now.addingTimeInterval(605)) }
    check("截图源关着：照片照常读", o7["screenshots"] == nil && o7["pictures"] == 1 && r.readCalls.last == "IMG_later.jpg")
}

print(fails == 0 ? "全部通过" : "\(fails) 项失败")
exit(fails == 0 ? 0 : 1)
