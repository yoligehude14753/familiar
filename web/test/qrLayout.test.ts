// 加入二维码的版面：模块使用整数像素，留足静区；设备页的精简加入链接比整份名册更易扫。
// 怎么跑（web/ 下）：npx rolldown test/qrLayout.test.ts --file /tmp/qrLayout.test.mjs --platform node && node --test /tmp/qrLayout.test.mjs
// 需要：web/node_modules；纯函数，不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { QR_MIN_PX, QR_QUIET, qrModel } from '../src/lib/qrLayout'

// 和 Core Auth.pairing_link 同形状（v1 JSON → base64url）：真实长度（令牌 36 字符、公钥 43 字符、host_id 16 字符）
const link = (roster: { url: string; kind: string }[]) => {
  const j = { v: 1, t: 'ppt_' + 'A'.repeat(32), r: roster, k: 'A'.repeat(43), h: 'abcdefghijklmnop' }
  return 'familiar://join#' + Buffer.from(JSON.stringify(j)).toString('base64url')
}
const LAN = { url: 'http://192.168.199.118:18810', kind: 'lan' }, PUB = { url: 'https://familiar.yoliyoli.uk', kind: 'public' }
const REST = [{ url: 'https://familiar.203-0-113-7.sslip.io:8443', kind: 'public' }, { url: 'https://relay.yoliyoli.uk/h/abcdefghijklmnop', kind: 'relay' }, { url: 'https://relay-b.yoliyoli.uk/h/abcdefghijklmnop', kind: 'relay' }, { url: 'http://100.87.0.1:18810', kind: 'tailscale' }]

test('每个模块是整数像素、至少 3 像素，边长 = 整数像素 × (模块数 + 两侧留白)', () => {
  for (const size of [180, 220, 300, 360, 400]) {
    const m = qrModel(link([LAN, PUB]), size)
    assert.ok(Number.isInteger(m.px) && m.px >= QR_MIN_PX, `px=${m.px}`)
    assert.equal(m.side, m.px * (m.n + 2 * QR_QUIET))
  }
})

test('留白至少 4 模块（QR 规范）', () => assert.ok(QR_QUIET >= 4))

test('设备页的 360 目标下：每模块 4 个 CSS 像素，边长不超过 360', () => {
  const m = qrModel(link([LAN, PUB]), 360)
  assert.equal(m.px, 4)
  assert.ok(m.side <= 360)
})

test('局域网 + 一条公网的加入码不超过版本 13；同一设备页上，每个模块比整份名册的大', () => {
  const compact = qrModel(link([LAN, PUB]), 360)
  const fullRoster = qrModel(link([LAN, PUB, ...REST]), 360)
  assert.ok(compact.n <= 69, `compact modules=${compact.n}`)
  assert.ok(compact.px > fullRoster.px, `compact=${compact.px}px, full=${fullRoster.px}px`)
})
