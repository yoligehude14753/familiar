// 照片里命中敏感规则的不出设备：从 macos/Sources/PamMac/IngestImages.swift 的 ImageSensitive 原样搬来（同 Core images.sensitive、Android ImageSensitive 一套词表），
// 改那边要同步这里。
import Foundation

/// 敏感的不出设备（A.4 最后一条）：取出的文字命中任一条，这张图不传、不上报内容。回命中的是哪一类（同 Core 的 sensitive 取值），没命中回 nil。
/// Core 入库时还会再拦一遍（core/src/pam/ingest/images.py 的 sensitive）；这里的词表不比它少，免得 Core 会删的图先传了出去
enum ImageSensitive {
    private static func re(_ p: String) -> NSRegularExpression { try! NSRegularExpression(pattern: p, options: [.caseInsensitive]) }

    /// 4–8 位数字（数字之间可以隔一个空格：验证码输入框一格一个数字）
    private static let code = #"(?<![0-9])(?:[0-9][ \t]?){3,7}[0-9](?![0-9])"#
    private static let otpWord = #"(?:验证码|校验码|动态码|动态密码|verification code|security code|one[- ]time (?:pass)?code|(?<![a-z])otp(?![a-z]))"#
    /// 「附近」= 中间隔着不超过 24 个非数字的字（取出的文字一行一行，验证码常在下一行）
    private static let otpRE = re(otpWord + #"[^0-9]{0,24}"# + code)
    private static let otpBeforeRE = re(code + #"[^0-9]{0,24}"# + otpWord)
    private static let payRE = re(#"付款码|收款码|收付款|向商家付款|扫一扫付款|出示付款|payment code|pay(?:ment)? qr"#)
    /// 证件页上才有的字样；聊天里提到「护照」「驾驶证」不算（和 Core 的 images.sensitive、Android 的 ImageSensitive 同一套）
    private static let idWordRE = re(#"居民身份证|公民身份号码|签发机关|护照号|passport no|机动车驾驶证|港澳居民来往内地通行证|往来港澳通行证"#)
    private static let idRE = re(#"(?<![0-9a-z])[0-9]{17}[0-9x](?![0-9a-z])"#)
    /// 银行卡号的写法：四位一组（空格或短横隔开）。光是一串连着的、过 Luhn 的数字不算：订单号十个里有一个过得了
    private static let cardRE = re(#"(?<![0-9])[0-9]{4}[ -][0-9]{4}[ -][0-9]{4}[ -][0-9]{4}(?:[ -][0-9]{1,3})?(?![0-9])"#)
    /// 有「卡号 / 银行卡」这类字样时，数字之间随便怎么隔都算
    private static let cardWordRE = re(#"卡号|银行卡|信用卡|储蓄卡|借记卡|有效期|card ?number|valid thru|cardholder"#)
    private static let looseDigitsRE = re(#"(?<![0-9])(?:[0-9][ -]?){12,18}[0-9](?![0-9])"#)
    private static let secretRE = re(#"助记词|私钥|恢复短语|recovery phrase|seed phrase|private key|(?<![a-z])cvv2?(?![a-z])|(?<![a-z])cvc(?![a-z])|安全码[^\n]{0,6}[0-9]{3}"#)

    static func reason(_ text: String) -> String? {
        let s = (text.applyingTransform(.fullwidthToHalfwidth, reverse: false) ?? text).lowercased()
        let ns = s as NSString
        let all = NSRange(location: 0, length: ns.length)
        func hit(_ r: NSRegularExpression) -> Bool { r.firstMatch(in: s, range: all) != nil }
        func card(_ r: NSRegularExpression) -> Bool { r.matches(in: s, range: all).contains { luhn(ns.substring(with: $0.range).filter(\.isNumber)) } }
        if hit(otpRE) || hit(otpBeforeRE) { return "otp" }
        if hit(payRE) { return "payment_code" }
        if hit(idWordRE) || idRE.matches(in: s, range: all).contains(where: { idNumber(ns.substring(with: $0.range)) }) { return "id_doc" }
        if card(cardRE) || (hit(cardWordRE) && card(looseDigitsRE)) { return "bank_card" }
        if hit(secretRE) { return "secret" }
        return nil
    }

    /// 18 位身份证号的校验位（GB 11643：前 17 位加权求和模 11）
    static func idNumber(_ s: String) -> Bool {
        let c = Array(s.uppercased().utf8)
        guard c.count == 18 else { return false }
        let weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
        var sum = 0
        for i in 0..<17 {
            guard c[i] >= 48, c[i] <= 57 else { return false }
            sum += Int(c[i] - 48) * weights[i]
        }
        return c[17] == Array("10X98765432".utf8)[sum % 11]
    }

    /// 银行卡号的 Luhn 校验（13–19 位）：从右往左隔一位乘 2，各位数字之和能被 10 整除
    static func luhn(_ digits: String) -> Bool {
        var sum = 0, double = false
        for ch in digits.utf8.reversed() {
            guard ch >= 48, ch <= 57 else { return false }
            var d = Int(ch - 48)
            if double { d *= 2; if d > 9 { d -= 9 } }
            sum += d
            double.toggle()
        }
        return (13...19).contains(digits.utf8.count) && sum % 10 == 0
    }
}
