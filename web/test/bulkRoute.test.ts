// 干什么：lib/bulkRoute.ts 的选路——阈值、按名册 kind 选直连入口（不写死域名）、页面是 https 时不选 http 地址、直连连续失败换回隧道。
// 怎么跑（web/ 下）：npx rolldown test/bulkRoute.test.ts --file /tmp/bulkRoute.test.mjs --platform node && node --test /tmp/bulkRoute.test.mjs
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { BulkFailover, bulkMinBytes, busyWaitMs, directBase, useSecondConn } from '../src/lib/bulkRoute'

const MB = 1024 * 1024
const kinds: Record<string, string> = { 'http://10.0.0.2:18810': 'lan', 'https://a.example': 'public', 'https://b.example': 'public', 'https://relay.example/h/aaaaaaaaaaaaaaaa': 'relay' }
const kindOf = (u: string) => kinds[u.replace(/\/+$/, '')]
const roster = Object.keys(kinds).map((url) => ({ url, kind: kinds[url] }))

test('阈值：默认 8 MB；client_config 下发正数才认', () => {
  assert.equal(bulkMinBytes(undefined), 8 * MB)
  assert.equal(bulkMinBytes({ media: { bulk_min_mb: 16 } }), 16 * MB)
  assert.equal(bulkMinBytes({ media: { bulk_min_mb: 0 } }), 8 * MB)
  assert.equal(bulkMinBytes({ media: { bulk_min_mb: -1 } }), 8 * MB)
})

test('不到阈值或不知道大小：不直连', () => {
  assert.equal(directBase('https://a.example', roster, 8 * MB - 1, 8 * MB, kindOf), null)
  assert.equal(directBase('https://a.example', roster, -1, 8 * MB, kindOf), null)
  assert.equal(directBase('https://a.example', roster, 8 * MB, 8 * MB, kindOf), 'https://a.example')
})

test('当前入口是 public 用它；是中继时挑名册里第一个 public 的 https 入口', () => {
  assert.equal(directBase('https://b.example/', roster, 20 * MB, 8 * MB, kindOf), 'https://b.example')
  assert.equal(directBase('https://relay.example/h/aaaaaaaaaaaaaaaa', roster, 20 * MB, 8 * MB, kindOf), 'https://a.example')
})

test('局域网：http 页面直接用，https 页面（混合内容）不选 http 地址，转而用公网入口', () => {
  assert.equal(directBase('http://10.0.0.2:18810', roster, 20 * MB, 8 * MB, kindOf, 'http:'), 'http://10.0.0.2:18810')
  assert.equal(directBase('http://10.0.0.2:18810', roster, 20 * MB, 8 * MB, kindOf, 'https:'), 'https://a.example')
})

test('没有 https 入口：返回 null（仍走隧道）', () => {
  const only = [{ url: 'https://relay.example/h/aaaaaaaaaaaaaaaa', kind: 'relay' }]
  assert.equal(directBase('https://relay.example/h/aaaaaaaaaaaaaaaa', only, 20 * MB, 8 * MB, kindOf), null)
})

test('失败换路：直连连续两次失败换隧道，成功一次清零；隧道不再换', () => {
  const f = new BulkFailover(true)
  assert.equal(f.failed(), false); f.ok()
  assert.equal(f.failed(), false)
  assert.equal(f.failed(), true); assert.equal(f.direct, false)
  assert.equal(f.failed(), false); assert.equal(f.direct, false)
})

test('没有直连入口：够大、Noise 连着、SW 控制着页面才开第二条连接', () => {
  assert.equal(useSecondConn(null, 20 * MB, 8 * MB, true, true), true)
  assert.equal(useSecondConn(null, 8 * MB, 8 * MB, true, true), true) // 正好到阈值算大文件
  assert.equal(useSecondConn(null, 8 * MB - 1, 8 * MB, true, true), false)
  assert.equal(useSecondConn(null, -1, 8 * MB, true, true), false)
  assert.equal(useSecondConn('https://a.example', 20 * MB, 8 * MB, true, true), false) // 有直连入口：不开
  assert.equal(useSecondConn(null, 20 * MB, 8 * MB, false, true), false) // Noise 没连上
  assert.equal(useSecondConn(null, 20 * MB, 8 * MB, true, false), false) // 页面没有 SW（局域网 http 页面）：请求不会转进页面
})

test('第二条连接连续失败两次换回聊天隧道，成功一次清零', () => {
  const f = new BulkFailover(false, true)
  assert.equal(f.off, true)
  assert.equal(f.failed(), false); assert.equal(f.conn, true)
  f.ok()
  assert.equal(f.failed(), false)
  assert.equal(f.failed(), true); assert.equal(f.conn, false); assert.equal(f.off, false)
  assert.equal(f.failed(), false) // 回到聊天隧道后不再换
})

test('共享用例 proto/vectors/bulk_route.json：换路只往后走、到隧道为止（三端同一份）', () => {
  const vec = JSON.parse(readFileSync('../proto/vectors/bulk_route.json', 'utf8'))
  for (const c of vec.cases) {
    const f = new BulkFailover(c.input.bases[0] === 'direct', c.input.bases[0] === 'conn')
    const at = () => (f.off ? 0 : c.input.bases.length - 1)
    const got = c.input.events.map((e: string) => { if (e === 'ok') f.ok(); else f.failed(e === 'hard'); return at() })
    assert.deepEqual(got, c.expect, c.name)
  }
})

test('PUT 429 的等待：按 Retry-After，没给按 2 秒，夹在 1–30 秒', () => {
  assert.equal(busyWaitMs('3'), 3000)
  assert.equal(busyWaitMs(null), 2000)
  assert.equal(busyWaitMs('abc'), 2000)
  assert.equal(busyWaitMs('0'), 1000)
  assert.equal(busyWaitMs('999'), 30000)
})
