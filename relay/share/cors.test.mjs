// 干什么：/share/peek 的 CORS（网页在装 Familiar 之前直接预检朋友口令）——只放行 PEEK_ORIGINS 里的来源，只有 /share/peek 一个端点，
//         没设 = 只有本机，设成空 = 关；来源要规范写法；预检不放行的来源回 403 且不带 CORS 头。不起 wrangler，直接在 node 里调 worker.fetch（预检不碰 Durable Object）。
// 跑：node --test relay/share/cors.test.mjs（node ≥ 22）
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, writeFileSync, mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

globalThis.WebSocketRequestResponsePair = class { constructor(a, b) { this.a = a; this.b = b } }
const here = dirname(fileURLToPath(import.meta.url))
const tmp = mkdtempSync(join(tmpdir(), 'share-cors-'))
writeFileSync(join(tmp, 'worker.mjs'), readFileSync(join(here, 'worker.js')))
writeFileSync(join(tmp, 'codes.generated.js'), readFileSync(join(here, 'codes.generated.js')))  // worker.js 的生成依赖，拷到临时目录才能 import
const worker = (await import(pathToFileURL(join(tmp, 'worker.mjs')).href)).default

const pre = (path, origin, env) => worker.fetch(new Request('https://share.test' + path, { method: 'OPTIONS', headers: origin ? { Origin: origin, 'Access-Control-Request-Method': 'POST' } : {} }), env)
const SITE = 'https://familiar.example.com'

test('没设 PEEK_ORIGINS：只放行本机（任意端口）', async () => {
  for (const o of ['http://localhost:5173', 'http://127.0.0.1:8080', 'http://localhost']) {
    const r = await pre('/share/peek', o, {})
    assert.equal(r.status, 204); assert.equal(r.headers.get('access-control-allow-origin'), o)
  }
  for (const o of [SITE, 'https://localhost:5173', 'http://localhost.evil.example', 'http://localhost:abc']) assert.equal((await pre('/share/peek', o, {})).status, 403, o)
})

test('PEEK_ORIGINS 写了站点和本机：站点放行，别的不放行；允许的头和方法', async () => {
  const env = { PEEK_ORIGINS: `${SITE} http://localhost:*` }
  const r = await pre('/share/peek', SITE, env)
  assert.equal(r.status, 204)
  assert.equal(r.headers.get('access-control-allow-origin'), SITE)
  assert.equal(r.headers.get('access-control-allow-methods'), 'POST')
  assert.match(r.headers.get('access-control-allow-headers'), /x-familiar-sig/)
  assert.match(r.headers.get('vary'), /Origin/)
  assert.equal(r.headers.get('access-control-allow-credentials'), null)
  const bad = await pre('/share/peek', 'https://evil.example', env)
  assert.equal(bad.status, 403); assert.equal(bad.headers.get('access-control-allow-origin'), null)
  assert.equal((await pre('/share/peek', SITE + '/', env)).status, 403, '带结尾斜杠不是规范来源')
  assert.equal((await pre('/share/peek', 'http://familiar.example.com', env)).status, 403, 'http 和 https 不通用')
  assert.equal((await pre('/share/peek', null, env)).status, 403, '没有 Origin')
})

test('逗号分隔也行；写成空 = 关掉网页预检', async () => {
  assert.equal((await pre('/share/peek', SITE, { PEEK_ORIGINS: `https://a.example,${SITE}` })).status, 204)
  assert.equal((await pre('/share/peek', 'http://localhost:5173', { PEEK_ORIGINS: '' })).status, 403)
})

test('只有 /share/peek 有 CORS：其它端点的预检不放行', async () => {
  const env = { PEEK_ORIGINS: SITE }
  for (const p of ['/share/redeem', '/share/v1/chat/completions', '/share/v1/cancel', '/share/leave', '/share/v1/models', '/share/health']) {
    const r = await pre(p, SITE, env)
    assert.notEqual(r.status, 204, p); assert.equal(r.headers.get('access-control-allow-origin'), null, p)
  }
})

test('/share/peek 的 POST：来源允许时错误响应也带 CORS 头和 Date 的暴露声明；不允许的来源不带', async () => {
  const env = { PEEK_ORIGINS: SITE }
  const post = (origin) => worker.fetch(new Request('https://share.test/share/peek', { method: 'POST', headers: { Origin: origin, 'content-type': 'application/json' }, body: '{}' }), env)
  const ok = await post(SITE)  // 没有签名：bad_signature（401），但 CORS 头在
  assert.equal(ok.status, 401)
  assert.equal(ok.headers.get('access-control-allow-origin'), SITE)
  assert.match(ok.headers.get('access-control-expose-headers'), /Date/)
  const no = await post('https://evil.example')
  assert.equal(no.status, 401); assert.equal(no.headers.get('access-control-allow-origin'), null)
})
