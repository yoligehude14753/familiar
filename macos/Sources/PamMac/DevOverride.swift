// 前端地址覆盖（开发者选项 web_override）只在 debug 构建生效；release 包（正式版、OTA 包）一律当作没有，存着旧值也不用。
// 否则测试残留的覆盖（如 https://familiar.yoliyoli.uk/）会让正式版启动后先等前端超时再换入口，29～51 s 亮「暂时连不上」（11-05 实测）。
// 测试：macos/scripts/test_dev_override.sh（debug / release 各编一次）
enum DevOverride {
    #if DEBUG
    static let enabled = true
    #else
    static let enabled = false
    #endif

    /// 存的覆盖值 → 实际使用的值；release 恒为空
    static func effective(_ stored: String?) -> String { enabled ? (stored ?? "") : "" }
}
