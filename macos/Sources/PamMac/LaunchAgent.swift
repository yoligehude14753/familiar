// 自家 launchd 登录项（本机核 uk.yoliyoli.pam-solo）的 plist：生成前校验、启动时自愈（FIX-MAC-AGENT）。
//   现场（用户实机取证）：Familiar.app 换了位置（更新走的是「下载 → 替换 → 重开」，上一版还留在别处），
//   plist 里的 ProgramArguments 与 WorkingDirectory 还指着已经不存在的 Core 目录 →
//   launchd 在 spawn 阶段就 chdir 失败（Service could not initialize: Unable to set current working directory … error 0x2）
//   → 退出 78（EX_CONFIG）→ KeepAlive 每 ThrottleInterval（默认 10 s）再来一次，用户机上累计 runs=2276；
//   因为系统每 10 秒重起一个起不来的任务、App 一轮轮跟着重连，看起来像「Familiar 反复请求钥匙串」。
//   为什么只能在壳里修：chdir 失败发生在 exec 之前，run-core / renew-core 里的判断一行都跑不到。
//   分工（写 plist 只有一处真源）：形状与写盘是包内 installer（Core/install-core → macos/scripts/install_core.py，
//   service_plist + write_plist_atomic）；本文件只决定「这条登记还能不能留给 launchd」以及按本 App 的路径重写它。
//   launchctl 与 installer 都从外面注入，macos/scripts/test_launch_agent_heal.sh 用假 HOME + 桩跑，不碰真 launchd。
import Foundation

/// 一条 launchd plist 里我们关心的字段（键名同 install_core.py::service_plist 渲染的那份）
struct LaunchAgentSpec: Equatable {
    let label: String
    /// 这份 plist 是谁写的（install_core.py 写 familiar-desktop；改名前的旧包写旧品牌的值）
    let managedBy: String
    let program: [String]
    let workingDirectory: String?
    let runAtLoad: Bool
    /// plist 里写了 KeepAlive（true，或 {SuccessfulExit: false} 这类字典）：失败之后 launchd 会自己再起
    let keepAlive: Bool
    /// plist 里写的重试间隔；nil = launchd 用默认 10 s（ThrottleInterval 没写）
    let throttleInterval: Int?

    init?(_ plist: [String: Any]) {
        guard let label = plist["Label"] as? String, !label.isEmpty else { return nil }
        self.label = label
        managedBy = plist["PAMManagedBy"] as? String ?? ""
        program = (plist["ProgramArguments"] as? [Any])?.compactMap { $0 as? String } ?? []
        workingDirectory = plist["WorkingDirectory"] as? String
        runAtLoad = (plist["RunAtLoad"] as? NSNumber)?.boolValue ?? (plist["RunAtLoad"] as? Bool) ?? false
        switch plist["KeepAlive"] {
        case let b as NSNumber: keepAlive = b.boolValue
        case let d as [String: Any]: keepAlive = !d.isEmpty
        default: keepAlive = false
        }
        throttleInterval = (plist["ThrottleInterval"] as? NSNumber)?.intValue
    }
}

enum LaunchAgent {
    /// 本 App 写 plist 时用的 PAMManagedBy（install_core.py MANAGER）
    static let manager = "familiar-desktop"
    /// 只接受随包历史表中明确登记的管理者，表缺失时不能据此认领别人的服务。
    static let legacyManagers: Set<String> = {
        guard let url = Bundle.main.resourceURL?.appendingPathComponent("Core/core/src/pam/data/pre_rename_identity.json"),
              let data = try? Data(contentsOf: url),
              let table = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let managers = table["launchd_managers"] as? [String] else { return [] }
        return Set(managers.filter { !$0.isEmpty })
    }()
    /// launchd 没写 ThrottleInterval 时的默认重试间隔（秒）：就是「每 10 秒重试一次」的来源
    static let defaultThrottle = 10

    enum Verdict: Equatable {
        /// 没有这份 plist
        case absent
        /// 有，但不是我们写的（label / PAMManagedBy 不符）：一条都不许碰
        case foreign(String)
        /// 指向的路径都在
        case healthy
        /// 这些路径已经不在了（run-core / 启动脚本 / WorkingDirectory）
        case dead([String])

        var deadPaths: [String] { if case .dead(let p) = self { return p }; return [] }
        var isOurs: Bool { if case .foreign = self { return false }; return true }
    }

    static func spec(at url: URL, fm: FileManager = .default) -> LaunchAgentSpec? {
        guard let data = fm.contents(atPath: url.path),
              let obj = try? PropertyListSerialization.propertyList(from: data, options: [], format: nil),
              let dict = obj as? [String: Any] else { return nil }
        return LaunchAgentSpec(dict)
    }

    /// 这份 plist 算不算我们写的：PAMManagedBy 是本版或改名前的旧品牌
    static func managed(_ value: String) -> Bool {
        let v = value.trimmingCharacters(in: .whitespacesAndNewlines)
        return v == manager || legacyManagers.contains(v)
    }

    /// launchd 真会去执行的绝对路径：ProgramArguments[0]，加上 run-core / 脚本类参数（口径同 install_core.py::startup_args）。
    /// 数据文件、日志、输出文件这类参数一律不算：别人的正常服务只要有个还没创建的输出文件参数，就不能因此被判成起不来。
    static func startupPaths(_ spec: LaunchAgentSpec) -> [String] {
        var out: [String] = []
        for (i, a) in spec.program.enumerated() where a.hasPrefix("/") {
            let name = (a as NSString).lastPathComponent
            if i == 0 || name == "run-core" || [".sh", ".py", ".command"].contains(where: { name.hasSuffix($0) }) {
                out.append(a)
            }
        }
        return out
    }

    /// 这份 plist 里 launchd 真会用、但现在已不存在的路径（口径同 install_core.py::dead_paths）
    static func deadPaths(_ spec: LaunchAgentSpec, fm: FileManager = .default) -> [String] {
        var out = startupPaths(spec).filter { !fm.fileExists(atPath: $0) }
        if let wd = spec.workingDirectory, wd.hasPrefix("/") {
            var isDir: ObjCBool = false
            if !(fm.fileExists(atPath: wd, isDirectory: &isDir) && isDir.boolValue) { out.append(wd) }
        }
        return out
    }

    /// launchd 会多久重试一次（秒）：plist 写了就用写的，没写就是 10 s。KeepAlive 一旦配上死路径，
    /// 这个值就是「每 10 秒一次、永不停止」的节拍（install_core.py 现在写 60，run-core 遇配置错误时 exit 0 停掉重试）。
    static func retryInterval(_ spec: LaunchAgentSpec) -> Int { spec.throttleInterval ?? defaultThrottle }

    static func verdict(at url: URL, label: String, fm: FileManager = .default) -> Verdict {
        guard let spec = spec(at: url, fm: fm) else {
            return fm.fileExists(atPath: url.path) ? .foreign("plist 读不出来（不是合法的 launchd plist）") : .absent
        }
        guard spec.label == label, managed(spec.managedBy) else {
            let who = spec.managedBy.isEmpty ? "缺 PAMManagedBy" : spec.managedBy
            return .foreign("label / PAMManagedBy 不是我们的（\(spec.label) / \(who)）")
        }
        let dead = deadPaths(spec, fm: fm)
        return dead.isEmpty ? .healthy : .dead(dead)
    }
}

/// 自愈一件事：指向死路径的自家登记不许留给 launchd。
///   1) 先 bootout：10 秒一次的重试必须在动文件之前停住；
///   2) 本 App 的 Core 就绪 → 让包内 installer 按当前路径原子重写并重新登记（写 plist 的唯一真源）；
///   3) Core 没就绪、或 installer 不肯写 → 把坏 plist 挪成 .dead-<时间戳>（不删，留证据、能回滚）。
/// 只动「label 是我们的、PAMManagedBy 也是我们的」那一份；别人的一条都不碰。
enum LaunchAgentRepair {
    enum Outcome: Equatable {
        case absent
        case healthy
        case foreign(String)
        /// 已按本 App 的 Core 路径重写并重新登记
        case rewritten([String])
        /// 已 bootout 并把坏 plist 挪走（当前 App 的 Core 还没就绪 / installer 没能重写）
        case dropped([String])
        /// bootout 做了，但文件挪不走（权限问题）：留给上层提示用户手动处理
        case stuck([String])
    }

    struct Result: Equatable {
        let outcome: Outcome
        let bootedOut: Bool
        let aside: URL?
    }

    static func run(label: String, plist: URL, domain: String, coreReady: Bool,
                    launchctl: (_ verb: String, _ args: [String]) -> Bool,
                    rewrite: () throws -> Bool,
                    fm: FileManager = .default, now: Date = Date()) -> Result {
        switch LaunchAgent.verdict(at: plist, label: label, fm: fm) {
        case .absent:
            return Result(outcome: .absent, bootedOut: false, aside: nil)
        case .foreign(let why):
            return Result(outcome: .foreign(why), bootedOut: false, aside: nil)
        case .healthy:
            return Result(outcome: .healthy, bootedOut: false, aside: nil)
        case .dead(let dead):
            // ① 先把重试停住：不改文件就 bootout，launchd 不会再 spawn 这个任务
            let bootedOut = launchctl("bootout", [domain + "/" + label])
            // ② 这个 App 的 Core 就绪才重写（installer 自己 bootout + bootstrap）；写完复查一次，还是死的就别留着
            if coreReady, (try? rewrite()) == true, case .healthy = LaunchAgent.verdict(at: plist, label: label, fm: fm) {
                return Result(outcome: .rewritten(dead), bootedOut: bootedOut, aside: nil)
            }
            // ③ 挪走：KeepAlive 不能留一条指向死路径的登记（否则 10 秒一次、永不停止）
            if let aside = moveAside(plist, fm: fm, now: now) {
                return Result(outcome: .dropped(dead), bootedOut: bootedOut, aside: aside)
            }
            return Result(outcome: .stuck(dead), bootedOut: bootedOut, aside: nil)
        }
    }

    /// 坏 plist 挪成 <名字>.dead-<yyyyMMdd-HHmmss>（同目录，launchd 只认 *.plist 结尾，不会把它当第二个登记）；
    /// 挪不动就删掉：留一个指向死路径的 plist 比留证据更糟。
    static func moveAside(_ plist: URL, fm: FileManager = .default, now: Date = Date()) -> URL? {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyyMMdd-HHmmss"
        let aside = plist.appendingPathExtension("dead-\(f.string(from: now))")
        try? fm.removeItem(at: aside)
        do {
            try fm.moveItem(at: plist, to: aside)
            return aside
        } catch {
            try? fm.removeItem(at: plist)
            return fm.fileExists(atPath: plist.path) ? nil : plist
        }
    }
}

/// W6：plist 缺失（verdict == .absent）时的补写判定——丢的是「曾经绑定本机核」的登录项，不是首次安装。
/// 只有调用方明确允许、且同时满足「bound_local=true（绑的就是本机核）+ 数据目录还在 + 没有退休标记 +
/// 包内 Core 就绪 + plist 确实缺失」才许调用一次 rewrite；首次打开（未绑定）或已切去远端主机
/// （boundLocal=false / 有 RetireMarker）一律不补写，绝不替用户装本机核或写 plist。
/// 纯逻辑：macos/scripts/test_launch_agent_heal.sh 直接编译断言正反例。
enum MissingAgentHeal {
    static func allowed(allow: Bool, boundLocal: Bool, dataExists: Bool, retired: Bool, coreReady: Bool,
                        verdict: LaunchAgent.Verdict) -> Bool {
        guard allow, boundLocal, dataExists, !retired, coreReady else { return false }
        guard case .absent = verdict else { return false }
        return true
    }

    /// 判定通过时最多调用一次 rewrite；返回是否重写成功（不允许 / 不满足条件时一次都不调）
    static func repair(allow: Bool, boundLocal: Bool, dataExists: Bool, retired: Bool, coreReady: Bool,
                       verdict: LaunchAgent.Verdict, rewrite: () throws -> Bool) -> Bool {
        guard allowed(allow: allow, boundLocal: boundLocal, dataExists: dataExists, retired: retired,
                      coreReady: coreReady, verdict: verdict) else { return false }
        return (try? rewrite()) == true
    }
}
