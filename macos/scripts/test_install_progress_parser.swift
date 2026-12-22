// test_install_progress_parser.swift — InstallProgressParser 回归测试
// 跑法：sh macos/scripts/test_install_progress_parser.sh
import Foundation

// ─── 小型断言框架 ─────────────────────────────────────────────────────────────

var fails = 0

func expect(_ name: String, _ got: [InstallEvent], _ want: [InstallEvent]) {
    if got == want {
        print("ok  ", name)
    } else {
        fails += 1
        print("FAIL", name)
        print("     got:", got)
        print("    want:", want)
    }
}

func expectLog(_ name: String, _ got: [InstallEvent]) {
    let isLog: Bool
    if case .log = got.first, got.count == 1 { isLog = true } else { isLog = false }
    if isLog {
        print("ok  ", name)
    } else {
        fails += 1
        print("FAIL", name, "expected single .log, got:", got)
    }
}

// ─── 辅助 ────────────────────────────────────────────────────────────────────

func makeDetectJSON() -> (b64: String, data: Data) {
    let json = #"{"engine":"llama","version":"3.0"}"#
    let data = Data(json.utf8)
    return (data.base64EncodedString(), data)
}

// ─── 测试 1：完整正常序列（六步全走一遍）────────────────────────────────────

let p1 = InstallProgressParser()
var seq: [InstallEvent] = []
let normalLines: [(String, [InstallEvent])] = [
    // step 0 由编排层在 ssh 连上后直接推 done
    ("STEP:start:preflight", [.step(index: 1, state: .running)]),
    ("STEP:done:preflight",  [.step(index: 1, state: .done)]),
    ("STEP:start:download",  [.step(index: 2, state: .running)]),
    ("STEP:done:download",   [.step(index: 2, state: .done)]),
    ("STEP:start:install",   [.step(index: 3, state: .running)]),
    ("STEP:done:install",    []),                                   // install done → 无事件
    ("STEP:start:detect",    [.step(index: 3, state: .running)]),  // detect → running
    ("STEP:done:detect",     [.step(index: 3, state: .done)]),     // detect done → 3 done
    ("STEP:start:register",  [.step(index: 4, state: .running)]),
    ("STEP:done:register",   []),                                   // register done → 无事件
    ("STEP:start:start",     [.step(index: 4, state: .running)]),  // start → running
    ("STEP:done:start",      [.step(index: 4, state: .done)]),     // start done → 4 done
    // 步骤 5 由编排层在收到 start done 和 DETECT_RESULT 后推
]
for (line, want) in normalLines {
    expect("正常序列 \(line)", p1.feed(line: line), want)
}

// ─── 测试 2：中途失败（download 失败）──────────────────────────────────────

let p2 = InstallProgressParser()
expect("失败-download 开始",   p2.feed(line: "STEP:start:download"),
       [.step(index: 2, state: .running)])
expect("失败-download fail",   p2.feed(line: "STEP:fail:download:网络超时"),
       [.step(index: 2, state: .error("网络超时"))])

// ─── 测试 3：合并步骤失败 ──────────────────────────────────────────────────

let p3 = InstallProgressParser()
expect("install fail",  p3.feed(line: "STEP:fail:install:安装失败"),
       [.step(index: 3, state: .error("安装失败"))])
expect("detect fail",   p3.feed(line: "STEP:fail:detect:检测失败"),
       [.step(index: 3, state: .error("检测失败"))])
expect("register fail", p3.feed(line: "STEP:fail:register:注册失败"),
       [.step(index: 4, state: .error("注册失败"))])
expect("start fail",    p3.feed(line: "STEP:fail:start:进程未启动"),
       [.step(index: 4, state: .error("进程未启动"))])

// ─── 测试 4：DETECT_RESULT 正常 ──────────────────────────────────────────────

let p4 = InstallProgressParser()
let (b64, data) = makeDetectJSON()
expect("DETECT_RESULT 正常", p4.feed(line: "DETECT_RESULT:\(b64)"),
       [.detect(data)])

// ─── 测试 5：DETECT_RESULT 损坏（base64 非法）───────────────────────────────

let p5 = InstallProgressParser()
expectLog("DETECT_RESULT base64 非法", p5.feed(line: "DETECT_RESULT:!!!notbase64!!!"))

// ─── 测试 6：DETECT_RESULT base64 合法但不是 JSON ────────────────────────────

let p6 = InstallProgressParser()
let notJSON = Data("hello world".utf8).base64EncodedString()
expectLog("DETECT_RESULT 不是 JSON", p6.feed(line: "DETECT_RESULT:\(notJSON)"))

// ─── 测试 7：未知 id ─────────────────────────────────────────────────────────

let p7 = InstallProgressParser()
expectLog("未知 id",        p7.feed(line: "STEP:start:unknown_phase"))
expectLog("未知 id done",   p7.feed(line: "STEP:done:whatever"))
expectLog("未知 id fail",   p7.feed(line: "STEP:fail:mystery:msg"))
// 旧 id（已废弃）也当作未知 id 处理
expectLog("旧 id precheck", p7.feed(line: "STEP:start:precheck"))
expectLog("旧 id fetch",    p7.feed(line: "STEP:done:fetch"))
expectLog("旧 id build",    p7.feed(line: "STEP:start:build"))
expectLog("旧 id init",     p7.feed(line: "STEP:done:init"))
expectLog("旧 id config",   p7.feed(line: "STEP:start:config"))
expectLog("旧 id claim",    p7.feed(line: "STEP:done:claim"))
expectLog("旧 id health",   p7.feed(line: "STEP:start:health"))
expectLog("旧 id browser",  p7.feed(line: "STEP:done:browser"))

// ─── 测试 8：未知 verb ───────────────────────────────────────────────────────

let p8 = InstallProgressParser()
expectLog("未知 verb", p8.feed(line: "STEP:pause:preflight"))

// ─── 测试 9：行末有 \r ───────────────────────────────────────────────────────

let p9 = InstallProgressParser()
expect("\\r 结尾 start", p9.feed(line: "STEP:start:preflight\r"),
       [.step(index: 1, state: .running)])
expect("\\r 结尾 done",  p9.feed(line: "STEP:done:preflight\r"),
       [.step(index: 1, state: .done)])
expect("\\r 结尾普通日志", p9.feed(line: "Installing packages...\r"),
       [.log("Installing packages...")])

// ─── 测试 10：普通日志行 ─────────────────────────────────────────────────────

let p10 = InstallProgressParser()
expect("普通日志", p10.feed(line: "Some log output here"),
       [.log("Some log output here")])
expect("空行", p10.feed(line: ""), [.log("")])

// ─── 测试 11：格式不完整的 STEP 行 ───────────────────────────────────────────

let p11 = InstallProgressParser()
expectLog("STEP 只有 verb",   p11.feed(line: "STEP:start"))
expectLog("STEP 完全为空",    p11.feed(line: "STEP:"))

// ─── 结果 ────────────────────────────────────────────────────────────────────

if fails == 0 {
    print("\n✓ 全部通过")
} else {
    print("\n✗ \(fails) 个失败")
    exit(1)
}
