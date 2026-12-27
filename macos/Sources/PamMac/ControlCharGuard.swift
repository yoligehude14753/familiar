import Foundation

/// Unicode-scalar CR / LF / NUL 检查：Swift `String.contains("\r")` 按扩展字形簇比较，会把 `\r\n` 当作单个
/// Character 从而漏检 CRLF 注入。所有路径、HTTP 头与 SSH 密码边界统一调用此 scalar 级守卫（先检原始串，再做 trim）。
enum ControlCharGuard {
    static func hasCRorLF(_ s: String) -> Bool {
        s.unicodeScalars.contains { $0 == "\r" || $0 == "\n" }
    }

    static func hasCRorLFOrNul(_ s: String) -> Bool {
        s.unicodeScalars.contains { $0 == "\r" || $0 == "\n" || $0.value == 0 }
    }
}
