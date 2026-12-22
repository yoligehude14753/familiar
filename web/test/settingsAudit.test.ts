// 干什么:设置审计 444977——urlKind/viaOf/splitStale 纯函数。
// 怎么跑(web/ 下):npx rolldown test/settingsAudit.test.ts --file /tmp/settingsAudit.test.mjs --platform node --module-types .css=empty && node --test /tmp/settingsAudit.test.mjs
// 需要:web/node_modules;不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { urlKind } from '../src/lib/client'
import { viaOf, splitStale, STALE_DAYS } from '../src/lib/devices'

test('urlKind — Tailscale (100.64-100.127)', () => {
  assert.equal(urlKind('http://100.64.0.1:8000'), 'tailscale')
  assert.equal(urlKind('http://100.100.100.100:8000'), 'tailscale')
  assert.equal(urlKind('http://100.127.255.255:8000'), 'tailscale')
})

test('urlKind — LAN (10.x, 192.168.x, 172.16-31.x, 169.254.x)', () => {
  assert.equal(urlKind('http://10.0.0.1:8000'), 'lan')
  assert.equal(urlKind('http://192.168.1.1:8000'), 'lan')
  assert.equal(urlKind('http://172.16.0.1:8000'), 'lan')
  assert.equal(urlKind('http://169.254.1.1:8000'), 'lan')
})

test('urlKind — 本地回环', () => {
  assert.equal(urlKind('http://localhost:8000'), 'local')
  assert.equal(urlKind('http://127.0.0.1:8000'), 'local')
})

test('urlKind — 中继路径', () => {
  assert.equal(urlKind('https://relay.example.com/h/abcd2345abcd2345'), 'relay')
})

test('urlKind — 公网', () => {
  assert.equal(urlKind('https://example.com'), 'public')
  assert.equal(urlKind('http://203.0.113.1:8000'), 'public')
})

test('viaOf — 按 urlKind 返回显示名', () => {
  assert.equal(viaOf('http://100.100.1.1:8000'), 'Tailscale')
  assert.equal(viaOf('http://10.0.0.1:8000'), '局域网')
  assert.equal(viaOf('https://example.com'), '互联网')
  assert.equal(viaOf('https://r.example.com/h/abcd2345abcd2345'), '远程连接')
})

test('splitStale — 30 天没在线的折到 stale', () => {
  const now = Date.now()
  const recent = [
    { node_id: '1', name: 'A', online: true, last_seen_at: now - 1000 },
    { node_id: '2', name: 'B', online: false, last_seen_at: now - 20 * 864e5 }
  ]
  const old = [
    { node_id: '3', name: 'C', online: false, last_seen_at: now - 31 * 864e5 },
    { node_id: '4', name: 'D', online: false, last_seen_at: now - 100 * 864e5 }
  ]
  const { recent: r, stale: s } = splitStale([...recent, ...old], now)
  assert.equal(r.length, 2)
  assert.equal(s.length, 2)
  assert.deepEqual(r.map(d => d.node_id), ['1', '2'])
  assert.deepEqual(s.map(d => d.node_id), ['3', '4'])
})

test('splitStale — 在线的不折', () => {
  const now = Date.now()
  const list = [{ node_id: '1', name: 'A', online: true, last_seen_at: now - 100 * 864e5 }]
  const { recent, stale } = splitStale(list, now)
  assert.equal(recent.length, 1)
  assert.equal(stale.length, 0)
})
