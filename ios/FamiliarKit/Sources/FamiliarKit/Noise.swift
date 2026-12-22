// Noise_XX_25519_AESGCM_SHA256（与 core/src/pam/identity/noise.py、web/src/lib/noise.ts、Android net/Noise.kt 同一套，proto/CONTRACT.md「Noise 通道」）。
// 从 macos/Sources/PamMac/Noise.swift 原样搬来。
// CryptoKit：Curve25519 / AES.GCM / SHA256 / HMAC。CoreClient 有 Core 公钥（登录时的 core_pub）就走 /v1/noise：
// msg1 → 读 msg2 并钉公钥（对不上不发 msg3，令牌不出去）→ msg3 带 hello → 之后每个 JSON 帧加密成一条或多条二进制消息。
import CryptoKit
import Foundation

enum NoiseError: Error { case decrypt, short, state, pinMismatch, tooLarge }

enum NoiseXX {
    static let pinMismatchCode = 4010
    static let chunk = 65535 - 16 - 1 - 18
    static let maxFrame = 16 * 1024 * 1024
    private static let protocolName = Data("Noise_XX_25519_AESGCM_SHA256".utf8)

    static func sha256(_ parts: Data...) -> Data { var h = SHA256(); parts.forEach { h.update(data: $0) }; return Data(h.finalize()) }
    private static func hmac(_ k: Data, _ parts: Data...) -> Data {
        var m = HMAC<SHA256>(key: SymmetricKey(data: k)); parts.forEach { m.update(data: $0) }; return Data(m.finalize())
    }
    static func hkdf(_ ck: Data, _ ikm: Data) -> (Data, Data) {
        let tk = hmac(ck, ikm), o1 = hmac(tk, Data([1]))
        return (o1, hmac(tk, o1, Data([2])))
    }

    final class CipherState {
        let k: Data?
        var n: UInt64 = 0
        init(_ k: Data? = nil) { self.k = k }
        private func nonce() throws -> AES.GCM.Nonce {
            var b = Data(count: 4); var be = n.bigEndian; b.append(Data(bytes: &be, count: 8))  // AESGCM：大端
            return try AES.GCM.Nonce(data: b)
        }
        func encrypt(_ ad: Data, _ pt: Data) throws -> Data {
            guard let k else { return pt }
            let box = try AES.GCM.seal(pt, using: SymmetricKey(data: k), nonce: nonce(), authenticating: ad)
            n += 1
            return box.ciphertext + box.tag
        }
        func decrypt(_ ad: Data, _ ct: Data) throws -> Data {
            guard let k else { return ct }
            guard ct.count >= 16 else { throw NoiseError.short }
            do {
                let box = try AES.GCM.SealedBox(nonce: nonce(), ciphertext: ct.prefix(ct.count - 16), tag: ct.suffix(16))
                let pt = try AES.GCM.open(box, using: SymmetricKey(data: k), authenticating: ad)
                n += 1
                return pt
            } catch { throw NoiseError.decrypt }
        }
    }

    /// XX：-> e；<- e, ee, s, es；-> s, se。eFixed 只给测试向量用
    final class Handshake {
        private let initiator: Bool
        private let s: Curve25519.KeyAgreement.PrivateKey
        private let eFixed: Curve25519.KeyAgreement.PrivateKey?
        private(set) var h: Data
        private var ck: Data
        private var c = CipherState()
        private var step = 0
        private var e: Curve25519.KeyAgreement.PrivateKey?
        private var re: Data?
        private(set) var rs: Data?

        init(initiator: Bool, s: Curve25519.KeyAgreement.PrivateKey, prologue: Data = Data(), eFixed: Curve25519.KeyAgreement.PrivateKey? = nil) {
            self.initiator = initiator; self.s = s; self.eFixed = eFixed
            var h0 = protocolName; h0.append(Data(count: 32 - h0.count))
            h = h0; ck = h0
            mixHash(prologue)
        }

        private func mixHash(_ d: Data) { h = NoiseXX.sha256(h, d) }
        private func mixKey(_ ikm: Data) { let (a, b) = NoiseXX.hkdf(ck, ikm); ck = a; c = CipherState(b) }
        private func enc(_ pt: Data) throws -> Data { let x = try c.encrypt(h, pt); mixHash(x); return x }
        private func dec(_ ct: Data) throws -> Data { let x = try c.decrypt(h, ct); mixHash(ct); return x }
        private func dh(_ a: Curve25519.KeyAgreement.PrivateKey, _ b: Data) throws -> Data {
            let shared = try a.sharedSecretFromKeyAgreement(with: Curve25519.KeyAgreement.PublicKey(rawRepresentation: b))
            return shared.withUnsafeBytes { Data($0) }
        }
        private func newE() -> Data {
            let k = eFixed ?? Curve25519.KeyAgreement.PrivateKey(); e = k
            let pe = k.publicKey.rawRepresentation; mixHash(pe); return pe
        }

        func write(_ payload: Data = Data()) throws -> Data {
            var out = Data()
            switch step {
            case 0: out += newE()
            case 1: out += newE(); mixKey(try dh(e!, re!)); out += try enc(s.publicKey.rawRepresentation); mixKey(try dh(s, re!))
            case 2: out += try enc(s.publicKey.rawRepresentation); mixKey(try dh(s, re!))
            default: throw NoiseError.state
            }
            out += try enc(payload); step += 1
            return out
        }

        func read(_ msg: Data) throws -> Data {
            var m = Data(msg)
            func take(_ n: Int) throws -> Data { guard m.count >= n else { throw NoiseError.short }; let x = m.prefix(n); m = m.dropFirst(n); return Data(x) }
            switch step {
            case 0: re = try take(32); mixHash(re!)
            case 1:
                re = try take(32); mixHash(re!); mixKey(try dh(e!, re!))
                rs = try dec(try take(48)); mixKey(try dh(e!, rs!))
            case 2: rs = try dec(try take(48)); mixKey(try dh(e!, rs!))
            default: throw NoiseError.state
            }
            let p = try dec(Data(m)); step += 1
            return p
        }

        /// (发送, 接收)
        func split() -> (CipherState, CipherState) {
            let (k1, k2) = NoiseXX.hkdf(ck, Data())
            return initiator ? (CipherState(k1), CipherState(k2)) : (CipherState(k2), CipherState(k1))
        }
    }

    static func pin(fromB64url s: String) -> Data? {
        var b = s.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        while b.count % 4 != 0 { b += "=" }
        guard let d = Data(base64Encoded: b), d.count == 32 else { return nil }
        return d
    }
}
