// 后台操作应用提示条的纯逻辑测试（OperateLease.swift，T-133）。跑法：bash macos/scripts/test_operate_lease.sh
// 时间全用固定的 Date(timeIntervalSince1970:)，不看真实时钟。
import CoreGraphics
import Foundation

var fails = 0
func check(_ name: String, _ ok: Bool) {
    if !ok { fails += 1 }
    print(ok ? "ok  " : "FAIL", name)
}

let t0 = Date(timeIntervalSince1970: 1_800_000_000)
func at(_ s: TimeInterval) -> Date { t0.addingTimeInterval(s) }
let safari = OpWindow(id: 11, pid: 501, app: "Safari", bounds: CGRect(x: 0, y: 25, width: 1200, height: 800))
let notes = OpWindow(id: 12, pid: 502, app: "备忘录", bounds: CGRect(x: 300, y: 100, width: 600, height: 500))
let mine = OpWindow(id: 13, pid: 999, app: "Familiar", bounds: CGRect(x: 0, y: 0, width: 2000, height: 2000))
let tiny = OpWindow(id: 14, pid: 503, app: "小部件", bounds: CGRect(x: 310, y: 110, width: 20, height: 20))

// 哪些命令挂提示条：改界面的才挂，只看的不挂
check("点击、输入、按键、切应用算在操作", ["computer.click", "computer.type", "computer.key", "computer.window.focus", "computer.drag", "computer.scroll", "computer.move"].allSatisfy(OperateLease.operating))
check("读屏、截图、列窗口不算", !["computer.read_screen", "computer.screenshot", "computer.window.list", "computer.find_element", "system.run"].contains(where: OperateLease.operating))
check("对话 id 从 params.session.id 取", OperateLease.session(["x": 1, "session": ["id": "s1"]]) == "s1")
check("旧 Core 不带对话 id：空串", OperateLease.session(["x": 1]) == "")

// 落点在哪个窗口：从上往下第一个包含它的，自己的窗口、太小的浮块跳过
let list = [mine, tiny, notes, safari]
check("点在备忘录上 → 备忘录", OperateLease.window(at: CGPoint(x: 400, y: 200), in: list, own: 999) == notes)
check("小浮块和自己的窗口不算", OperateLease.window(at: CGPoint(x: 315, y: 115), in: list, own: 999) == notes)
check("点在 Safari 别处 → Safari", OperateLease.window(at: CGPoint(x: 50, y: 700), in: list, own: 999) == safari)
check("哪都没点到 → nil", OperateLease.window(at: CGPoint(x: 5000, y: 5000), in: list, own: 999) == nil)
check("前台 App 最上面的窗口", OperateLease.window(of: 502, in: list) == notes)

// 同一个窗口同一时间只给一段对话
var l = OperateLease()
check("A 占 Safari", l.claim(safari, session: "A", run: "a1", now: at(0)) == .ok)
l.finish("a1", now: at(1))
check("A 接着用", l.claim(safari, session: "A", run: "a2", now: at(5)) == .ok)
check("B 想用 Safari → 正被别的对话用", l.claim(safari, session: "B", run: "b1", now: at(6)) == .busy(app: "Safari"))
check("B 用别的窗口可以", l.claim(notes, session: "B", run: "b2", now: at(6)) == .ok)
l.finish("b2", now: at(6))
l.finish("a2", window: OpWindow(id: 11, pid: 501, app: "Safari", bounds: CGRect(x: 100, y: 25, width: 1200, height: 800)), now: at(10))
check("做完一下：跟着窗口挪、命令划掉", l.holds[11]?.window.bounds.minX == 100 && l.holds[11]?.runs.isEmpty == true)
check("A 闲过 20 秒前还占着", l.claim(safari, session: "B", run: "b3", now: at(29)) == .busy(app: "Safari"))
check("闲够 20 秒让出来，B 能用", l.claim(safari, session: "B", run: "b4", now: at(30)) == .ok)
check("闲着的窗口到点收起", { var x = OperateLease(); _ = x.claim(notes, session: "A", run: "r", now: at(0)); x.finish("r", now: at(0)); return x.expire(at(20)) == [12] && x.holds.isEmpty }())
check("做完的命令再 finish 一次：什么都不做", { var x = OperateLease(); x.finish("nope", now: at(0)); return x.holds.isEmpty }())

// Lean overlay_leaks_after_long_confirm：命令还在跑（等确认框）时窗口不让出来，遮罩不会和租约对不上
var c = OperateLease()
_ = c.claim(safari, session: "A", run: "long", now: at(0))
check("等确认 25 秒：还占着，expire 不返回", c.expire(at(25)).isEmpty && c.holds[11] != nil)
check("等确认期间别的对话拿不走", c.claim(safari, session: "B", run: "b", now: at(26)) == .busy(app: "Safari"))
c.finish("long", now: at(30))
check("做完后 20 秒内还在", c.expire(at(49)).isEmpty)
check("做完满 20 秒才让出来", c.expire(at(50)) == [11])

// 停止：这段对话占着的窗口全收起、上面在跑的命令一起交出来掐掉；不留拒绝期（这一轮由 Core 结束），别的对话不受影响
var s = OperateLease()
_ = s.claim(safari, session: "A", run: "a1", now: at(0))
_ = s.claim(notes, session: "A", run: "a2", now: at(1))
_ = s.claim(OpWindow(id: 20, pid: 600, app: "Finder", bounds: CGRect(x: 0, y: 0, width: 500, height: 400)), session: "C", run: "c1", now: at(1))
let r = s.stop(session: "A")
check("A 的两个窗口都收起", r.released == [11, 12])
// Lean stop_mid_type_lands_more：停止交出这些窗口上还在跑的命令，调用方当场掐掉
check("停止交出在跑的命令", r.runs == ["a1", "a2"])
check("C 的窗口和命令还在", s.holds[20]?.session == "C" && s.holds[20]?.runs == ["c1"])
check("被掐掉的命令不再挂在任何窗口上", s.window(running: "a1") == nil && s.window(running: "a2") == nil)
check("停止后同会话下一次 claim 立即可用（新一轮）", s.claim(safari, session: "A", run: "a3", now: at(2)) == .ok)
check("新一轮的命令照常记在窗口上", s.holds[11]?.session == "A" && s.holds[11]?.runs == ["a3"])
check("没占窗口的对话点停止：什么都不放", s.stop(session: "nobody").released.isEmpty)

// 空会话（Core 没带对话 id）：停止只掐当前这一个操作，这台 Core 之后的操作照常
var e = OperateLease()
_ = e.claim(safari, session: "", run: "e1", now: at(0))
_ = e.claim(notes, session: "B", run: "b1", now: at(0))
let er = e.stop(session: "")
check("空会话停止只掐当前操作", er.runs == ["e1"] && er.released == [11])
check("空会话停止不动有对话 id 的", e.holds[12]?.session == "B" && e.holds[12]?.runs == ["b1"])
check("空会话停止后下一次操作立即可用", e.claim(safari, session: "", run: "e2", now: at(1)) == .ok)
check("自己按的键带标记", OperateLease.marker != 0)

print(fails == 0 ? "全部通过" : "失败 \(fails) 项")
exit(fails == 0 ? 0 : 1)
