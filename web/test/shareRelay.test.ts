// 干什么：设置 › 模型 里下面那个「自己填通道地址」框的本地校验（components/ShareRelay.tsx relayInputError）：
//         把算力链接 / 邀请链接粘进这个框时，框下要说「这里填的是通道地址，不是算力链接」并指回上面的输入框，
//         而不是让 Core 回一个 bad_request、端上再去猜（BUG-05）；带 ? / # 或没有 https:// 说另一句；正常的多地址不算错。
// 怎么跑（web/ 下）：npx rolldown test/shareRelay.test.ts --file /tmp/shareRelay.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/shareRelay.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { relayInputError } from '../src/components/ShareRelay'
import { readFileSync } from 'node:fs'
import { shareStateHint } from '../src/lib/shareCode'

test('分享页只提示一次缺少通道，兑换页仍有指引，空地址不能标为正在用', () => {
  const page = readFileSync('src/pages/ShareCompute.tsx', 'utf8')
  const relay = readFileSync('src/components/ShareRelay.tsx', 'utf8')
  assert.ok(page.includes('const hint = shareStateHint(st, t)'))
  assert.ok(page.includes("st !== 'no_relay' && <span"))
  assert.match(page, /<ShareRelayCard \/>/)
  assert.ok(relay.includes("need && !d.current") && relay.includes("shareStateHint('no_relay', t)"))
  assert.match(relay, /\{d\.current && <div[^\n]+t\('正在用'\)/)
  assert.doesNotMatch(relay, /t\('还没设置'\)/)
  assert.equal(shareStateHint('no_relay', (s) => s), '还没设置通道，算力链接兑换不了。填你自己的通道地址。')
})

/** 两句错话（和组件里 t() 的中文原文一致） */
const NOT_A_CHANNEL = '这里填的是通道地址，不是算力链接。算力链接请填在上面的输入框。'
const BAD_ADDRESS = '通道地址要以 http:// 或 https:// 开头，不能带 ? 或 #。'

test('粘进来的是算力链接 / 邀请链接：说填错框了，指回上面的算力链接输入框', () => {
  // 口令本体、带前缀的展示形、以及从「分享」复制出来的整条邀请链接（口令在 # 后面）
  for (const s of [
    'FAMILIAR-X524-0MVA-C7W1-E2QA',
    '用 Familiar 打开 FAMILIAR-X524-0MVA-C7W1-E2QA',
    'https://familiar.yoliyoli.uk/s#FAMILIAR-X524-0MVA-C7W1-E2QA',
    'https://familiar.yoliyoli.uk/s#',
    'https://share.example.com/ https://familiar.yoliyoli.uk/s#FAMILIAR-X524-0MVA-C7W1-E2QA', // 多地址里混进一条邀请链接
  ]) assert.equal(relayInputError(s), NOT_A_CHANNEL, s)
})

// 审查 12-15：只粘分享页地址（复制时把 # 后面那段口令丢了）以前被当合法通道存下去，之后整条通道流量打到落地页
test('粘的是分享页地址本身（口令那段丢了）：也说填错框了，不当成通道地址存下去', () => {
  for (const s of [
    'https://familiar.yoliyoli.uk/s',
    'https://familiar.yoliyoli.uk/s/',
    'https://familiar.yoliyoli.uk/s?channel=official-cn',
    'https://share.example.com https://familiar.yoliyoli.uk/s', // 多地址里混进一条分享页地址
  ]) assert.equal(relayInputError(s), NOT_A_CHANNEL, s)
})

test('带 ? / #、没有 http(s)://、没有主机：说通道地址长什么样', () => {
  for (const s of [
    'https://share.example.com/?a=1',
    'https://share.example.com/#top',
    'share.example.com',
    'ftp://share.example.com',
    'https://',
    'https://share.example.com https://a.example/?x=1', // 两个都对不上时：第一个错的照样拦
  ]) assert.equal(relayInputError(s), BAD_ADDRESS, s)
})

test('正常地址（含空格分隔的多个备用）和空串都不算错', () => {
  assert.equal(relayInputError(''), null)
  assert.equal(relayInputError('   '), null)
  assert.equal(relayInputError('https://share.example.com'), null)
  assert.equal(relayInputError('https://share.example.com/'), null)
  assert.equal(relayInputError('http://192.168.1.9:8787'), null) // 局域网自己的 http 照旧可用（和 Core 一致）
  assert.equal(relayInputError('https://a.example https://b.example/cn'), null)
  assert.equal(relayInputError('  https://a.example   https://b.example  '), null, '前后多余空格不算错')
  assert.equal(relayInputError('https://familiar.yoliyoli.uk'), null, '站点根地址不是分享页地址：照旧能存')
})
