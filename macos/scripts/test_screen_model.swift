// 读屏 / 找控件 / 被屏蔽 App 的纯逻辑测试（ScreenModel.swift）。跑法：bash macos/scripts/test_screen_model.sh
import Foundation

var fails = 0
func check(_ name: String, _ ok: Bool) {
    if !ok { fails += 1 }
    print(ok ? "ok  " : "FAIL", name)
}

func el(_ role: String, title: String = "", value: String = "", desc: String = "", ph: String = "",
        frame: CGRect? = CGRect(x: 10, y: 10, width: 100, height: 20), enabled: Bool = true, depth: Int = 1) -> UIElement {
    var e = UIElement(role: role)
    e.title = title; e.value = value; e.desc = desc; e.placeholder = ph; e.frame = frame; e.enabled = enabled; e.depth = depth
    return e
}

// find：完全相等 > 前缀 > 包含；按钮优先；禁用、没坐标靠后
let els = [
    el("AXStaticText", title: "发送邮件的说明", frame: CGRect(x: 0, y: 0, width: 50, height: 10)),
    el("AXButton", title: "发送", frame: CGRect(x: 200, y: 300, width: 60, height: 24)),
    el("AXButton", title: "发送", frame: nil),
    el("AXButton", title: "发送草稿", frame: CGRect(x: 0, y: 100, width: 60, height: 24)),
    el("AXTextField", ph: "搜索", frame: CGRect(x: 0, y: 40, width: 200, height: 24)),
    el("AXButton", title: "Send", enabled: false),
]
let hits = ScreenModel.find(els, text: "发送")
check("完全相等的按钮排第一", hits.first?.0.title == "发送" && hits.first?.0.frame != nil)
check("中心坐标", hits.first?.0.center == CGPoint(x: 230, y: 312))
check("前缀排在包含前面", hits.firstIndex { $0.0.title == "发送草稿" }! < hits.firstIndex { $0.0.title == "发送邮件的说明" }!)
check("没坐标的排在有坐标的后面", hits.firstIndex { $0.0.frame == nil }! > hits.firstIndex { $0.0.title == "发送草稿" }!)
check("占位文字也能找", ScreenModel.find(els, text: "搜索").first?.0.role == "AXTextField")
check("不分大小写", ScreenModel.find(els, text: "send").first?.0.title == "Send")
check("role 过滤：text_field", ScreenModel.find(els, text: "搜索", role: "AXTextField").count == 1)
check("role 过滤后按钮里没有搜索框", ScreenModel.find(els, text: "搜索", role: "AXButton").isEmpty)
check("空查询不匹配", ScreenModel.find(els, text: "  ").isEmpty)
check("limit", ScreenModel.find(els, text: "发送", limit: 2).count == 2)
check("全角半角", ScreenModel.score(el("AXButton", title: "ＯＫ"), text: "ok") > 0)

// outline：纯容器不列，带坐标，标禁用
let tree = [
    el("AXWindow", title: "邮件", depth: 0),
    el("AXGroup", depth: 1),
    el("AXButton", title: "发送", frame: CGRect(x: 200, y: 300, width: 60, height: 24), depth: 2),
    el("AXTextField", value: "hello", ph: "主题", depth: 2),
    el("AXButton", title: "删除", enabled: false, depth: 2),
]
let o = ScreenModel.outline(tree)
check("容器不列", o.lines.count == 4 && !o.lines.contains { $0.contains("Group") })
check("行带坐标", o.lines[1].contains("Button \"发送\" @(230,312)"))
check("值写在名字后面", o.lines[2].contains("\"主题\" = hello"))
check("禁用", o.lines[3].hasSuffix("(disabled)"))
check("缩进按深度", o.lines[1].hasPrefix("    [1]"))
check("截断", ScreenModel.outline(tree, maxLines: 2).truncated && ScreenModel.outline(tree, maxLines: 2).lines.count == 2)

// 脚本里点名的 App
check("tell application", ScreenModel.scriptApps("tell application \"Mail\" to activate") == ["Mail"])
check("JXA Application()", ScreenModel.scriptApps("Application('Messages').send()") == ["Messages"])
check("application id", ScreenModel.scriptApps("tell application id \"com.apple.Notes\"\nend tell").contains("com.apple.Notes"))
check("多个去重", Set(ScreenModel.scriptApps("tell app \"Finder\"\ntell application \"Finder\"\nApplication(\"Safari\")")) == ["Finder", "Safari"])
check("没有 App", ScreenModel.scriptApps("display dialog \"hi\"").isEmpty)

// 被屏蔽的 App：名字或 bundle id，不分大小写
check("名字命中", ScreenModel.appBlocked("Messages", in: ["messages"]) == "messages")
check("bundle id 命中", ScreenModel.appBlocked("信息", bundleID: "com.apple.MobileSMS", in: ["com.apple.mobilesms"]) != nil)
check("不命中", ScreenModel.appBlocked("Safari", bundleID: "com.apple.Safari", in: ["Mail"]) == nil)
check("子串不算", ScreenModel.appBlocked("Mail", in: ["Mailbox"]) == nil)

// 截图尺寸：按 points，宽超了等比缩
let (w1, h1, p1) = ScreenModel.scaledSize(points: CGSize(width: 1440, height: 900), maxWidth: 1600)
check("不超不缩", w1 == 1440 && h1 == 900 && p1 == 1)
let (w2, h2, p2) = ScreenModel.scaledSize(points: CGSize(width: 3200, height: 1800), maxWidth: 1600)
check("超了减半", w2 == 1600 && h2 == 900 && p2 == 2)

// 输入分段
let chunks = ScreenModel.typeChunks(String(repeating: "中", count: 45))
check("分段长度", chunks.count == 3 && chunks.allSatisfy { $0.utf16.count <= 20 } && chunks.joined() == String(repeating: "中", count: 45))
let emoji = String(repeating: "👨‍👩‍👧", count: 5)
check("不拆 emoji", ScreenModel.typeChunks(emoji).joined() == emoji && ScreenModel.typeChunks(emoji).allSatisfy { $0.count >= 1 })

// 菜单栏状态项：刘海挡住的标出来，没刘海不标
let behind = el("AXMenuBarItem", title: "计算中…", frame: CGRect(x: 660, y: 0, width: 30, height: 24))
let visible = el("AXMenuBarItem", title: "37 GB", frame: CGRect(x: 900, y: 0, width: 50, height: 24))
check("刘海后面", ScreenModel.hiddenByNotch(behind.frame!, notchLeft: 610, notchRight: 860))
check("刘海右边看得见", !ScreenModel.hiddenByNotch(visible.frame!, notchLeft: 610, notchRight: 860))
check("没刘海不标", !ScreenModel.hiddenByNotch(behind.frame!, notchLeft: nil, notchRight: nil))
let xl = ScreenModel.extrasLines([behind, visible], notchLeft: 610, notchRight: 860)
check("状态项行带标题和坐标", xl.count == 2 && xl[0].contains("\"计算中…\"") && xl[0].contains("@(675,12)") && xl[0].hasSuffix("(hidden_by_notch)"))
check("看得见的不标", !xl[1].contains("hidden_by_notch"))

print(fails == 0 ? "全部通过" : "\(fails) 项失败")
exit(fails == 0 ? 0 : 1)
