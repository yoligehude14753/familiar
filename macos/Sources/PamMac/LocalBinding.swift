// 一台设备一个绑定（docs/design/one-core-per-user.md）：Mac 端的纯逻辑，没有 UI、没有网络。同 Core 的 retire.py、web 的 lib/binding.ts。
//   Binding.mismatch：登录响应 / hello_ok / 端口上答话的 host_id 和设备绑定的对不上（任何一边没有都不算）
//   Binding.allowsLocal：本机的 18810 核能不能当回退——只有「设备就绑在它上面」或「设备根本没配别的入口」才行；
//     设备配了服务器（出厂 / 加入链接 / 自选入口）就不再在服务器连不上时悄悄改连本机核（那是另一个 Familiar，数据互不相通）
//   RetireMarker：退休本机核——数据移进 <数据目录>/archive/retired-<时间>/，写 retired.json，不删；pam serve 看到标记不再起（core/src/pam/datalife/retire.py）
// 测试：bash macos/scripts/test_local_binding.sh（只要 swiftc；本次改动在 daheng 上没法跑，见 PR 说明）
import Foundation

enum Binding {
    /// host_id 形状：16 位小写 base32（core/src/pam/identity/keys.py）；不是这个形状的当作没有，不拦
    static func valid(_ id: String) -> Bool {
        id.count == 16 && id.utf8.allSatisfy { ($0 >= 97 && $0 <= 122) || ($0 >= 50 && $0 <= 55) }
    }

    static func mismatch(bound: String, got: String) -> Bool {
        let b = bound.lowercased(), g = got.lowercased()
        return valid(b) && valid(g) && b != g
    }

    /// bound：设备绑定的 host_id（空 = 还没绑定）；localHostID：本机核 /v1/health 报的 host_id（空 = 老核没有这个字段）；
    /// hasOtherEntries：设备有没有别的（非本机核）入口可连。没绑定：没别的入口才许用本机核；绑定了：本机核必须就是绑定的那台，认不出（老核）不接
    static func allowsLocal(bound: String, localHostID: String, hasOtherEntries: Bool) -> Bool {
        if bound.isEmpty { return !hasOtherEntries }
        return valid(localHostID.lowercased()) && !mismatch(bound: bound, got: localHostID)
    }

    /// 起本机核之前：设备绑定的不是本机核（绑定了、又不是经本机回环绑的）就不起，也不在端口被占时去接占着的那个
    static func allowsStartingLocal(bound: String, boundViaLoopback: Bool, hasOtherEntries: Bool) -> Bool {
        bound.isEmpty ? !hasOtherEntries : boundViaLoopback
    }
}

/// 退休标记（和 Core retire.py 同格式：{"v":1,"at":毫秒,"to":host_id,"why":"joined","archive":目录名,"moved":[…]}）
enum RetireMarker {
    static let name = "retired.json"
    static let archive = "archive"
    /// 留在原地的：标记、存档、数据目录锁、持有者信息、日志（同 retire.py STAY）
    static let stay: Set<String> = [name, archive, "core.lock", "core.json", "pam-core.log", "pam-core.pid", "logs"]

    /// 退休标记在不在（只看文件存在，不解析内容：标记损坏也算退休过，不能当成没退休重新装）
    static func exists(in dir: URL, fm: FileManager = .default) -> Bool {
        fm.fileExists(atPath: dir.appendingPathComponent(name).path)
    }

    static func read(_ dir: URL) -> [String: Any]? {
        guard let d = try? Data(contentsOf: dir.appendingPathComponent(name)),
              let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else { return nil }
        return o
    }

    /// 把数据目录里的数据移进存档并写标记；返回存档目录。已退休过不再移（只更新 to）。调用方先确认没有 Core 在用这个数据目录（已停掉服务）
    @discardableResult
    static func retire(_ dir: URL, to: String, now: Date = Date(), fm: FileManager = .default) throws -> URL {
        try fm.createDirectory(at: dir, withIntermediateDirectories: true)
        var archiveName: String
        var moved: [String] = []
        if let existing = read(dir) {
            archiveName = existing["archive"] as? String ?? ""
            moved = existing["moved"] as? [String] ?? []
        } else {
            let f = DateFormatter()
            f.locale = Locale(identifier: "en_US_POSIX")
            f.dateFormat = "yyyyMMdd-HHmmss"
            archiveName = "retired-" + f.string(from: now)
            let dest = dir.appendingPathComponent(archive).appendingPathComponent(archiveName)
            try fm.createDirectory(at: dest, withIntermediateDirectories: true)
            for item in try fm.contentsOfDirectory(atPath: dir.path).sorted() where !stay.contains(item) {
                try fm.moveItem(at: dir.appendingPathComponent(item), to: dest.appendingPathComponent(item))
                moved.append(item)
            }
        }
        let body: [String: Any] = ["v": 1, "at": Int(now.timeIntervalSince1970 * 1000), "to": to, "why": "joined", "archive": archiveName, "moved": moved]
        let data = try JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])
        let marker = dir.appendingPathComponent(name)
        try data.write(to: marker, options: .atomic)
        try? fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: marker.path)
        return dir.appendingPathComponent(archive).appendingPathComponent(archiveName)
    }
}

/// 本机上会常驻的两个 Core（Mac 独立核 / 旧的本地核）：加入了别处的 Familiar 之后，答话的不是绑定的那台就退休它
struct LocalCoreService: Equatable {
    let label: String      // launchd label
    let dataDir: URL
    let port: Int

    static func all(home: URL = FileManager.default.homeDirectoryForCurrentUser, variant: AppVariant = .current) -> [LocalCoreService] {
        [LocalCoreService(label: variant.soloLabel, dataDir: home.appendingPathComponent(variant.soloHome), port: variant.soloPort)]
            + (variant.usesLegacyCore ? [LocalCoreService(label: "uk.yoliyoli.pam-core", dataDir: home.appendingPathComponent(".pam-core"), port: 18810)] : [])
    }

    func plist(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> URL {
        home.appendingPathComponent("Library/LaunchAgents/\(label).plist")
    }

    /// 这条服务的 launchd plist 现在指着的路径还都在吗（LaunchAgent.Verdict）：写 plist / 重装 / 退休之前先问一句。
    /// 指向已经不存在的 .app 时 launchd 每 10 秒重试一次、连 run-core 都跑不到（FIX-MAC-AGENT），
    /// 所以「装好了没」「还能不能动它」都不许只看 plist 在不在，也不许碰 PAMManagedBy 不是我们的那份。
    func agentVerdict(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> LaunchAgent.Verdict {
        LaunchAgent.verdict(at: plist(home: home), label: label)
    }
}

enum LocalRetirePlan {
    /// answers：每个本机核端口上 /v1/health 报的 host_id（nil = 没有答话 / 没有这个字段）。
    /// 只退休「确实在答话、host_id 确实和绑定的不一样」的；认不出的（老核没有 host_id、没在跑）不动——不确定是不是用户的数据，宁可留着
    static func targets(bound: String, answers: [(LocalCoreService, String?)]) -> [LocalCoreService] {
        answers.compactMap { s, host in
            guard let host, Binding.mismatch(bound: bound, got: host) else { return nil }
            return s
        }
    }
}
