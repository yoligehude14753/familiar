// 干什么：客户端下发配置的单测（hello_ok.client_config / config.updated 整份替换并缓存；旧 Core 没带 = 清掉、全用本地默认；
//   文案 / 链接 / 阈值缺了或不合法用本地的；下载页链接、选路换线阈值、分享卡和装手机卡片的文案真的跟着变）。
// 怎么跑（web/ 下）：npx rolldown test/clientConfig.test.ts --file /tmp/clientConfig.test.mjs --platform node && node --test /tmp/clientConfig.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { attachClientConfig, ccLink, ccNum, ccText, clientConfig, onClientConfig, setClientConfig, valuesOf } from '../src/lib/clientConfig'
import { DOWNLOAD_URL, downloadHref, downloadUrl } from '../src/lib/installHint'
import { shouldSwitch } from '../src/lib/net'

type Ev = { type: 'event'; event: string; payload: unknown; seq: number | null; ts_ms: number }

function fakeClient() {
  const ls: ((e: Ev) => void)[] = []
  return { on: (f: (e: Ev) => void) => { ls.push(f); return () => {} }, fire: (event: string, payload: unknown) => ls.forEach((f) => f({ type: 'event', event, payload, seq: null, ts_ms: 0 })) }
}

test('hello_ok 带的整份替换并缓存；config.updated 整份替换；旧 Core 没带就清掉', () => {
  const c = fakeClient()
  attachClientConfig(c as never)
  let n = 0
  const off = onClientConfig(() => { n++ })
  c.fire('_connected', { type: 'hello_ok', client_config: { values: { links: { download: 'https://example.com/dl' } }, rev: 'a' } })
  assert.equal(clientConfig().links?.download, 'https://example.com/dl')
  assert.equal(JSON.parse(localStorage.getItem('pam.client_config')!).links.download, 'https://example.com/dl')
  c.fire('config.updated', { values: { text: { zh: { 'share.foot': '新的' } } }, rev: 'b' })
  assert.deepEqual(clientConfig(), { text: { zh: { 'share.foot': '新的' } } })  // 整份替换，不是合并
  c.fire('_connected', { type: 'hello_ok' })  // 旧 Core
  assert.deepEqual(clientConfig(), {})
  assert.equal(localStorage.getItem('pam.client_config'), null)
  assert.equal(n, 3)
  off()
})

test('valuesOf：坏数据当空', () => {
  assert.deepEqual(valuesOf(null), {})
  assert.deepEqual(valuesOf({ values: [1] }), {})
  assert.deepEqual(valuesOf({ values: { route: {} } }), { route: {} })
})

test('缺的、不合法的一律用本地默认', () => {
  setClientConfig({ links: { download: 'javascript:alert(1)' }, route: { switch_down_max_ratio: -1 }, text: { zh: { 'share.foot': '  ' }, en: { 'share.foot': 'EN' } } })
  assert.equal(ccLink('download', 'L'), 'L')
  assert.equal(ccNum('switch_down_max_ratio', 3), 3)
  assert.equal(ccNum('switch_down_max_cost_ms', 1000), 1000)
  assert.equal(ccText('share.foot', '本地'), '本地')  // 空白不算；英文的不给中文端
  setClientConfig({})
})

test('接上的几处：下载页、选路换线阈值、文案', () => {
  setClientConfig({})
  assert.equal(downloadHref(), DOWNLOAD_URL)
  assert.equal(downloadUrl('en'), DOWNLOAD_URL + '?lang=en')
  assert.equal(shouldSwitch(1, 200, 0, 1500), false)  // 默认：更近一档的入口量过贵 3 倍以上且超过 1 s，不换
  setClientConfig({ links: { download: 'https://example.com/get?from=hint' }, route: { switch_down_max_ratio: 10 }, text: { zh: { 'share.gift_sub': '下发的' } } })
  assert.equal(downloadHref(), 'https://example.com/get?from=hint')
  assert.equal(downloadUrl('en'), 'https://example.com/get?from=hint&lang=en')
  assert.equal(downloadUrl('zh'), 'https://example.com/get?from=hint')
  assert.equal(shouldSwitch(1, 200, 0, 1500), true)  // 放宽到 10 倍：换
  assert.equal(ccText('share.gift_sub', '本地'), '下发的')
  setClientConfig({})
  assert.equal(shouldSwitch(1, 200, 0, 1500), false)
})
