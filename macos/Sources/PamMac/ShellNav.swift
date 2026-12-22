// 原生外壳的纯逻辑（bugs-0.3.9.3 MC27 / MC28）：菜单栏托盘里「正在进行」的列表、显示菜单的上一个 / 下一个旁聊、
// 标题栏双击按系统偏好缩放或最小化、回到哪些页面时把焦点放进输入框。只依赖 Foundation 和 L()：
// scripts/test_shell_nav.sh 单独编译它跑 Tests/PamMacTests/ShellNavTests.swift。界面接线在 MenuBar.swift、Shell.swift、WindowChrome.swift。
import Foundation

enum ShellNav {
    /// 托盘「正在进行」的一行：title 是会话名或任务名，detail 是状态，route 是点了要去的页面
    struct Running: Equatable {
        var title: String
        var detail: String
        var route: String
    }

    /// sessions.list 的 sessions + tasks.list 的 tasks → 正在进行的事：先列在回复 / 等确认的会话（按 Core 给的显示顺序），再列正在跑的定时任务；
    /// 只有后台件数（background > 0）的会话也算在忙。行数不在这里截，托盘菜单只列前几行
    static func running(sessions: [[String: Any]], tasks: [[String: Any]]) -> [Running] {
        var out: [Running] = []
        for s in sessions {
            let status = s["status"] as? String ?? "idle"
            let bg = s["background"] as? Int ?? 0
            guard status != "idle" || bg > 0, let sid = s["session_id"] as? String, !sid.isEmpty else { continue }
            let main = (s["is_primary"] as? Bool) == true || sid == "main"
            let raw = (s["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let title = main ? L("主要聊天") : (raw.isEmpty ? L("旁聊") : raw)
            let detail = status == "needs_approval" ? L("等你确认") : status == "working" ? L("正在回复") : L("后台 %d 项", bg)
            out.append(Running(title: title, detail: detail, route: chatHash(main ? nil : sid)))
        }
        for t in tasks where (t["state"] as? String) == "running" {
            let name = (t["name"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            out.append(Running(title: name.isEmpty ? L("定时任务") : name, detail: L("定时任务运行中"), route: "#/goals"))
        }
        return out
    }

    /// 聊天页的 hash 路由：nil / main = 主聊天
    static func chatHash(_ sid: String?) -> String {
        guard let sid, !sid.isEmpty, sid != "main" else { return "#/chat" }
        var q = URLComponents(); q.queryItems = [URLQueryItem(name: "s", value: sid)]
        return "#/chat?" + (q.percentEncodedQuery ?? "")
    }

    /// 侧栏旁聊的顺序（sessions.list 原样顺序，去掉主聊天和不在列表里的）
    static func sideOrder(_ sessions: [[String: Any]]) -> [String] {
        sessions.compactMap { s -> String? in
            guard let sid = s["session_id"] as? String, !sid.isEmpty, sid != "main", (s["is_primary"] as? Bool) != true,
                  (s["listed"] as? Bool) != false, (s["archived"] as? Bool) != true else { return nil }
            return sid
        }
    }

    /// 上一个 / 下一个旁聊（step = -1 / +1）：在旁聊里按列表顺序循环；不在任何旁聊（主聊天、别的页面）时下一个 = 第一个、上一个 = 最后一个
    static func cycle(_ order: [String], current: String?, step: Int) -> String? {
        guard !order.isEmpty else { return nil }
        guard let c = current, let i = order.firstIndex(of: c) else { return step >= 0 ? order.first : order.last }
        let n = order.count
        return order[((i + step) % n + n) % n]
    }

    /// 当前路由（去掉 "#/" 的 hash，如 "chat?s=…"）停在的旁聊；主聊天、草稿页、别的页面是 nil
    static func currentSide(route: String) -> String? {
        let parts = route.split(separator: "?", maxSplits: 1).map(String.init)
        guard parts.first == "chat", parts.count > 1 else { return nil }
        let s = URLComponents(string: "?" + parts[1])?.queryItems?.first { $0.name == "s" }?.value
        guard let s, !s.isEmpty, s != "main", s != "new" else { return nil }
        return s
    }

    /// 回到这一页时要不要把焦点放进输入框：聊天页（主聊天或已有旁聊）才要；新旁聊草稿页由页面自己聚焦，别的页面不动
    static func focusesComposer(route: String) -> Bool {
        let parts = route.split(separator: "?", maxSplits: 1).map(String.init)
        guard parts.first == "chat" else { return false }
        let s = parts.count > 1 ? URLComponents(string: "?" + parts[1])?.queryItems?.first { $0.name == "s" }?.value : nil
        return s != "new"
    }

    /// 双击标题栏：系统设置 › 桌面与程序坞「连按窗口标题栏以」（AppleActionOnDoubleClick：Maximize / Minimize / Fill / None，没设过 = 缩放）
    enum DoubleClick: Equatable { case zoom, minimize, none }
    static func doubleClick(_ pref: String?) -> DoubleClick {
        switch pref {
        case "Minimize": return .minimize
        case "None": return .none
        default: return .zoom
        }
    }
}
