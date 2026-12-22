// Noise_XX_25519_AESGCM_SHA256（与 core/src/pam/identity/noise.py 同一套，proto/CONTRACT.md「Noise 通道」）与 NoiseSocket。
// NoiseSocket 装成 WebSocket 的样子（onopen / onmessage / onclose / send / close / readyState）：第一次 send 的 hello 放进 msg3，
// 握手完成才触发 onopen 之后的 hello_ok；之后每个 JSON 帧加密成一条或多条二进制消息（首字节 bit0 末块、bit1 二进制帧）。
// msg2 里 Core 的静态公钥必须等于登录时拿到的 core_pub（钉住），对不上就不发 msg3（令牌不出去），onclose(4010)。
import { x25519 } from '@noble/curves/ed25519.js'
import { sha256 } from '@noble/hashes/sha2.js'
import { hmac } from '@noble/hashes/hmac.js'
import { gcm } from '@noble/ciphers/aes.js'

const PROTOCOL = new TextEncoder().encode('Noise_XX_25519_AESGCM_SHA256')
const TAG = 16, DH = 32, MAX_MSG = 65535
const CHUNK = MAX_MSG - TAG - 1 - 18
export const STREAM_MAX = CHUNK
const MAX_FRAME = 16 * 1024 * 1024
export const PIN_MISMATCH = 4010

const cat = (...a: Uint8Array[]) => { const o = new Uint8Array(a.reduce((n, x) => n + x.length, 0)); let i = 0; for (const x of a) { o.set(x, i); i += x.length } return o }
const eq = (a: Uint8Array, b: Uint8Array) => a.length === b.length && a.every((x, i) => x === b[i])

function hkdf(ck: Uint8Array, ikm: Uint8Array, n: 2): [Uint8Array, Uint8Array] {
  const tk = hmac(sha256, ck, ikm)
  const o1 = hmac(sha256, tk, new Uint8Array([1]))
  const o2 = hmac(sha256, tk, cat(o1, new Uint8Array([2])))
  void n
  return [o1, o2]
}

export class Cipher {
  n = 0
  constructor(public k: Uint8Array | null = null) {}
  private nonce() { const b = new Uint8Array(12); new DataView(b.buffer).setBigUint64(4, BigInt(this.n), false); return b } // AESGCM：大端
  encrypt(ad: Uint8Array, pt: Uint8Array) { if (!this.k) return pt; const c = gcm(this.k, this.nonce(), ad).encrypt(pt); this.n++; return c }
  decrypt(ad: Uint8Array, ct: Uint8Array) { if (!this.k) return ct; const p = gcm(this.k, this.nonce(), ad).decrypt(ct); this.n++; return p }
}

/** XX：-> e；<- e, ee, s, es；-> s, se。e 只给测试向量用 */
export class Handshake {
  h: Uint8Array; ck: Uint8Array; c = new Cipher(); step = 0
  e: Uint8Array | null = null; re: Uint8Array | null = null; rs: Uint8Array | null = null
  constructor(public initiator: boolean, public s: Uint8Array, prologue = new Uint8Array(0), private eFixed?: Uint8Array) {
    const h = new Uint8Array(32); h.set(PROTOCOL); this.h = h; this.ck = h
    this.mixHash(prologue)
  }
  private mixHash(d: Uint8Array) { this.h = sha256(cat(this.h, d)) }
  private mixKey(ikm: Uint8Array) { const [ck, k] = hkdf(this.ck, ikm, 2); this.ck = ck; this.c = new Cipher(k) }
  private enc(pt: Uint8Array) { const c = this.c.encrypt(this.h, pt); this.mixHash(c); return c }
  private dec(ct: Uint8Array) { const p = this.c.decrypt(this.h, ct); this.mixHash(ct); return p }
  private newE() { this.e = this.eFixed ?? x25519.utils.randomSecretKey(); const pe = x25519.getPublicKey(this.e); this.mixHash(pe); return pe }
  write(payload = new Uint8Array(0)): Uint8Array {
    const parts: Uint8Array[] = []
    if (this.step === 0) parts.push(this.newE())
    else if (this.step === 1) { parts.push(this.newE()); this.mixKey(x25519.getSharedSecret(this.e!, this.re!)); parts.push(this.enc(x25519.getPublicKey(this.s))); this.mixKey(x25519.getSharedSecret(this.s, this.re!)) }
    else if (this.step === 2) { parts.push(this.enc(x25519.getPublicKey(this.s))); this.mixKey(x25519.getSharedSecret(this.s, this.re!)) }
    else throw new Error('handshake done')
    parts.push(this.enc(payload)); this.step++
    return cat(...parts)
  }
  read(m: Uint8Array): Uint8Array {
    if (m.length > MAX_MSG) throw new Error('too large')
    if (this.step === 0) { this.re = m.slice(0, DH); m = m.slice(DH); this.mixHash(this.re) }
    else if (this.step === 1) {
      this.re = m.slice(0, DH); m = m.slice(DH); this.mixHash(this.re); this.mixKey(x25519.getSharedSecret(this.e!, this.re))
      this.rs = this.dec(m.slice(0, DH + TAG)); m = m.slice(DH + TAG); this.mixKey(x25519.getSharedSecret(this.e!, this.rs))
    } else if (this.step === 2) { this.rs = this.dec(m.slice(0, DH + TAG)); m = m.slice(DH + TAG); this.mixKey(x25519.getSharedSecret(this.e!, this.rs)) }
    else throw new Error('handshake done')
    const p = this.dec(m); this.step++
    return p
  }
  split(): [Cipher, Cipher] { const [k1, k2] = hkdf(this.ck, new Uint8Array(0), 2); const a = new Cipher(k1), b = new Cipher(k2); return this.initiator ? [a, b] : [b, a] }
}

export const b64u = (s: string) => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((s.length + 3) % 4)), (c) => c.charCodeAt(0))

/** 装成 WebSocket 的 Noise 连接：url 是 ws(s)://…/v1/noise，pin 是登录时的 core_pub（32 字节） */
export class NoiseSocket {
  static readonly CONNECTING = 0; static readonly OPEN = 1; static readonly CLOSING = 2; static readonly CLOSED = 3
  readyState = 0
  onopen: (() => void) | null = null
  onmessage: ((m: { data: string }) => void) | null = null
  onclose: ((e: { code: number }) => void) | null = null
  onerror: (() => void) | null = null
  /** HTTP 流帧（首字节 bit2，lib/tunnel.ts）：一块就是一帧，不拼 */
  onstream: ((f: Uint8Array) => void) | null = null
  /** 收到任何一块入站字节（含握手后的流帧）就调一次：上层据此判存活，下载 / 上传回包期间不会被当成死线路 */
  onrx: (() => void) | null = null
  private ws: WebSocket
  private hs = new Handshake(true, x25519.utils.randomSecretKey())
  private tx: Cipher | null = null; private rx: Cipher | null = null
  private buf: Uint8Array[] = []; private bufLen = 0
  private gotMsg2 = false
  private closed = false

  constructor(url: string, private pin: Uint8Array) {
    this.ws = new WebSocket(url)
    this.ws.binaryType = 'arraybuffer'
    this.ws.onopen = () => this.ws.send(this.hs.write())
    this.ws.onmessage = (m) => this.onData(new Uint8Array(m.data as ArrayBuffer))
    this.ws.onclose = (e) => this.finish(e.code)
    this.ws.onerror = () => this.onerror?.()
  }

  private onData(b: Uint8Array) {
    try {
      this.onrx?.()
      if (!this.gotMsg2) {
        this.hs.read(b); this.gotMsg2 = true
        if (!this.hs.rs || !eq(this.hs.rs, this.pin)) { this.ws.close(1000); this.finish(PIN_MISMATCH); return } // 公钥不对：不发 msg3
        this.readyState = 1; this.onopen?.() // 上层在 onopen 里 send(hello)，那一帧变成 msg3
        return
      }
      if (!this.rx) return
      const pt = this.rx.decrypt(new Uint8Array(0), b)
      const flag = pt[0]
      if (flag & 4) { this.onstream?.(pt.subarray(1)); return }
      this.buf.push(pt.subarray(1)); this.bufLen += pt.length - 1
      if (this.bufLen > MAX_FRAME) throw new Error('frame too large')
      if (flag & 1) {
        const all = cat(...this.buf); this.buf = []; this.bufLen = 0
        if (!(flag & 2)) this.onmessage?.({ data: new TextDecoder().decode(all) })
      }
    } catch { this.ws.close(1000); this.finish(1002) }
  }

  send(s: string) {
    if (this.readyState !== 1) return
    const data = new TextEncoder().encode(s)
    if (!this.tx) { // 第一帧（hello）放进 msg3
      this.ws.send(this.hs.write(data)); [this.tx, this.rx] = this.hs.split(); return
    }
    for (let i = 0; i < Math.max(data.length, 1); i += CHUNK) {
      const part = data.subarray(i, i + CHUNK), flag = i + CHUNK >= data.length ? 1 : 0
      this.ws.send(this.tx.encrypt(new Uint8Array(0), cat(new Uint8Array([flag]), part)))
    }
  }

  /** 发一条二进制业务帧（flag bit1，与 core/src/pam/identity/noise.py send_bytes 对应；语音上行的 0x56 帧走这条）：和 send 一样按 CHUNK 分片，最后一片带 bit0 */
  sendBytes(b: Uint8Array) {
    if (this.readyState !== 1 || !this.tx) return false
    for (let i = 0; i < Math.max(b.length, 1); i += CHUNK) {
      const part = b.subarray(i, i + CHUNK), flag = (i + CHUNK >= b.length ? 1 : 0) | 2
      this.ws.send(this.tx.encrypt(new Uint8Array(0), cat(new Uint8Array([flag]), part)))
    }
    return true
  }

  /** 发一条 HTTP 流帧（≤ STREAM_MAX 字节） */
  sendStream(f: Uint8Array) {
    if (this.readyState !== 1 || !this.tx) throw new Error('noise not open')
    if (f.length > CHUNK) throw new Error('stream frame too large')
    this.ws.send(this.tx.encrypt(new Uint8Array(0), cat(new Uint8Array([5]), f)))
  }

  /** WS 发送缓冲里还没发出去的字节（上传时按它限速，别一口气塞满内存） */
  get bufferedAmount() { return this.ws.bufferedAmount }

  close(code = 1000) { try { this.ws.close(code) } catch { /* 已关 */ } this.finish(code) }

  private finish(code: number) { if (this.closed) return; this.closed = true; this.readyState = 3; this.onclose?.({ code }) }
}
