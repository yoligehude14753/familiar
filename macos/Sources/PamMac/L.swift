// 原生文案：key 是中文原文（含 %@ / %d 占位），en.lproj/Localizable.strings 给英文。语言由构建版本决定（build_app.sh --locale），
// 每个 .app 只含一种 lproj，不跟随系统；这里按 Info.plist 的 PamLocale 直接读那一个 lproj，避免系统语言影响。
// 用法：L("登录已失效，请重新登录")、L("带 %@ 的中文原文", value)。SwiftUI 字面量 Text("…") 自动走同一张表。
import Foundation

private let isEnglish = (Bundle.main.object(forInfoDictionaryKey: "PamLocale") as? String) == "en"

/// 窗口标题：英文版是 "Familiar Global"，中文版是 "Familiar"（与 build_app.sh 的包名一致）。
let appTitle = (Bundle.main.object(forInfoDictionaryKey: "PamAppTitle") as? String).flatMap { $0.isEmpty ? nil : $0 } ?? (isEnglish ? "Familiar Global" : "Familiar")

/// 产品名（App 自己说话时用：确认框、回给模型的话）。英文渠道包的 App 名是 Familiar Global，产品名两版都是 Familiar，
/// 和 web 权限页、Android 一致；只有指引用户去「系统设置」里找这个 App 时才用 appTitle（系统里显示的是包名）。
let productName = "Familiar"

/// 按渠道包语言格式化（金额等），不跟系统语言
let packLocale = Locale(identifier: isEnglish ? "en_US" : "zh_CN")

private let table: Bundle = {
    let loc = isEnglish ? "en" : "zh-Hans"
    return Bundle.main.path(forResource: loc, ofType: "lproj").flatMap(Bundle.init(path:)) ?? .main
}()

func L(_ key: String, _ args: CVarArg...) -> String {
    let s = table.localizedString(forKey: key, value: key, table: nil)
    return args.isEmpty ? s : String(format: s, arguments: args)
}
