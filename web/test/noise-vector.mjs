// 干什么：web 端 Noise 实现对官方测试向量（core/tests/data/noise_xx_aesgcm_sha256.json）逐条比对。
// 怎么跑：cd web && node --experimental-transform-types test/noise-vector.mjs（Node ≥ 22 直接跑 .ts）
import { readFileSync } from 'node:fs'
const { Handshake } = await import('../src/lib/noise.ts')
const v = JSON.parse(readFileSync('../core/tests/data/noise_xx_aesgcm_sha256.json', 'utf8'))[0]
const h = (s) => Uint8Array.from(Buffer.from(s, 'hex')), hex = (b) => Buffer.from(b).toString('hex')
const i = new Handshake(true, h(v.init_static), h(v.init_prologue), h(v.init_ephemeral))
const r = new Handshake(false, h(v.resp_static), h(v.resp_prologue), h(v.resp_ephemeral))
let it, ir, rt, rr
v.messages.forEach((m, n) => {
  const p = h(m.payload)
  if (n < 3) {
    const [a, b] = n % 2 === 0 ? [i, r] : [r, i]
    const ct = a.write(p)
    if (hex(ct) !== m.ciphertext) throw new Error('msg' + (n + 1))
    if (hex(b.read(ct)) !== m.payload) throw new Error('read msg' + (n + 1))
    if (n === 2) { if (hex(i.h) !== v.handshake_hash) throw new Error('hash');[it, ir] = i.split();[rt, rr] = r.split() }
  } else {
    const [tx, rx] = n % 2 === 0 ? [it, rr] : [rt, ir]
    const ct = tx.encrypt(new Uint8Array(0), p)
    if (hex(ct) !== m.ciphertext) throw new Error('transport ' + n)
    if (hex(rx.decrypt(new Uint8Array(0), ct)) !== m.payload) throw new Error('read transport ' + n)
  }
})
console.log('web noise 向量通过', v.messages.length, '条')
