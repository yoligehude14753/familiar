// 配对文件认两种（同 Poki device.rs Pairing::read）：
//   lockdown 配对记录（Mac 上 ops/iphone/prepare.py 生成，键 HostID、SystemBUID、WiFiMACAddress、
//     Host/Root/Device 证书和私钥；走 :62078 + CoreDeviceProxy）
//   RemotePairing 文件（RPPairing，键 public_key、private_key、identifier；走 :49152）
// 这里只认格式、不验密钥；手机认不认要连上才知道（launcher 报 pairing）。
import Foundation

enum PairingKind: String, Codable {
    case lockdown, remote
}

enum LinkPairingFile {
    struct Parsed: Equatable {
        var kind: PairingKind
        /// lockdown 记录里的 UDID（有的话），用来和这台手机对一下
        var udid: String?
    }

    enum Problem: Error, Equatable {
        case notPlist
        case unknownFormat
        case tooLarge
    }

    /// 配对文件只有几 KB；超过这个数不是配对文件
    static let maxBytes = 256 * 1024

    static func parse(_ data: Data) throws -> Parsed {
        guard data.count <= maxBytes else { throw Problem.tooLarge }
        guard let plist = try? PropertyListSerialization.propertyList(from: data, format: nil),
              let dict = plist as? [String: Any] else { throw Problem.notPlist }
        if hasData(dict, "public_key"), hasData(dict, "private_key"), dict["identifier"] is String {
            return Parsed(kind: .remote, udid: nil)
        }
        // 和 idevice pairing_file.rs RawPairingFile 的必填项一致（EscrowBag、UDID 可缺）
        let lockdownKeys = ["DeviceCertificate", "HostPrivateKey", "HostCertificate", "RootPrivateKey", "RootCertificate"]
        if lockdownKeys.allSatisfy({ hasData(dict, $0) }),
           ["HostID", "SystemBUID", "WiFiMACAddress"].allSatisfy({ dict[$0] is String }) {
            return Parsed(kind: .lockdown, udid: dict["UDID"] as? String)
        }
        throw Problem.unknownFormat
    }

    private static func hasData(_ dict: [String: Any], _ key: String) -> Bool {
        if let d = dict[key] as? Data { return !d.isEmpty }
        if let s = dict[key] as? String { return !s.isEmpty }
        return false
    }
}
