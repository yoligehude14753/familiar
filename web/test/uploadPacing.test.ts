// 干什么：聊天连接上的隧道上传不把 ping / 聊天消息压在后面（lib/tunnel.ts 的 BACKLOG_MAX + Tunnel.open 的发送缓冲上限）：
//         ① 模拟 100 KB/s 的上行线路上传 250 KB，WS 发送缓冲始终只排 BACKLOG_MAX（旧行为是排到 4 MB 才停，ping 要等 40 s）；
//         ② 不限速时不被拖慢（不需要窗口测速：比 bulk_min_mb 大的文件另开第二条连接，小文件按固定上限等缓冲排空就够）。
// 怎么跑（web/ 下）：npx rolldown test/uploadPacing.test.ts --file /tmp/uploadPacing.test.mjs --platform node && node --test /tmp/uploadPacing.test.mjs
// 需要：web/node_modules；不连 Core，用假 NoiseSocket。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Tunnel, BACKLOG_MAX, UPLOAD_FRAME } from '../src/lib/tunnel'

class SlowSock {
  sent: Uint8Array[] = []
  onstream: ((f: Uint8Array) => void) | null = null
  private buf = 0; private at = Date.now()
  maxBuffered = 0
  constructor(private bps: number) {}
  private drain() { const n = Date.now(); this.buf = Math.max(0, this.buf - (n - this.at) * this.bps / 1000); this.at = n }
  get bufferedAmount() { this.drain(); return this.buf }
  sendStream(f: Uint8Array) { this.drain(); this.sent.push(f.slice()); this.buf += f.length + 21; this.maxBuffered = Math.max(this.maxBuffered, this.buf) }
}

test('100 KB/s 线路上传 250 KB：发送缓冲只排 BACKLOG_MAX，ping 排在它后面最多约 0.7 s', async () => {
  const sock = new SlowSock(100_000), t = new Tunnel(sock as any)
  const body = new Uint8Array(250_000)
  const t0 = Date.now()
  let done = false
  await t.open('POST', '/v1/files', [], body, { head() {}, data() {}, end() { done = true }, error() { done = true } })
  const took = Date.now() - t0
  const bodies = sock.sent.filter((f) => f[4] === 2)
  assert.equal(bodies.reduce((n, f) => n + f.length - 5, 0), body.length, '上传内容必须完整')
  assert.ok(bodies.every((f) => f.length <= UPLOAD_FRAME), '分片不超过 UPLOAD_FRAME')
  assert.ok(sock.maxBuffered <= BACKLOG_MAX + UPLOAD_FRAME + 64, `发送缓冲最高排到 ${Math.round(sock.maxBuffered / 1024)} KB（该 ≤ ${Math.round((BACKLOG_MAX + UPLOAD_FRAME) / 1024)} KB；旧上限 4096 KB）`)
  assert.ok(sock.sent[sock.sent.length - 1][4] === 3, '最后是 END')
  assert.ok(took > 1000 && took < 8000, `按限速应约 2 s 发完，实际 ${took} ms`)
  void done
})

test('不限速时上传不被窗口拖慢：2 MB 在 1 s 内发完', async () => {
  const sock = new SlowSock(200_000_000), t = new Tunnel(sock as any)
  const t0 = Date.now()
  await t.open('POST', '/v1/files', [], new Uint8Array(2_000_000), { head() {}, data() {}, end() {}, error() {} })
  assert.ok(Date.now() - t0 < 1000, `耗时 ${Date.now() - t0} ms`)
})
