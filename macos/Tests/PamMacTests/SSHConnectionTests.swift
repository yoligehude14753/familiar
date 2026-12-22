import Foundation
import XCTest
@testable import PamMac

/// 假的子进程：ssh 按脚本吐 stdout/stderr 和退出码；记下参数、环境、stdin，以及运行当下 askpass 脚本的内容和权限
final class FakeRunner: SSHProcessRunner {
    var chunks: [(out: Bool, text: String)] = []
    var code: Int32 = 0
    var calls: [(exe: String, args: [String], env: [String: String], stdin: Data?)] = []
    var askpassScript = ""
    var askpassPerm = 0

    func run(_ executable: String, _ args: [String], env: [String: String], stdin: Data?,
             stdout: @escaping (Data) -> Void, stderr: @escaping (Data) -> Void) async throws -> Int32 {
        calls.append((executable, args, env, stdin))
        let path = env["SSH_ASKPASS"] ?? ""
        askpassScript = path.isEmpty ? "" : ((try? String(contentsOfFile: path, encoding: .utf8)) ?? "")
        askpassPerm = ((try? FileManager.default.attributesOfItem(atPath: path))?[.posixPermissions] as? Int) ?? 0
        for c in chunks { (c.out ? stdout : stderr)(Data(c.text.utf8)) }
        return code
    }
}

final class SSHConnectionTests: XCTestCase {
    var runner: FakeRunner!
    var dir: URL!
    let conn = SSHConnection(host: "192.168.199.118", user: "ai", password: "p@ss 'word\"")

    override func setUp() {
        runner = FakeRunner()
        dir = FileManager.default.temporaryDirectory.appendingPathComponent("pam-ssh-test-\(UUID().uuidString)")
    }

    override func tearDown() { try? FileManager.default.removeItem(at: dir) }

    var client: SSHClient { SSHClient(runner: runner, knownHosts: dir.appendingPathComponent("Familiar/ssh_known_hosts")) }

    func expectError(_ expected: SSHError, line: Int = #line, _ body: () async throws -> Void) async {
        do {
            try await body()
            XCTAssertTrue(false, "应抛 \(expected)，实际没抛", line: line)
        } catch let e as SSHError {
            XCTAssertEqual(e, expected, line: line)
        } catch {
            XCTAssertTrue(false, "应抛 \(expected)，实际 \(error)", line: line)
        }
    }

    func run(_ command: String, stdinLines: [String] = [], out: @escaping (String) -> Void = { _ in },
             err: @escaping (String) -> Void = { _ in }) async throws -> Int {
        try await client.exec(conn, command: command, stdin: SSHClient.joinLines(stdinLines), onOutput: out, onError: err)
    }

    func testExecStreamsLinesAndKeepsPasswordOffArgs() async throws {
        runner.chunks = [(true, "STEP: 1/3 下载\nhel"), (true, "lo\nDETECT_RESULT: {\"os\":\"ubuntu\"}"), (false, "warn line\n")]
        var out: [String] = [], err: [String] = []
        let code = try await run("bash install.sh", out: { out.append($0) }, err: { err.append($0) })
        XCTAssertEqual(code, 0)
        XCTAssertEqual(out, ["STEP: 1/3 下载", "hello", "DETECT_RESULT: {\"os\":\"ubuntu\"}"])
        XCTAssertEqual(err, ["warn line"])

        let ssh = runner.calls.last!
        XCTAssertEqual(ssh.exe, "/usr/bin/ssh")
        XCTAssertFalse(ssh.args.joined(separator: " ").contains("p@ss"), "密码不能出现在参数里")
        XCTAssertTrue(ssh.args.contains("StrictHostKeyChecking=accept-new"))
        XCTAssertTrue(ssh.args.contains("UserKnownHostsFile=\(dir.path)/Familiar/ssh_known_hosts"))
        XCTAssertTrue(FileManager.default.fileExists(atPath: dir.appendingPathComponent("Familiar").path), "known_hosts 目录应已建好")
        XCTAssertEqual(Array(ssh.args.suffix(4)), ["-l", "ai", "192.168.199.118", "bash install.sh"])
        XCTAssertEqual(ssh.env["PAM_SSH_PASSWORD"], conn.password)
        XCTAssertEqual(ssh.env["SSH_ASKPASS_REQUIRE"], "force")
        XCTAssertNil(ssh.stdin, "没给 stdinLines 时 stdin 是 /dev/null")
        XCTAssertEqual(runner.askpassPerm, 0o700)
        XCTAssertTrue(ssh.env["SSH_ASKPASS"]!.hasPrefix(NSTemporaryDirectory()))
        XCTAssertFalse(runner.askpassScript.contains("p@ss"), "askpass 脚本里不写密码本身")
        XCTAssertTrue(runner.askpassScript.contains("$PAM_SSH_PASSWORD"))
        XCTAssertFalse(FileManager.default.fileExists(atPath: ssh.env["SSH_ASKPASS"]!), "临时 askpass 应已删除")
        // 先密钥再密码；用户的 ~/.ssh/config 照常读（不带 -F）；填了密码不开 BatchMode；没写端口不传 -p
        XCTAssertTrue(ssh.args.contains("PreferredAuthentications=publickey,password,keyboard-interactive"))
        XCTAssertFalse(ssh.args.contains("-F"))
        XCTAssertFalse(ssh.args.contains("PubkeyAuthentication=no"))
        XCTAssertFalse(ssh.args.contains("BatchMode=yes"))
        XCTAssertFalse(ssh.args.contains("-p"))
        XCTAssertTrue(ssh.args.contains("ControlPath=none"), "不复用 / 不留后台连接")
    }

    /// 密码留空：只试密钥——BatchMode、不挂 askpass；user / port 没写就不传 -l / -p（~/.ssh/config 的别名交给 ssh）
    func testNoPasswordIsKeyOnly() async throws {
        let c = SSHConnection(host: "mybox")
        _ = try await client.exec(c, command: "true", stdin: nil, onOutput: { _ in }, onError: { _ in })
        let ssh = runner.calls.last!
        XCTAssertTrue(ssh.args.contains("BatchMode=yes"))
        XCTAssertNil(ssh.env["SSH_ASKPASS"])
        XCTAssertNil(ssh.env["PAM_SSH_PASSWORD"])
        XCTAssertFalse(ssh.args.contains("-l"))
        XCTAssertFalse(ssh.args.contains("-p"))
        XCTAssertEqual(Array(ssh.args.suffix(2)), ["mybox", "true"])

        let full = SSHClient.sshArgs(SSHConnection(host: "h", port: 2222, user: "ubuntu"), knownHosts: "/k", remote: "id")
        XCTAssertEqual(Array(full.suffix(6)), ["-p", "2222", "-l", "ubuntu", "h", "id"])
    }

    /// 密码留空而密钥不通：needPassword（不是 authFailed）；别的错误类别不受影响
    func testNoPasswordAuthFailureIsNeedPassword() async {
        runner.chunks = [(false, "root@203.0.113.10: Permission denied (publickey,password).\n")]
        runner.code = 255
        do {
            _ = try await client.exec(SSHConnection(host: "203.0.113.10", user: "root"), command: "true", stdin: nil, onOutput: { _ in }, onError: { _ in })
            XCTAssertTrue(false, "应抛 needPassword")
        } catch { XCTAssertEqual(error as? SSHError, .needPassword) }
        XCTAssertEqual(SSHClient.classify(exit: 255, stderr: "ssh: connect to host x port 22: Connection refused", hasPassword: false), .hostUnreachable)
        XCTAssertEqual(SSHClient.classify(exit: 255, stderr: "Host key verification failed.", hasPassword: false), .hostFingerprintMismatch)
        XCTAssertEqual(SSHClient.classify(exit: 255, stderr: "x: Permission denied (publickey,password).", hasPassword: true), .authFailed)
        // 输入密码流程：没填密码、密钥又不通 → needPassword；填了密码仍被拒 → authFailed；too many authentication failures 同属认证失败
        XCTAssertEqual(SSHClient.classify(exit: 255, stderr: "x: Permission denied (publickey).", hasPassword: false), .needPassword)
        XCTAssertEqual(SSHClient.classify(exit: 255, stderr: "Received disconnect: Too many authentication failures", hasPassword: true), .authFailed)
        // 指纹确认流程：指纹变了的警告（REMOTE HOST IDENTIFICATION HAS CHANGED）一律是 hostFingerprintMismatch，不会被当成认证失败
        XCTAssertEqual(SSHClient.classify(exit: 255, stderr: "@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @\nPermission denied", hasPassword: true), .hostFingerprintMismatch)
        // 与认证无关的含 auth 字样的行不再被当成认证失败
        XCTAssertEqual(SSHClient.classify(exit: 255, stderr: "author: something odd", hasPassword: true), .commandFailed(255))
    }

    func testAuthFailed() async {
        runner.chunks = [(false, "ai@192.168.199.118: Permission denied (publickey,password).\n")]
        runner.code = 255
        await expectError(.authFailed) { _ = try await run("true") }
    }

    func testFingerprintMismatch() async {
        runner.chunks = [(false, """
        @@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
        @    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @
        @@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
        Host key for 192.168.199.118 has changed and you have requested strict checking.
        Host key verification failed.

        """)]
        runner.code = 255
        await expectError(.hostFingerprintMismatch) { _ = try await run("true") }
    }

    func testSudoFailure() async {
        runner.chunks = [(false, "sudo: 1 incorrect password attempt\n")]
        runner.code = 1
        await expectError(.permissionDenied) {
            _ = try await run("sudo -S -p '' apt-get install -y curl", stdinLines: [conn.password, "claim-abc"])
        }
        let ssh = runner.calls.last!
        XCTAssertEqual(ssh.args.last, "sudo -S -p '' apt-get install -y curl")
        XCTAssertEqual(ssh.stdin, Data((conn.password + "\nclaim-abc\n").utf8), "stdinLines 按行写进 stdin")
        XCTAssertEqual(SSHClient.classify(exit: 1, stderr: "sudo: ai is not in the sudoers file."), .permissionDenied)
    }

    func testUpload() async throws {
        let script = Data("#!/bin/bash\necho hi\n".utf8)
        try await client.upload(conn, data: script, remotePath: "/tmp/familiar install.sh")
        let ssh = runner.calls.last!
        XCTAssertEqual(ssh.args.last, "cat > '/tmp/familiar install.sh' && chmod 700 '/tmp/familiar install.sh'")
        XCTAssertEqual(ssh.stdin, script)
        XCTAssertTrue(ssh.args.contains("-T"), "不分配伪终端，stdin 原样给远端")
    }

    func testOtherClassification() {
        XCTAssertNil(SSHClient.classify(exit: 0, stderr: "sudo: incorrect password"))
        XCTAssertEqual(SSHClient.classify(exit: 255, stderr: "ssh: connect to host 10.0.0.9 port 22: Connection refused"), .hostUnreachable)
        XCTAssertEqual(SSHClient.classify(exit: 255, stderr: "ssh: connect to host x port 22: Operation timed out"), .hostUnreachable)
        XCTAssertEqual(SSHClient.classify(exit: 2, stderr: "bash: foo: command not found"), .commandFailed(2))
        XCTAssertEqual(SSHClient.shellQuote("it's"), "'it'\\''s'")
        XCTAssertNil(SSHClient.joinLines([]))
    }

    /// T-328：「这是我重装的，继续」删掉 known_hosts 里这台的旧指纹，别的主机不动
    func testForgetHost() {
        XCTAssertEqual(SSHClient.knownHostsName("1.2.3.4", port: nil), "1.2.3.4")
        XCTAssertEqual(SSHClient.knownHostsName("1.2.3.4", port: 22), "1.2.3.4")
        XCTAssertEqual(SSHClient.knownHostsName(" h.example ", port: 2222), "[h.example]:2222")
        let f = FileManager.default.temporaryDirectory.appendingPathComponent("pam-kh-\(UUID().uuidString)")
        let key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
        try? "1.2.3.4 \(key)\n[h.example]:2222 \(key)\nother.example \(key)\n".write(to: f, atomically: true, encoding: .utf8)
        SSHClient.forgetHost("h.example", port: 2222, knownHosts: f)
        let left = (try? String(contentsOf: f, encoding: .utf8)) ?? ""
        XCTAssertFalse(left.contains("[h.example]:2222"))
        XCTAssertTrue(left.contains("1.2.3.4 ") && left.contains("other.example "))
        try? FileManager.default.removeItem(at: f)
        try? FileManager.default.removeItem(at: f.appendingPathExtension("old"))
    }
}
