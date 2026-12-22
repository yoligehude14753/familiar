// 邮件正文抽取：.emlx（首行是 RFC 822 正文的字节数，后面跟 Apple 的 plist）→ 头 + 纯文本正文。
// multipart/alternative 取 text/plain，没有就把 text/html 去标签；multipart/mixed 把各个文本段接起来，附件只记文件名。
// 支持 base64 / quoted-printable、常见字符集（utf-8、gbk/gb2312/gb18030、big5、iso-8859-*、windows-125x）和 RFC 2047 编码的头。只依赖 Foundation。
import Foundation

enum MIME {
    struct Part {
        var headers: [String: String]
        var body: Data
    }

    struct Message {
        var headers: [String: String]
        var text: String
        var attachments: [String]
    }

    /// .emlx → RFC 822 原文
    static func emlxPayload(_ d: Data) -> Data {
        guard let nl = d.firstIndex(of: 0x0A), let n = Int(String(decoding: d[d.startIndex..<nl], as: UTF8.self).trimmingCharacters(in: .whitespaces)) else { return d }
        let start = d.index(after: nl)
        let end = min(d.endIndex, start + n)
        return d.subdata(in: start..<end)
    }

    static func parse(_ raw: Data) -> Message {
        let p = split(raw)
        var atts: [String] = []
        let text = textOf(p, attachments: &atts)
        return Message(headers: p.headers, text: text.trimmingCharacters(in: .whitespacesAndNewlines), attachments: atts)
    }

    // MARK: 头与正文

    static func split(_ raw: Data) -> Part {
        let bytes = [UInt8](raw)
        var i = 0, headerEnd = bytes.count, bodyStart = bytes.count
        while i < bytes.count {
            if bytes[i] == 0x0A {
                if i + 1 < bytes.count, bytes[i + 1] == 0x0A { headerEnd = i; bodyStart = i + 2; break }
                if i + 2 < bytes.count, bytes[i + 1] == 0x0D, bytes[i + 2] == 0x0A { headerEnd = i; bodyStart = i + 3; break }
            }
            i += 1
        }
        let headText = String(decoding: bytes[0..<headerEnd], as: UTF8.self)
        var headers: [String: String] = [:]
        var lastKey: String?
        for line in headText.components(separatedBy: "\n") {
            let l = line.hasSuffix("\r") ? String(line.dropLast()) : line
            if let f = l.first, f == " " || f == "\t", let k = lastKey {
                headers[k, default: ""] += " " + l.trimmingCharacters(in: .whitespaces)
                continue
            }
            guard let c = l.firstIndex(of: ":") else { continue }
            let k = l[..<c].trimmingCharacters(in: .whitespaces).lowercased()
            let v = l[l.index(after: c)...].trimmingCharacters(in: .whitespaces)
            if headers[k] == nil { headers[k] = v }
            lastKey = k
        }
        let body = bodyStart < bytes.count ? Data(bytes[bodyStart...]) : Data()
        return Part(headers: headers, body: body)
    }

    /// Content-Type 的主类型和参数：text/plain; charset="utf-8" → ("text/plain", ["charset": "utf-8"])
    static func params(_ v: String?) -> (String, [String: String]) {
        guard let v else { return ("text/plain", [:]) }
        var out: [String: String] = [:]
        let segs = v.split(separator: ";").map { $0.trimmingCharacters(in: .whitespaces) }
        for s in segs.dropFirst() {
            guard let eq = s.firstIndex(of: "=") else { continue }
            var val = s[s.index(after: eq)...].trimmingCharacters(in: .whitespaces)
            if val.hasPrefix("\""), val.hasSuffix("\""), val.count >= 2 { val = String(val.dropFirst().dropLast()) }
            out[s[..<eq].trimmingCharacters(in: .whitespaces).lowercased()] = val
        }
        return ((segs.first ?? "text/plain").lowercased(), out)
    }

    static func textOf(_ p: Part, attachments: inout [String]) -> String {
        let (type, prm) = params(p.headers["content-type"])
        let disp = params(p.headers["content-disposition"])
        let fname = disp.1["filename"] ?? prm["name"]
        if disp.0 == "attachment" || (fname != nil && !type.hasPrefix("text/")) {
            if let f = fname { attachments.append(decodeHeader(f)) }
            return ""
        }
        if type.hasPrefix("multipart/"), let b = prm["boundary"] {
            let parts = multipart(p.body, boundary: b)
            if type == "multipart/alternative" {
                if let plain = parts.first(where: { params($0.headers["content-type"]).0 == "text/plain" }) { return textOf(plain, attachments: &attachments) }
                if let html = parts.last(where: { params($0.headers["content-type"]).0 == "text/html" }) { return textOf(html, attachments: &attachments) }
                return parts.last.map { textOf($0, attachments: &attachments) } ?? ""
            }
            return parts.map { textOf($0, attachments: &attachments) }.filter { !$0.isEmpty }.joined(separator: "\n\n")
        }
        if type == "message/rfc822" { return parse(p.body).text }
        guard type.hasPrefix("text/") else { return "" }
        let data = transfer(p.body, p.headers["content-transfer-encoding"])
        let s = decode(data, charset: prm["charset"])
        return type == "text/html" ? htmlText(s) : s
    }

    static func multipart(_ body: Data, boundary: String) -> [Part] {
        let delim = [UInt8](("--" + boundary).utf8)
        let b = [UInt8](body)
        var starts: [Int] = []
        var i = 0
        while i + delim.count <= b.count {
            if (i == 0 || b[i - 1] == 0x0A), b[i] == delim[0], Array(b[i..<i + delim.count]) == delim { starts.append(i); i += delim.count; continue }
            i += 1
        }
        var parts: [Part] = []
        for (k, s) in starts.enumerated() {
            var a = s + delim.count
            if a + 1 < b.count, b[a] == 0x2D, b[a + 1] == 0x2D { break }  // --boundary-- 结束
            while a < b.count, b[a] != 0x0A { a += 1 }
            a += 1
            var e = k + 1 < starts.count ? starts[k + 1] : b.count
            if e > a, b[e - 1] == 0x0A { e -= 1 }
            if e > a, b[e - 1] == 0x0D { e -= 1 }
            guard a < e else { continue }
            parts.append(split(Data(b[a..<e])))
        }
        return parts
    }

    static func transfer(_ d: Data, _ enc: String?) -> Data {
        switch (enc ?? "").lowercased().trimmingCharacters(in: .whitespaces) {
        case "base64":
            let s = String(decoding: d, as: UTF8.self).components(separatedBy: .whitespacesAndNewlines).joined()
            return Data(base64Encoded: s, options: .ignoreUnknownCharacters) ?? d
        case "quoted-printable": return quotedPrintable(d)
        default: return d
        }
    }

    static func quotedPrintable(_ d: Data, underscoreSpace: Bool = false) -> Data {
        let b = [UInt8](d)
        var out: [UInt8] = []
        out.reserveCapacity(b.count)
        var i = 0
        func hex(_ c: UInt8) -> UInt8? {
            switch c {
            case 0x30...0x39: return c - 0x30
            case 0x41...0x46: return c - 0x41 + 10
            case 0x61...0x66: return c - 0x61 + 10
            default: return nil
            }
        }
        while i < b.count {
            let c = b[i]
            if c == 0x3D {
                if i + 1 < b.count, b[i + 1] == 0x0A { i += 2; continue }
                if i + 2 < b.count, b[i + 1] == 0x0D, b[i + 2] == 0x0A { i += 3; continue }
                if i + 2 < b.count, let h = hex(b[i + 1]), let l = hex(b[i + 2]) { out.append(h << 4 | l); i += 3; continue }
            }
            out.append(underscoreSpace && c == 0x5F ? 0x20 : c)
            i += 1
        }
        return Data(out)
    }

    static func decode(_ d: Data, charset: String?) -> String {
        let cs = (charset ?? "utf-8").lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "\" "))
        if cs == "utf-8" || cs == "utf8" || cs == "us-ascii" || cs.isEmpty {
            return String(data: d, encoding: .utf8) ?? String(decoding: d, as: UTF8.self)
        }
        let name = (cs == "gb2312" || cs == "gbk") ? "gb18030" : cs
        let cf = CFStringConvertIANACharSetNameToEncoding(name as CFString)
        if cf != kCFStringEncodingInvalidId {
            let enc = String.Encoding(rawValue: CFStringConvertEncodingToNSStringEncoding(cf))
            if let s = String(data: d, encoding: enc) { return s }
        }
        return String(decoding: d, as: UTF8.self)
    }

    private static let encodedWord = try! NSRegularExpression(pattern: #"=\?([^?]+)\?([bBqQ])\?([^?]*)\?="#)

    /// RFC 2047：=?utf-8?B?...?= / =?gbk?Q?...?=；相邻编码字之间的空白去掉
    static func decodeHeader(_ s: String) -> String {
        let ns = s as NSString
        let ms = encodedWord.matches(in: s, range: NSRange(location: 0, length: ns.length))
        guard !ms.isEmpty else { return s }
        var out = "", last = 0
        for m in ms {
            let gap = ns.substring(with: NSRange(location: last, length: m.range.location - last))
            if !(last > 0 && gap.trimmingCharacters(in: .whitespaces).isEmpty) { out += gap }
            let cs = ns.substring(with: m.range(at: 1)), mode = ns.substring(with: m.range(at: 2)).lowercased()
            let payload = ns.substring(with: m.range(at: 3))
            let data = mode == "b" ? (Data(base64Encoded: payload, options: .ignoreUnknownCharacters) ?? Data())
                : quotedPrintable(Data(payload.utf8), underscoreSpace: true)
            out += decode(data, charset: cs)
            last = m.range.location + m.range.length
        }
        return out + ns.substring(from: last)
    }

    private static let dropBlocks = try! NSRegularExpression(pattern: #"(?is)<(script|style|head)\b.*?</\1\s*>"#)
    private static let breaks = try! NSRegularExpression(pattern: #"(?i)<\s*(br|/p|/div|/tr|/li|/h[1-6])\b[^>]*>"#)
    private static let tags = try! NSRegularExpression(pattern: #"<[^>]+>"#)
    private static let blankLines = try! NSRegularExpression(pattern: #"\n[ \t]*\n[ \t\n]*"#)

    static func htmlText(_ html: String) -> String {
        var s = html
        for (re, rep) in [(dropBlocks, ""), (breaks, "\n"), (tags, "")] {
            s = re.stringByReplacingMatches(in: s, range: NSRange(location: 0, length: (s as NSString).length), withTemplate: rep)
        }
        for (k, v) in [("&nbsp;", " "), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", "\""), ("&#39;", "'"), ("&apos;", "'"), ("&amp;", "&")] {
            s = s.replacingOccurrences(of: k, with: v)
        }
        s = blankLines.stringByReplacingMatches(in: s, range: NSRange(location: 0, length: (s as NSString).length), withTemplate: "\n\n")
        return s.trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
