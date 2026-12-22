// 干什么：出厂地址的来源（lib/endpoints.ts）：网页端只有「构建时注入」这一个来源（vite.config.ts 从构建配置文件取），没有 localStorage / 设置页那一层；
//   填错的地址被拒、站点地址默认官方；join() 带的登记口令是构建时注入的（仓库里没有默认值）；web 里写死域名的位置只在白名单内（见 core/tests/test_endpoint_guard.py）。
// 怎么跑（web/ 下）：npx rolldown test/endpoints.test.ts --file /tmp/endpoints.test.mjs --platform node && node --test /tmp/endpoints.test.mjs
// 需要：web/node_modules；不连网。
import './env-stub'
import { test, afterEach } from 'node:test'
import assert from 'node:assert/strict'
import { DEFAULT_RELAY_URL, DEFAULT_SITE_URL, SITE_URL, checkServiceUrl, relayJoinToken, relayUrl, siteUrl } from '../src/lib/endpoints'
import * as endpoints from '../src/lib/endpoints'
import { join } from '../src/lib/ownMachine'

const g = globalThis as any
afterEach(() => { delete g.__PAM_RELAY_JOIN_TOKEN__ })

test('没注入：站点和中继都是默认，登记口令是兼容口令（不是空）', () => {
  assert.equal(SITE_URL, DEFAULT_SITE_URL)
  assert.equal(siteUrl('/install'), DEFAULT_SITE_URL + '/install')
  assert.equal(relayUrl(), DEFAULT_RELAY_URL)
  assert.equal(relayJoinToken(), 'familiar-join-v1')
  g.__PAM_RELAY_JOIN_TOKEN__ = '  '
  assert.equal(relayJoinToken(), 'familiar-join-v1')
})

test('没注入口令时 join() 带的是兼容口令，旧中继、新中继都放行', async () => {
  const seen: Array<[string, RequestInit]> = []
  g.fetch = async (url: string, opts: RequestInit) => { seen.push([url, opts]); return new Response(JSON.stringify({ code: 'J-1234abcd', expires_in: 1800 })) }
  await join()
  assert.equal((seen[0][1].headers as Record<string, string>)['X-Platform-Token'], 'familiar-join-v1')
})

test('没有设置页 / 本地存储那一层：不再导出 setRelayOverride，写 localStorage 也不影响地址', () => {
  assert.equal('setRelayOverride' in endpoints, false)
  assert.equal('DEFAULT_JOIN_TOKEN' in endpoints, false)
  Object.defineProperty(globalThis, 'localStorage', { value: { getItem: () => 'https://mine.example', setItem() {}, removeItem() {} }, configurable: true, writable: true })
  assert.equal(relayUrl(), DEFAULT_RELAY_URL)
})

test('不合格的地址不被接受', () => {
  for (const bad of ['http://relay.example.com', 'ftp://x.example', 'https://u:p@x.example', 'https://x.example/path', 'https://x.example?a=1', 'x.example', '', null, 5]) {
    assert.equal(checkServiceUrl(bad), null, String(bad))
  }
  assert.equal(checkServiceUrl('http://127.0.0.1:8787/'), 'http://127.0.0.1:8787')
  assert.equal(checkServiceUrl(' https://relay.example.com/ '), 'https://relay.example.com')
})

test('join() 走构建时的中继，口令是构建时注入的那个', async () => {
  g.__PAM_RELAY_JOIN_TOKEN__ = ' my-key '
  assert.equal(relayJoinToken(), 'my-key')
  const seen: Array<[string, RequestInit]> = []
  g.fetch = async (url: string, opts: RequestInit) => { seen.push([url, opts]); return new Response(JSON.stringify({ code: 'J-1234abcd', expires_in: 1800 })) }
  await join()
  assert.equal(seen[0][0], DEFAULT_RELAY_URL + '/join')
  assert.equal((seen[0][1].headers as Record<string, string>)['X-Platform-Token'], 'my-key')
})
