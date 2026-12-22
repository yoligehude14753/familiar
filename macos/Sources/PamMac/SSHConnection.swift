// Mac 代用户 ssh 到远端机器执行命令、上传文件（「用自己的机器当 Core」安装流程用）：系统自带 /usr/bin/ssh + Process + Pipe，不依赖第三方库。
// 认证先公钥再密码：ssh 照常读用户的 ~/.ssh/config（别名、IdentityFile、ProxyJump）、默认密钥和 ssh-agent，通了就用不到密码。
// 密码留空 = 只试密钥（BatchMode，不问任何东西），不通立刻报 needPassword；填了密码才挂 askpass。
// 密码只用这一次：登录密码经 SSH_ASKPASS 临时脚本（0700，NSTemporaryDirectory，用完即删）交给 ssh；sudo 密码、claim 等由调用方放进 stdinLines，
// 按行写进远端命令的 stdin 后关掉。密码不进命令行参数（ps 里看不到），也不在远端拼 `echo 密码 |`。
// 主机指纹：自己的 known_hosts 放在 ~/Library/Application Support/Familiar/ssh_known_hosts，StrictHostKeyChecking=accept-new——首次自动信任，之后变了 ssh 自己报错。
// 用法：let code = try await sshExec(conn, command: "sudo -S -p '' bash /tmp/x.sh", stdinLines: [conn.password], onOutput: {…}, onError: {…})
//       try await sshUpload(conn, data: script, remotePath: "/tmp/familiar-install.sh")
import Foundation

/// 一台服务器的连接信息，只用这一次，密码不保存。port / user 是 nil = 用户没写：不传 -p / -l，由 ssh 按 ~/.ssh/config 和自己的默认值来。
/// password 为空 = 只用密钥登录
public struct SSHConnection {
    public let host: String
    public let port: Int?
    public let user: String?
    public let password: String

    public init(host: String, port: Int? = nil, user: String? = nil, password: String = "") {
        self.host = host
        self.port = port
        self.user = user
        self.password = password
    }
}

public enum SSHError: Error, Equatable {
    case hostUnreachable          // 端口不通、超时、解析不了
    case authFailed               // 密码错
    case needPassword             // 没填密码，这台 Mac 的密钥又登录不了
    case hostFingerprintMismatch  // 指纹变了，安全警报
    case permissionDenied         // sudo 密码错或用户没有 sudo
    case commandFailed(Int)       // 命令以非零码退出
}

/// 在远端执行一条命令，stdout/stderr 每行实时回调（STEP:/DETECT_RESULT: 行原样透传）；返回退出码（只会是 0，非零按类别抛错）。
/// stdinLines 按行写进远端命令的 stdin，写完关掉（传 sudo -S 的密码、claim 等）；为空时远端 stdin 直接是 EOF。
@discardableResult
public func sshExec(
    _ conn: SSHConnection,
    command: String,
    stdinLines: [String] = [],
    onOutput: @escaping (String) -> Void,
    onError: @escaping (String) -> Void
) async throws -> Int {
    try await SSHClient().exec(conn, command: command, stdin: SSHClient.joinLines(stdinLines), onOutput: onOutput, onError: onError)
}

/// 把 data 从 stdin 写到远端 remotePath（`cat > path && chmod 700 path`），覆盖已有文件
public func sshUpload(_ conn: SSHConnection, data: Data, remotePath: String) async throws {
    try await SSHClient().upload(conn, data: data, remotePath: remotePath)
}

// MARK: - 实现

/// 跑一个子进程，按块实时回调 stdout/stderr，返回退出码。测试里换成假的。
protocol SSHProcessRunner {
    func run(_ executable: String, _ args: [String], env: [String: String], stdin: Data?,
             stdout: @escaping (Data) -> Void, stderr: @escaping (Data) -> Void) async throws -> Int32
}

struct SSHClient {
    var runner: SSHProcessRunner = SystemProcessRunner()
    var ssh = "/usr/bin/ssh"
    var knownHosts: URL = SSHClient.defaultKnownHosts

    static var defaultKnownHosts: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Familiar/ssh_known_hosts")
    }

    func exec(_ conn: SSHConnection, command: String, stdin: Data?,
              onOutput: @escaping (String) -> Void, onError: @escaping (String) -> Void) async throws -> Int {
        try FileManager.default.createDirectory(at: knownHosts.deletingLastPathComponent(), withIntermediateDirectories: true)

        // SSH_AUTH_SOCK：让 ssh 用得上用户的 ssh-agent
        var env = ProcessInfo.processInfo.environment.filter { ["PATH", "HOME", "USER", "LANG", "TMPDIR", "SSH_AUTH_SOCK"].contains($0.key) }
        // 填了密码才挂 askpass。脚本只打印密码；密码本身从环境变量读，脚本内容不含密码，也省掉 shell 转义
        var askpass: URL?
        if !conn.password.isEmpty {
            let f = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("pam-askpass-\(UUID().uuidString).sh")
            FileManager.default.createFile(atPath: f.path, contents: Data("#!/bin/sh\nprintf '%s\\n' \"$PAM_SSH_PASSWORD\"\n".utf8),
                                           attributes: [.posixPermissions: 0o700])
            askpass = f
            env["SSH_ASKPASS"] = f.path
            env["SSH_ASKPASS_REQUIRE"] = "force"   // 没有它 ssh 有终端时不调 askpass
            env["DISPLAY"] = ":0"
            env["PAM_SSH_PASSWORD"] = conn.password
        }
        defer { if let askpass { try? FileManager.default.removeItem(at: askpass) } }

        let out = LineSplitter(onOutput)
        let err = LineSplitter(onError)
        let stderrLog = Locked("")
        let code = try await runner.run(ssh, Self.sshArgs(conn, knownHosts: knownHosts.path, remote: command), env: env, stdin: stdin,
                                        stdout: { out.feed($0) },
                                        stderr: { d in stderrLog.mutate { $0 += String(decoding: d, as: UTF8.self) }; err.feed(d) })
        out.flush()
        err.flush()
        if let e = Self.classify(exit: Int(code), stderr: stderrLog.value, hasPassword: !conn.password.isEmpty) { throw e }
        return Int(code)
    }

    func upload(_ conn: SSHConnection, data: Data, remotePath: String) async throws {
        let p = Self.shellQuote(remotePath)
        try await exec(conn, command: "cat > \(p) && chmod 700 \(p)", stdin: data, onOutput: { _ in }, onError: { _ in })
    }

    static func joinLines(_ lines: [String]) -> Data? {
        lines.isEmpty ? nil : Data(lines.map { $0 + "\n" }.joined().utf8)
    }

    /// 不带 -F：用户的 ~/.ssh/config 照常生效（命令行上的 -o 优先于它）。port / user 没写就不传 -p / -l
    /// 用户确认「这是我重装的」：从 Familiar 自己的 known_hosts 里删掉这台的旧指纹（ssh-keygen -R 认得哈希过的行），下次连上按新主机记
    static func forgetHost(_ host: String, port: Int?, knownHosts: URL = defaultKnownHosts) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/ssh-keygen")
        p.arguments = ["-R", knownHostsName(host, port: port), "-f", knownHosts.path]
        p.standardOutput = FileHandle.nullDevice; p.standardError = FileHandle.nullDevice
        do { try p.run(); p.waitUntilExit() } catch {}
    }
    /// known_hosts 里的主机名：22 端口直接写主机，其余写成 [主机]:端口
    static func knownHostsName(_ host: String, port: Int?) -> String {
        let h = host.trimmingCharacters(in: .whitespaces)
        guard let port, port != 22 else { return h }
        return "[\(h)]:\(port)"
    }

    static func sshArgs(_ conn: SSHConnection, knownHosts: String, remote: String) -> [String] {
        var a = [
            "-T",                                           // 不要伪终端：stdin 原样给远端命令
            "-o", "StrictHostKeyChecking=accept-new",       // 首次自动信任，之后变了报错
            "-o", "UserKnownHostsFile=\(knownHosts)",
            "-o", "GlobalKnownHostsFile=/dev/null",
            "-o", "PreferredAuthentications=publickey,password,keyboard-interactive",  // 先密钥，不通再密码
            "-o", "NumberOfPasswordPrompts=1",              // 密码错立刻失败，不反复问
            "-o", "ConnectTimeout=10",
            "-o", "ServerAliveInterval=15",
            "-o", "LogLevel=ERROR",
            // 用户 config 里这三样会坏事：ControlPersist 的后台进程占着 stderr，这边等不到输出结束；RemoteCommand 和这里的命令冲突；转发端口被占会报错
            "-o", "ControlPath=none",
            "-o", "RemoteCommand=none",
            "-o", "ClearAllForwardings=yes",
        ]
        if conn.password.isEmpty { a += ["-o", "BatchMode=yes"] }  // 没填密码：只试密钥，什么都不问（密钥口令、密码都不等）
        if let p = conn.port { a += ["-p", String(p)] }
        if let u = conn.user { a += ["-l", u] }
        return a + [conn.host, remote]
    }

    static func shellQuote(_ s: String) -> String { "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'" }

    /// 退出码 + stderr → 错误类别（SSHError 枚举，界面只认枚举，不再看文字）；0 返回 nil。hasPassword=false（只试了密钥）时认证失败算 needPassword。
    /// 这是整个 App 里唯一读 ssh 输出的地方：读的是 OpenSSH 客户端自己的诊断输出（固定的英文报错行，如 Permission denied、
    /// Host key verification failed），不是端上猜用户或模型的自然语言；ssh 没给结构化错误码，退出码 255 只说明连接层失败，
    /// 所以要看这几行才分得出认证失败 / 指纹变了 / 连不上。不做 ssh-keyscan 预检。
    static func classify(exit: Int, stderr: String, hasPassword: Bool = true) -> SSHError? {
        guard exit != 0 else { return nil }
        let s = stderr.lowercased()
        if s.contains("remote host identification") || s.contains("host key verification failed") {
            return .hostFingerprintMismatch
        }
        if s.contains("sudo: "),
           s.contains("incorrect password") || s.contains("not in the sudoers") || s.contains("a password is required") {
            return .permissionDenied
        }
        if exit == 255 {
            let unreachable = ["connection timed out", "operation timed out", "connection refused", "no route to host",
                               "network is unreachable", "could not resolve hostname", "connection closed by", "host is down"]
            if unreachable.contains(where: s.contains) { return .hostUnreachable }
            if s.contains("permission denied") || s.contains("too many authentication failures") { return hasPassword ? .authFailed : .needPassword }
        }
        return .commandFailed(exit)
    }
}

/// 按块收数据、按行回调（不含换行符，内容原样）；结尾不带换行的残行在 flush 时回调
final class LineSplitter {
    private let emit: (String) -> Void
    private let buf = Locked(Data())
    init(_ emit: @escaping (String) -> Void) { self.emit = emit }

    func feed(_ data: Data) {
        let lines: [Data] = buf.mutate { b in
            b.append(data)
            var out: [Data] = []
            while let i = b.firstIndex(of: 0x0A) {
                out.append(b[b.startIndex..<i])
                b.removeSubrange(b.startIndex...i)
            }
            return out
        }
        lines.forEach { emit(String(decoding: $0, as: UTF8.self)) }
    }

    func flush() {
        let rest: Data = buf.mutate { b in defer { b = Data() }; return b }
        if !rest.isEmpty { emit(String(decoding: rest, as: UTF8.self)) }
    }
}

final class Locked<T>: @unchecked Sendable {
    private var v: T
    private let lock = NSLock()
    init(_ v: T) { self.v = v }
    var value: T { lock.lock(); defer { lock.unlock() }; return v }
    @discardableResult
    func mutate<R>(_ f: (inout T) -> R) -> R { lock.lock(); defer { lock.unlock() }; return f(&v) }
}

/// 真的跑子进程：两路 Pipe 的 readabilityHandler 实时回调，两路都读到 EOF 且进程退出后才返回。
/// stdin 有内容时在后台队列写完再关（上传大文件时不卡调用线程）；没有时接 /dev/null。
struct SystemProcessRunner: SSHProcessRunner {
    func run(_ executable: String, _ args: [String], env: [String: String], stdin: Data?,
             stdout: @escaping (Data) -> Void, stderr: @escaping (Data) -> Void) async throws -> Int32 {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: executable)
        p.arguments = args
        if !env.isEmpty { p.environment = env }
        let outPipe = Pipe(), errPipe = Pipe()
        p.standardOutput = outPipe
        p.standardError = errPipe
        let inPipe = stdin.map { _ in Pipe() }
        p.standardInput = inPipe ?? FileHandle.nullDevice

        let group = DispatchGroup()
        for (pipe, cb) in [(outPipe, stdout), (errPipe, stderr)] {
            group.enter()
            pipe.fileHandleForReading.readabilityHandler = { h in
                let d = h.availableData
                if d.isEmpty { h.readabilityHandler = nil; group.leave() } else { cb(d) }
            }
        }
        group.enter()
        p.terminationHandler = { _ in group.leave() }

        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (c: CheckedContinuation<Int32, Error>) in
                do {
                    try p.run()
                } catch {
                    outPipe.fileHandleForReading.readabilityHandler = nil
                    errPipe.fileHandleForReading.readabilityHandler = nil
                    c.resume(throwing: error)
                    return
                }
                if let inPipe, let stdin {
                    _ = fcntl(inPipe.fileHandleForWriting.fileDescriptor, F_SETNOSIGPIPE, 1)  // 对方先关：写报错而不是 SIGPIPE 杀掉 App
                    DispatchQueue.global().async {
                        try? inPipe.fileHandleForWriting.write(contentsOf: stdin)  // 对方提前退出时写失败，退出码照常由进程给
                        try? inPipe.fileHandleForWriting.close()
                    }
                }
                group.notify(queue: .global()) { c.resume(returning: p.terminationStatus) }
            }
        } onCancel: {
            if p.isRunning { p.terminate() }
        }
    }
}
