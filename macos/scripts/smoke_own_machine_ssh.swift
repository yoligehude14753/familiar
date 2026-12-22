// 真 ssh 冒烟（scripts/smoke_own_machine_ssh.sh 编译运行）：OwnMachineInstaller 走真的 SSHConnection（/usr/bin/ssh），不用 mock 远端。
// 不需要任何服务器账号，不发送真实密码：
//   1. 连一个不开的端口（127.0.0.1:1）→ 第 0 步 hostUnreachable
//   2. 本机 sshd（127.0.0.1:22，没开远程登录就跳过）+ 临时 known_hosts 里塞一把假的主机公钥 → 握手阶段就报 hostFingerprintMismatch，到不了密码认证
// 完整安装（真 Linux + 账号）不在这里，见 docs/own-machine-daheng-test.md。
import Foundation

/// 走真 ssh，但 known_hosts 用临时文件（不碰 ~/Library/Application Support/Familiar/ssh_known_hosts）
struct TempKnownHostsRemote: OwnMachineRemote {
    let knownHosts: URL
    func exec(_ conn: SSHConnection, command: String, stdinLines: [String],
              onOutput: @escaping @Sendable (String) -> Void, onError: @escaping @Sendable (String) -> Void) async throws -> Int {
        try await SSHClient(knownHosts: knownHosts).exec(conn, command: command, stdin: SSHClient.joinLines(stdinLines), onOutput: onOutput, onError: onError)
    }
    func upload(_ conn: SSHConnection, data: Data, remotePath: String) async throws {
        try await SSHClient(knownHosts: knownHosts).upload(conn, data: data, remotePath: remotePath)
    }
}

/// 中继不该被碰到：碰到就算失败
struct NoRelay: OwnMachineRelay {
    let baseURL = "https://relay.invalid"
    func join() async throws -> String { fatalError("ssh 失败后不该申请接入码") }
    func wait(code: String) async throws -> RelayWait { fatalError("ssh 失败后不该等中继") }
}

actor Recorder: OwnMachineHost {
    var events: [OwnMachineProgress] = []
    func ownMachine(_ p: OwnMachineProgress) async { events.append(p) }
}

var failures = 0
func check(_ ok: Bool, _ m: String) { print((ok ? "ok   " : "FAIL ") + m); if !ok { failures += 1 } }

func portOpen(_ port: Int) -> Bool {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/nc")
    p.arguments = ["-z", "-w", "2", "127.0.0.1", String(port)]
    p.standardOutput = FileHandle.nullDevice; p.standardError = FileHandle.nullDevice
    try? p.run(); p.waitUntilExit()
    return p.terminationStatus == 0
}

let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("pam-smoke-ssh-\(UUID().uuidString)")
try! FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
defer { try? FileManager.default.removeItem(at: tmp) }

func run(port: Int, knownHosts: String) async -> (Error?, [OwnMachineProgress]) {
    let kh = tmp.appendingPathComponent("known_hosts-\(port)")
    try! Data(knownHosts.utf8).write(to: kh)
    let rec = Recorder()
    let inst = OwnMachineInstaller(host: rec, remote: TempKnownHostsRemote(knownHosts: kh), relay: NoRelay(),
                                   script: { Data("#!/bin/sh\n".utf8) }, claimGen: { "unused-claim-unused-claim" })
    // 密码是占位：两个用例都在认证之前就失败，ssh 不会把它发出去
    do { _ = try await inst.start(host: "127.0.0.1", port: port, user: "familiar-smoke", password: "not-a-real-password"); return (nil, await rec.events) }
    catch { return (error, await rec.events) }
}

// 1. 端口不通
do {
    let (e, ev) = await run(port: 1, knownHosts: "")
    check(e as? SSHError == .hostUnreachable, "127.0.0.1:1 → hostUnreachable（实际 \(String(describing: e))）")
    check(ev.last?.step == 0 && ev.last?.state == "error" && ev.last?.code == "hostUnreachable", "进度停在第 0 步，code=hostUnreachable")
    check(ev.last?.error?.contains("连不上服务器") == true, "中文说明：\(ev.last?.error ?? "")")
}

// 2. 指纹不符（本机 sshd）
if portOpen(22) {
    // 一把随便生成的 ed25519 公钥，和本机 sshd 的不同；ssh 在交换密钥时就会拒绝
    let fake = "127.0.0.1 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIG3Gg7ZJ8m0Yl2hFJkN5rGQ6p0o3l9mJb0xvRk6V2a8Q\n"
    let (e, ev) = await run(port: 22, knownHosts: fake)
    check(e as? SSHError == .hostFingerprintMismatch, "127.0.0.1:22 + 假主机公钥 → hostFingerprintMismatch（实际 \(String(describing: e))）")
    check(ev.last?.step == 0 && ev.last?.code == "hostFingerprintMismatch", "进度停在第 0 步，code=hostFingerprintMismatch")
    check(ev.last?.error?.contains("指纹") == true, "中文说明：\(ev.last?.error ?? "")")
} else {
    print("skip 本机没开远程登录（127.0.0.1:22），跳过指纹用例")
}

print(failures == 0 ? "真 ssh 冒烟通过" : "\(failures) 处失败")
exit(failures == 0 ? 0 : 1)
