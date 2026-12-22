// CredentialGuard.swift 的回归测试：路径判断、命令原文识别、sandbox-exec 实跑（凭证文件读不到、被屏蔽的文件夹读不到、普通文件照常）。
// 跑法：bash macos/scripts/test_credential_guard.sh。用家目录下的临时子目录当假家目录，不碰真的 ~/.ssh。
import Foundation

var fails = 0
func check(_ name: String, _ ok: Bool) {
    if !ok { fails += 1 }
    print(ok ? "ok  " : "FAIL", name)
}

let fm = FileManager.default
let home = NSHomeDirectory() + "/.pam-cred-test-\(getpid())"  // 放在家目录下（同 test_blocked_paths），不用 /var/folders
let real = { (p: String) -> String in guard let r = realpath(p, nil) else { return p }; defer { free(r) }; return String(cString: r) }
try! fm.createDirectory(atPath: home + "/.ssh", withIntermediateDirectories: true)
try! fm.createDirectory(atPath: home + "/proj", withIntermediateDirectories: true)
try! fm.createDirectory(atPath: home + "/Blocked", withIntermediateDirectories: true)
fm.createFile(atPath: home + "/.ssh/id_rsa", contents: Data("KEY".utf8))
fm.createFile(atPath: home + "/proj/.env", contents: Data("ENV".utf8))
fm.createFile(atPath: home + "/proj/readme.txt", contents: Data("OPEN".utf8))
fm.createFile(atPath: home + "/Blocked/b.txt", contents: Data("BLK".utf8))
defer { try? fm.removeItem(atPath: home) }
let H = real(home)

check("~/.ssh 拒", CredentialGuard.denied(H + "/.ssh/id_rsa", home: H))
check(".env 拒", CredentialGuard.denied(H + "/proj/.env", home: H))
check("Cookies 拒", CredentialGuard.denied("/x/Chrome/Default/Cookies", home: H))
check("私钥扩展名拒", CredentialGuard.denied("/x/server.pem", home: H))
check("普通文件放行", !CredentialGuard.denied(H + "/proj/readme.txt", home: H))
check("命令 cat ~/.ssh 拒", CredentialGuard.matchCommand("cat ~/.ssh/id_rsa", cwd: nil, home: H) != nil)
check("命令 $HOME/.aws 拒", CredentialGuard.matchCommand("tar czf x.tgz $HOME/.aws", cwd: nil, home: H) != nil)
check("命令相对 .env 拒", CredentialGuard.matchCommand("cat .env", cwd: H + "/proj", home: H) != nil)
check("命令通配展开拒", CredentialGuard.matchCommand("cat ~/.ss*/id_*", cwd: nil, home: H) != nil)
check("security 读钥匙串拒", CredentialGuard.matchCommand("security find-generic-password -s x -w", cwd: nil, home: H) != nil)
check("普通命令放行", CredentialGuard.matchCommand("ls -la ~/proj && cat readme.txt", cwd: H + "/proj", home: H) == nil)

// sandbox-exec 实跑：命令原文认不出的写法（变量拼出来的路径）由沙箱挡
let prof = CredentialGuard.profile(home: H, blocked: [H + "/Blocked"])
func run(_ cmd: String) -> String {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/sandbox-exec")
    p.arguments = ["-p", prof, "/bin/sh", "-c", cmd]
    let o = Pipe()
    p.standardOutput = o
    p.standardError = Pipe()
    try! p.run()
    p.waitUntilExit()
    return String(decoding: o.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
}
let d = "\(H)/.s"
check("沙箱里变量拼的 ~/.ssh 读不到", !run("cat \(d)\"sh\"/id_rsa").contains("KEY"))
check("沙箱里 .env 读不到", !run("cat \(H)/proj/.e\"nv\"").contains("ENV"))
check("沙箱里被屏蔽的文件夹读不到", !run("cat \(H)/Blo\"cked\"/b.txt").contains("BLK"))
check("沙箱里普通文件照常", run("cat \(H)/proj/readme.txt").contains("OPEN"))
check("沙箱里写普通文件照常", run("echo W > \(H)/proj/w.txt && cat \(H)/proj/w.txt").contains("W"))
check("剪贴板隐藏标记不读", CredentialGuard.concealedClipboard(["public.utf8-plain-text", "org.nspasteboard.ConcealedType"]))
check("剪贴板临时标记不读", CredentialGuard.concealedClipboard(["org.nspasteboard.TransientType"]))
check("普通剪贴板照读", !CredentialGuard.concealedClipboard(["public.utf8-plain-text"]))
check("系统设置每次都问", CredentialGuard.sensitiveApp(bundleID: "com.apple.systempreferences", name: nil))
check("钥匙串按名字也认", CredentialGuard.sensitiveApp(bundleID: nil, name: "钥匙串访问"))
check("1Password 每次都问", CredentialGuard.sensitiveApp(bundleID: "com.1password.1password", name: "1Password 7"))
check("系统认证窗不打字", CredentialGuard.authWindow(bundleID: "com.apple.SecurityAgent"))
check("普通 App 不算敏感", !CredentialGuard.sensitiveApp(bundleID: "com.apple.Safari", name: "Safari"))

print(fails == 0 ? "全部通过" : "\(fails) 项失败")
exit(fails == 0 ? 0 : 1)
