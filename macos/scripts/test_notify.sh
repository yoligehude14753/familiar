#!/bin/bash
# NotifyText.swift / NotifyAuth.swift 的回归测试（bugs-0.3.9.1 M13 / M22；站外通知照 Core push 戳，docs/design/push.md）：
# 通知文字清洗与 Android NotifyText 同口径、各类通知的标题 / 副标题 / 正文和打扰程度；通知授权首次 / 升级后首次各申请一次、页面状态细分。
# 跑法：bash macos/scripts/test_notify.sh；需要 Command Line Tools 的 swiftc。只用临时 UserDefaults suite，跑完删掉，不碰正式包的偏好。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-notify.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } else { print("ok   \(what)") } }

// ---- 分类与打扰程度
eq(NotifyText.kind(source: "task", notifyKind: "reminder"), .reminder, "notify_kind=reminder 优先")
eq(NotifyText.kind(source: "task", notifyKind: nil), .task, "定时任务结果")
eq(NotifyText.kind(source: "proactive", notifyKind: nil), .proactive, "主动结果")
eq(NotifyText.kind(source: "reply", notifyKind: nil), .reply, "聊天回复")
eq(NotifyText.kind(source: nil, notifyKind: nil), .reply, "没写来源当聊天回复")
eq(NotifyText.quiet(.reply), true, "聊天回复不打扰")
eq([NotifyText.Kind.reminder, .task, .proactive].map(NotifyText.quiet), [false, false, false], "提醒、定时任务、主动结果弹横幅")

// ---- 标题 / 副标题 / 正文（正文是 Core 的 notify_body 成品，原样显示）
typealias N = (title: String, subtitle: String, body: String)
func same(_ a: N, _ b: N, _ what: String) { eq([a.title, a.subtitle, a.body], [b.title, b.subtitle, b.body], what) }
same(NotifyText.note(kind: .reminder, category: "提醒", conversation: "[macr5] 横幅", notifyTitle: "notif-0391 任务", notifyBody: "mac-r2。"),
     ("提醒 · [macr5] 横幅", "", "mac-r2。"), "到点提醒：标题「提醒 · 旁聊名」，正文是提醒的事，不带任务名")
same(NotifyText.note(kind: .task, category: "定时任务", conversation: "旁聊 A", notifyTitle: "意日六城人口对照", notifyBody: "整理好了六个城市的人口。"),
     ("定时任务 · 旁聊 A", "意日六城人口对照", "整理好了六个城市的人口。"), "定时任务：notify_title 放副标题")
same(NotifyText.note(kind: .proactive, conversation: "Familiar", notifyTitle: nil, notifyBody: "冲突修完了，等你看一眼再合。", label: "目标 · 把 520 号改动的冲突修完 · 等你定"),
     ("目标 · 把 520 号改动的冲突修完 · 等你定", "", "冲突修完了，等你看一眼再合。"), "Core 给了标签：整行当标题，不再拼会话名")
same(NotifyText.note(kind: .task, category: "定时任务", conversation: "Familiar", notifyTitle: "每天看一眼汇率", notifyBody: "今天 7.12。", label: "定时任务 · 每天看一眼汇率"),
     ("定时任务 · 每天看一眼汇率", "", "今天 7.12。"), "标签里已有条目名：副标题不重复")
same(NotifyText.note(kind: .reminder, category: "提醒", conversation: "旁聊 A", notifyTitle: "任务名", notifyBody: "回电话", label: "  "),
     ("提醒 · 旁聊 A", "", "回电话"), "空标签当没有")
same(NotifyText.note(kind: .proactive, conversation: "", notifyTitle: "晚报", notifyBody: nil),
     ("晚报", "", ""), "没有会话名：条目标题升为标题；没有 notify_body 正文为空，不退回 preview")
same(NotifyText.note(kind: .reply, conversation: "旁聊 A", notifyTitle: nil, notifyBody: "好的，已经改完了。"),
     ("旁聊 A", "", "好的，已经改完了。"), "旁聊回复：会话名，没有类别")
same(NotifyText.note(kind: .task, category: "定时任务", conversation: "", notifyTitle: "定时任务", notifyBody: "x"),
     ("定时任务", "", "x"), "副标题和标题相同时不重复")
eq(NotifyText.note(kind: .reply, conversation: String(repeating: "旁", count: 40), notifyTitle: nil, notifyBody: "x").title.count,
   NotifyText.convMax, "会话名截到 24 字")
eq(NotifyText.note(kind: .reply, conversation: "", notifyTitle: nil, notifyBody: String(repeating: "字", count: 400)).body.count, 400, "正文不再截，Core 定长度")

// ---- 授权：什么时候申请
eq(NotifyAuth.shouldAsk(status: "not_determined", askedBuild: nil, build: "451338"), true, "首次打开申请")
eq(NotifyAuth.shouldAsk(status: "not_determined", askedBuild: "451338", build: "451338"), false, "同一构建只申请一次")
eq(NotifyAuth.shouldAsk(status: "not_determined", askedBuild: "451338", build: "452000"), true, "升级后首次打开再申请一次")
eq(NotifyAuth.shouldAsk(status: "granted", askedBuild: nil, build: "1"), false, "已允许不申请")
eq(NotifyAuth.shouldAsk(status: "denied", askedBuild: nil, build: "1"), false, "用户没允许过：不追着问")

let suite = "pam-test-notify-\(getpid())"
let d = UserDefaults(suiteName: suite)!
NotifyAuth.record(d, build: "7", error: true, statusAfter: "not_determined")
eq(d.string(forKey: NotifyAuth.askedBuildKey), "7", "记下申请过的构建")
eq(NotifyAuth.detail(status: "not_determined", failed: NotifyAuth.failed(d)), "request_failed", "系统直接拒掉（没弹框）")
NotifyAuth.record(d, build: "7", error: false, statusAfter: "granted")
eq(NotifyAuth.detail(status: "granted", failed: NotifyAuth.failed(d)), "granted", "允许后")
NotifyAuth.record(d, build: "8", error: true, statusAfter: "denied")
eq(NotifyAuth.detail(status: "denied", failed: NotifyAuth.failed(d)), "denied", "用户拒绝")
eq(NotifyAuth.detail(status: "not_determined", failed: false), "not_determined", "还没申请过")

// ---- 站外通知：照 Core 的 push 戳（docs/design/push.md）
eq(PushGate.stamp([:]), .legacy, "没有 push 键 = 旧 Core")
eq(PushGate.stamp(["push": NSNull()]), .off, "push=null 只在站内")
eq(PushGate.stamp(["push": ["cls": "blocked"]]), .on(cls: "blocked", alert: true), "没写 alert 当响")
eq(PushGate.stamp(["push": ["cls": "urgent", "alert": false]]), .on(cls: "urgent", alert: false), "间隔内不响")
eq(PushGate.showNow(cls: "blocked", foreground: false, viewing: false), true, "不在前台照弹")
eq(PushGate.showNow(cls: "blocked", foreground: true, viewing: false), false, "Familiar 在前台不弹")
eq(PushGate.showNow(cls: "asked", foreground: true, viewing: false), true, "你要的提醒：前台但在别的会话照弹")
eq(PushGate.showNow(cls: "asked", foreground: true, viewing: true), false, "你要的提醒：正看着那个会话不弹")
eq(PushGate.key(["push": ["cls": "asked", "key": "asked:run:r1"]]), "asked:run:r1", "去重键给 push.shown")
eq(PushGate.key(["push": ["cls": "asked"]]), nil, "旧 Core 不带 key")
eq([PushGate.loud(cls: "blocked", kind: .reply), PushGate.loud(cls: "asked", kind: .reply)], [true, true], "卡在你身上的、你要的：横幅加声音，不看来源")
eq([PushGate.loud(cls: "urgent", kind: .reply), PushGate.loud(cls: nil, kind: .reply), PushGate.loud(cls: "urgent", kind: .proactive)], [false, false, true], "其余按来源")
// 补推按 seq 判（r2 S20-F1）：共享用例 proto/vectors/notify_replay.json（同 web / Android），这里跑 replay 那几条；fresh 边界在 CoreClock（< 600000）
let vecURL = URL(fileURLWithPath: "../proto/vectors/notify_replay.json")
if let data = try? Data(contentsOf: vecURL), let vec = try? JSONSerialization.jsonObject(with: data) as? [String: Any], let cases = vec["cases"] as? [[String: Any]] {
    var n = 0
    for c in cases {
        guard let i = c["input"] as? [String: Any], i["kind"] as? String == "replay" else { continue }
        n += 1
        eq(PushGate.replaySkips(seq: i["seq"] as? Int ?? 0, helloSeq: i["hello_seq"] as? Int ?? 0, offlineMs: (i["offline_ms"] as? NSNumber)?.doubleValue ?? 0, cls: i["cls"] as? String),
           c["expect"] as? Bool ?? false, "共享用例：\(c["name"] as? String ?? "")")
    }
    eq(n > 0, true, "共享用例读到了 replay 条目")
} else { fails += 1; print("FAIL 读不到 proto/vectors/notify_replay.json（要在 macos/ 下跑）") }
eq(PushGate.classes(d), PushGate.all, "没存过 = 三类都推")
PushGate.save(["classes": ["blocked"]], d)
eq([PushGate.pushes("blocked", d), PushGate.pushes("asked", d)], [true, false], "只推等你处理的事")
PushGate.save(["classes": [String]()], d)
eq(PushGate.pushes("blocked", d), false, "都不推")
d.removePersistentDomain(forName: suite)
print(fails == 0 ? "全部通过" : "\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
MAIN
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/NotifyText.swift Sources/PamMac/NotifyAuth.swift) "$OUT/main.swift"
"$OUT/run"
rm -f "$HOME/Library/Preferences/pam-test-notify-"*.plist
