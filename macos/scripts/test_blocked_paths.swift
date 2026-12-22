// 被屏蔽的文件夹判断（BlockedPaths.swift）在本机真实磁盘上的回归测试：大小写、firmlink、NFD、悬空符号链接、../、子串误拦、命令写法。
// 跑法：sh macos/scripts/test_blocked_paths.sh（和 BlockedPaths.swift 一起 swiftc 编译）。只在临时目录里建文件，跑完删掉。
import Foundation

var fails = 0
func check(_ name: String, _ got: String?, _ want: Bool) {
    let ok = (got != nil) == want
    if !ok { fails += 1 }
    print(ok ? "ok  " : "FAIL", name, got.map { "-> \($0)" } ?? "")
}

let fm = FileManager.default
// 放在家目录下（/Users 有 firmlink），不用 /var/folders
let root = NSHomeDirectory() + "/.pam-blocked-test-\(getpid())"
try! fm.createDirectory(atPath: root + "/Secret/inner", withIntermediateDirectories: true)
try! fm.createDirectory(atPath: root + "/SecretNotes", withIntermediateDirectories: true)
try! fm.createDirectory(atPath: root + "/Open", withIntermediateDirectories: true)
let cafe = "Caf\u{00E9}"  // NFC 写法建
try! fm.createDirectory(atPath: root + "/" + cafe, withIntermediateDirectories: true)
fm.createFile(atPath: root + "/Secret/a.txt", contents: Data("x".utf8))
try! fm.createSymbolicLink(atPath: root + "/Open/link", withDestinationPath: root + "/Secret/notyet.txt")  // 悬空
try! fm.createSymbolicLink(atPath: root + "/Open/dirlink", withDestinationPath: root + "/Secret")
defer { try? fm.removeItem(atPath: root) }

let secret = BlockedPaths.canonical(root + "/Secret")
let folders = [secret, BlockedPaths.canonical(root + "/" + cafe)]
let home = NSHomeDirectory()
let rel = String(root.dropFirst(home.count + 1))  // 相对家目录

check("原样", BlockedPaths.match(root + "/Secret/a.txt", in: folders), true)
check("全小写", BlockedPaths.match(root.lowercased() + "/secret/a.txt", in: folders), true)
check("全大写末段", BlockedPaths.match(root + "/SECRET/a.txt", in: folders), true)
check("大小写+还不存在的文件", BlockedPaths.match(root + "/sEcReT/new/b.txt", in: folders), true)
check("firmlink", BlockedPaths.match("/System/Volumes/Data" + root + "/Secret/a.txt", in: folders), true)
check("NFD 写法", BlockedPaths.match(root + "/" + cafe.decomposedStringWithCanonicalMapping + "/x", in: folders), true)
check("悬空符号链接", BlockedPaths.match(root + "/Open/link", in: folders), true)
check("指向屏蔽目录的符号链接", BlockedPaths.match(root + "/Open/dirlink/a.txt", in: folders), true)
check("../ 绕回", BlockedPaths.match(root + "/Open/../Secret/a.txt", in: folders), true)
check("符号链接后接 ..", BlockedPaths.match(root + "/Open/dirlink/inner/../a.txt", in: folders), true)
check("前缀相同的兄弟目录不误拦", BlockedPaths.match(root + "/SecretNotes/a.txt", in: folders), false)
check("普通目录放行", BlockedPaths.match(root + "/Open/x.txt", in: folders), false)
check("上级目录本身放行", BlockedPaths.match(root, in: folders), false)

let mc = { (c: String, cwd: String?) in BlockedPaths.matchCommand(c, cwd: cwd, in: folders) }
check("命令 绝对路径", mc("cat \(root)/Secret/a.txt", nil), true)
check("命令 $HOME", mc("cat $HOME/\(rel)/Secret/a.txt", nil), true)
check("命令 \"$HOME\"", mc("cat \"$HOME\"/\(rel)/Secret/a.txt", nil), true)
check("命令 ${HOME}", mc("cat ${HOME}/\(rel)/secret/a.txt", nil), true)
check("命令 ~ 大小写", mc("cat ~/\(rel)/SECRET/a.txt", nil), true)
check("命令 cd 后相对", mc("cd ~/\(rel) && cat Secret/a.txt", nil), true)
check("命令 cwd 相对 ..", mc("cat ../Secret/a.txt", root + "/Open"), true)
check("命令 通配符", mc("cat ~/\(rel)/Se*t/a.txt", nil), true)
check("命令 --path=", mc("tool --path=\(root)/Secret", nil), true)
check("命令 单引号", mc("cat '\(root)/Secret/a.txt'", nil), true)
check("命令 兄弟目录不误拦", mc("ls ~/\(rel)/SecretNotes", nil), false)
check("命令 普通命令放行", mc("echo hello && ls ~/\(rel)/Open", nil), false)
check("cwd 在屏蔽目录里（大小写）", BlockedPaths.match(root.uppercased() + "/SECRET/inner", in: folders), true)

print(fails == 0 ? "全部通过" : "失败 \(fails) 条")
exit(fails == 0 ? 0 : 1)
