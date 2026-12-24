// 「用自己的机器当 Core」首次打开页：标题 + 说明 + 两格表单（服务器一行、密码可不填），点「开始配置」调 model.start(...)。
// 「服务器」一格认 `ssh user@host -p 2222`、`user@host:2222`、`host`、~/.ssh/config 里的别名（parseTarget）；这台 Mac 的密钥能登录就不用填密码。
// 按 model.phase 切换整页：表单 → InstallProgressView（安装进度）→ EnginesView（引擎）→ ReadyView（就绪），后三个在各自文件里。
// 模型接口见 OwnMachineModel.swift（OwnMachineModeling）；测试：bash macos/scripts/test_first_run_view.sh。
import SwiftUI

struct FirstRunView<M: OwnMachineModeling>: View {
    @ObservedObject var model: M

    /// 「服务器」一格解析出来的东西；port / user 是 nil = 用户没写
    struct Target: Equatable {
        let host: String
        let port: Int?
        let user: String?
    }

    /// 表单提交给 model.start 的参数。port / user 是 nil = 不传给 ssh，由它按 ~/.ssh/config 和默认值来
    struct Submission: Equatable {
        let host: String
        let port: Int?
        let user: String?
        let password: String
    }

    /// phase → 整页显示哪个视图（纯函数，测试用）
    enum Route: Equatable { case form, installing, engines, ready }

    /// 没写用户、主机也不是 ~/.ssh/config 里配过的：按 root（和以前的默认一致；不然 ssh 会用这台 Mac 的用户名）
    static var defaultUser: String { "root" }

    @State private var server = ""
    @State private var password = ""
    @State private var agentCopied = false
    @FocusState private var focus: Field?
    private enum Field: Hashable { case server, password }

    var body: some View {
        switch Self.route(phase: model.phase) {
        case .form: form
        case .installing: InstallProgressView(model: model)
        case .engines: EnginesView(model: model)
        case .ready: ReadyView(model: model)
        }
    }

    static func route(phase: OwnMachinePhase) -> Route {
        switch phase {
        case .form: .form
        case .installing: .installing
        case .engines: .engines
        case .ready: .ready
        }
    }

    // MARK: 「服务器」一格

    /// 端口文本 → 端口号；不是 1...65535 的整数返回 nil
    static func parsePort(_ text: String) -> Int? {
        guard let p = Int(text), (1...65535).contains(p) else { return nil }
        return p
    }

    /// 认这些写法：`ssh user@host -p 2222`、`ssh -p 2222 user@host`、`user@host:2222`、`user@host`、`host`、`host:2222`、`[v6]:2222`，
    /// 以及 ~/.ssh/config 里的别名（`ssh mybox` / `mybox`，别名由 ssh 自己解析）。没写的端口、用户是 nil。
    /// 不认的返回 nil：空、端口越界、主机带空格或别的字符、只有 `user@`、-p 以外的 ssh 选项
    static func parseTarget(_ text: String) -> Target? {
        var words = text.split(whereSeparator: \.isWhitespace).map(String.init)
        if words.first == "ssh" { words.removeFirst() }
        var port: Int?, dest: String?
        var i = 0
        while i < words.count {
            let w = words[i]
            if w == "-p" {
                guard i + 1 < words.count, let p = parsePort(words[i + 1]) else { return nil }
                port = p; i += 2
            } else if w.hasPrefix("-p") {
                guard let p = parsePort(String(w.dropFirst(2))) else { return nil }
                port = p; i += 1
            } else {
                guard !w.hasPrefix("-"), dest == nil else { return nil }  // 别的选项不认；两段主机 = 主机里有空格
                dest = w; i += 1
            }
        }
        guard var host = dest else { return nil }
        var user: String?
        if let at = host.lastIndex(of: "@") {
            let u = String(host[..<at])
            guard u.range(of: #"^[A-Za-z0-9_.][A-Za-z0-9_.+$-]*$"#, options: .regularExpression) != nil else { return nil }
            user = u
            host = String(host[host.index(after: at)...])
        }
        // 主机后面的 :端口。IPv6 字面量自己带冒号：写成 [v6]:端口，不带方括号的整段当主机
        var tail: String?
        if host.hasPrefix("["), let close = host.firstIndex(of: "]") {
            let rest = host[host.index(after: close)...]
            guard rest.isEmpty || rest.hasPrefix(":") else { return nil }
            if !rest.isEmpty { tail = String(rest.dropFirst()) }
            host = String(host[host.index(after: host.startIndex)..<close])
        } else if host.filter({ $0 == ":" }).count == 1, let colon = host.firstIndex(of: ":") {
            tail = String(host[host.index(after: colon)...])
            host = String(host[..<colon])
        }
        if let tail {
            guard let p = parsePort(tail) else { return nil }
            if port == nil { port = p }  // 同时写了 -p 以 -p 为准
        }
        guard host.range(of: #"^[A-Za-z0-9_:][A-Za-z0-9_.:%-]*$"#, options: .regularExpression) != nil else { return nil }
        return Target(host: host, port: port, user: user)
    }

    /// ~/.ssh/config 文本 → Host 行里的名字 / 模式。单独的 `*`（全局默认块）和 `!` 开头的排除项不算；不跟 Include
    static func sshConfigHosts(_ config: String) -> [String] {
        config.split(whereSeparator: \.isNewline).flatMap { line -> [String] in
            let words = line.replacingOccurrences(of: "=", with: " ").split(whereSeparator: \.isWhitespace).map(String.init)
            guard words.first?.lowercased() == "host" else { return [] }
            return words.dropFirst().filter { $0 != "*" && !$0.hasPrefix("!") }
        }
    }

    /// host 是不是 config 里配过的（Host 模式里的 * ? 按 ssh 的通配来比，不分大小写）
    static func isConfigured(_ host: String, in patterns: [String]) -> Bool {
        patterns.contains { fnmatch($0, host, FNM_CASEFOLD) == 0 }
    }

    /// 这台 Mac 的 ~/.ssh/config 里配过的主机
    static func userSSHHosts() -> [String] {
        sshConfigHosts((try? String(contentsOfFile: NSHomeDirectory() + "/.ssh/config", encoding: .utf8)) ?? "")
    }

    // MARK: 提交

    /// 「服务器」一格认得出来就能提交；密码可不填
    static func canSubmit(server: String) -> Bool { parseTarget(server) != nil }

    /// 能提交时给出参数；否则 nil。没写用户：config 里配过的主机不动（nil），其余按 root
    static func submission(server: String, password: String, sshHosts: [String]) -> Submission? {
        guard let t = parseTarget(server) else { return nil }
        let user = t.user ?? (isConfigured(t.host, in: sshHosts) ? nil : defaultUser)
        return Submission(host: t.host, port: t.port, user: user, password: password)
    }

    /// 提交：参数合法才调 model.start，返回是否调用了
    @discardableResult
    static func submit(_ model: M, server: String, password: String, sshHosts: [String]) -> Bool {
        guard let s = submission(server: server, password: password, sshHosts: sshHosts) else { return false }
        model.start(host: s.host, port: s.port, user: s.user, password: s.password)
        return true
    }

    /// 上次装到一半停下的提示（步骤名同 InstallProgressView.steps）
    static func resumeText(_ p: OwnMachinePending) -> String {
        let steps = [L("连接服务器"), L("检查系统"), L("下载 Familiar"), L("安装并启动"), L("连上 Familiar 通道"), L("检测模型引擎")]
        return L("上次装到「%@」这一步时 App 被关掉了，安装可能还在服务器上接着跑。填上密码接着装，已经装好的部分不会重装。", steps[min(max(p.step, 0), steps.count - 1)])
    }

    private var ready: Bool { Self.canSubmit(server: server) }
    /// 上一次没填密码、密钥又登录不了：回到表单，说明原因，焦点在密码框
    private var needPassword: String? { model.error?.code == "needPassword" ? model.error?.message : nil }

    private func submitForm() {
        if Self.submit(model, server: server, password: password, sshHosts: Self.userSSHHosts()) { focus = nil }
    }

    private var form: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(L("把 Familiar 装到你自己的机器上")).type(.pageTitle).foregroundStyle(StateColor.textPrimary)
                .accessibilityAddTraits(.isHeader)
            Text(L("填上你平时登录这台服务器的 ssh 地址，我会帮你把 Familiar 装好、连上。"))
                .type(.body).foregroundStyle(StateColor.textSecondary)
                .fixedSize(horizontal: false, vertical: true).padding(.top, 8)

            if let pd = model.pending, needPassword == nil {
                VStack(alignment: .leading, spacing: 4) {
                    Text(verbatim: Self.resumeText(pd)).type(.body).foregroundStyle(StateColor.textPrimary)
                        .fixedSize(horizontal: false, vertical: true)
                    Button(L("不用了，重新填")) { model.forgetPending(); server = "" }.buttonStyle(.plain).foregroundStyle(StateColor.textSecondary).type(.caption)
                }
                .padding(.top, 12)
                .onAppear { if server.isEmpty { server = pd.serverText } }
            }

            VStack(alignment: .leading, spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    field(L("服务器")) {
                        TextField(L("服务器"), text: $server, prompt: Text(verbatim: "root@203.0.113.10")).focused($focus, equals: .server)
                    }
                    Text(L("可以直接粘贴 ssh user@host；~/.ssh/config 里的名字也行")).type(.caption).foregroundStyle(StateColor.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                VStack(alignment: .leading, spacing: 4) {
                    field(L("密码（可不填）")) {
                        SecureField(L("密码（可不填）"), text: $password).focused($focus, equals: .password)
                    }
                    if let why = needPassword {
                        Text(verbatim: why).type(.caption).foregroundStyle(Color.red).fixedSize(horizontal: false, vertical: true)
                    }
                    Text(L("这台 Mac 已经能用密钥登录它就留空")).type(.caption).foregroundStyle(StateColor.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .textFieldStyle(.roundedBorder)
            .autocorrectionDisabled()
            .onSubmit(submitForm)  // 任一输入框回车 = 开始配置（不满足条件时不动）
            .padding(.top, 24)

            Button(L("开始配置"), action: submitForm)
                .buttonStyle(StateButtonStyle())
                .keyboardShortcut(.defaultAction)
                .disabled(!ready)
                .opacity(ready ? 1 : 0.5)
                .accessibilityHint(Text(ready ? "" : L("先填服务器")))
                .padding(.top, 20)

            Text(L("还没有自己的机器？可以先买一台带显卡、装好推理引擎的云主机或电脑，买好后回到这里继续。"))
                .type(.caption).foregroundStyle(StateColor.textSecondary)
                .fixedSize(horizontal: false, vertical: true).padding(.top, 24)

            VStack(alignment: .leading, spacing: 6) {
                Button(agentCopied ? L("已复制，发给电脑上的 AI 助手就行") : L("复制给 AI 助手，让它帮我装好")) {
                    agentCopied = AgentPrompt.copy(.server)
                }
                .buttonStyle(.bordered)
            }
            .padding(.top, 20)
        }
        .frame(maxWidth: 400, alignment: .leading)
        .padding(.horizontal, 24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .center)
        .background(StateColor.bgPrimary)
        .onAppear { focus = needPassword == nil ? .server : .password }
    }

    /// 输入框上方的可见标签；读屏用输入框自己的 label（TextField 标题），标签文字本身不重复读
    private func field<C: View>(_ label: String, @ViewBuilder _ content: () -> C) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label).type(.section).foregroundStyle(StateColor.textPrimary).accessibilityHidden(true)
            content().accessibilityLabel(Text(label))
        }
    }
}
